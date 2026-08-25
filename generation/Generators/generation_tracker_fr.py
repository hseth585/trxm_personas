"""French/EU rule engine for the PersonaLedger transaction generator (PLAN_EUROPE_FR.md Step 4).

Parallel to generation_tracker.py, built rather than modifying it, so the original US
pipeline stays untouched. Rules that aren't country-specific (AmountPolarity, CreditBalance,
LastTimeGrocery) are reused directly from generation_tracker.py.

Regulatory basis for each rule is documented on the class itself.
"""
import math
import json
import numpy as np
from datetime import datetime, timedelta
from bisect import bisect_left

from utils.dataobjs import UserPersona, UserFinancialProfile, Transaction
from Generators.prompt import COUNTRY_CONTEXT
from Generators.generation_tracker import (
    Rule, AmountPolarity, CreditBalance, LastTimeGrocery, RandomEvents,
    FORMAT_CODE, PAYMENT_MERCHANT_NAMES, GenerationTracker,
)

FR_PAYMENT_MERCHANT_NAME = COUNTRY_CONTEXT["France"]["payment_merchant_name"]  # "remboursement carte"


class HolidayFR(Rule):
    """Code du travail Art. L3133-1 (the 11 French legal holidays) and Art. L3133-4
    (Fete du Travail / May 1st: most businesses are legally required to close, unlike
    the other 10 holidays or any US holiday, where shops typically stay open).
    """
    def __init__(self, user_financial_profile):
        import holidays
        self.fr_holidays = holidays.FR()

    def prompt_text(self, **kwargs):
        today = kwargs.get('today')
        if today not in self.fr_holidays:
            return None
        holiday_name = self.fr_holidays.get(today)
        if today.month == 5 and today.day == 1:
            return (
                f"Holiday notification: Today is {holiday_name} (Fete du Travail). "
                "By French law (Code du travail Art. L3133-4), almost all businesses are legally "
                "required to close today. Expect little to no in-person retail/grocery spending; "
                "only a few exempted businesses (bakeries, some restaurants, florists, on-duty "
                "pharmacies) may be open."
            )
        return f"Holiday notification: Today is {holiday_name}."


class PrelevementSEPA(Rule):
    """Regulation (EU) No 260/2012 (the SEPA Regulation). Recurring bills in France are
    overwhelmingly paid via SEPA Direct Debit (prelevement SEPA) - a bank-to-bank pull
    authorized by a signed mandate, not a card charge. These transactions are inserted
    into the shared per-day scratch list (like all other rules) so same-day rules
    (CompteCourantFR, SCASeuil) can see them, tagged with "(prelevement SEPA)" in
    merchant_type. GenerationTrackerFR.update_history then routes anything carrying that
    tag to a separate compte_courant_transactions ledger instead of the credit-card
    transactions stream, since a direct debit was never a card charge to begin with.
    """
    def __init__(self, user_financial_profile):
        super(PrelevementSEPA, self).__init__(user_financial_profile)
        self.recurring_transactions = self.plan_recurring_transactions()
        self.charged_subscriptions = []

    def update(self, transactions, all_transactions, today):
        for transaction in self.recurring_transactions:
            if today == datetime.strptime(transaction.timestamp, FORMAT_CODE):
                transactions.insert(0, transaction)
                self.charged_subscriptions.append(transaction)

    def prompt_text(self, **kwargs):
        return None

    def plan_recurring_transactions(self):
        from dateutil.rrule import rrule, MONTHLY

        def get_charge_dates(charge_every_n_months, day_of_month_to_charge,
                              starting_timestamp="2023-01-01 00:00:00",
                              ending_timestamp="2029-12-31 23:59:59"):
            start_date = datetime.strptime(starting_timestamp, FORMAT_CODE)
            end_date = datetime.strptime(ending_timestamp, FORMAT_CODE)
            return list(rrule(
                freq=MONTHLY, dtstart=start_date, until=end_date,
                interval=charge_every_n_months, bymonthday=[day_of_month_to_charge]
            ))

        subscriptions = self.user_financial_profile.subscriptions
        for i in range(len(subscriptions)):
            subscriptions[i]["std"] = 0
        billing = self.user_financial_profile.recurring_variable_bills
        recurring_transactions = []
        for item in subscriptions + billing:
            for date in get_charge_dates(item["charge_frequency_month"], item["date_to_charge"]):
                recurring_transactions.append(Transaction(
                    timestamp=date.strftime(FORMAT_CODE),
                    merchant_name=item["merchant_name"],
                    merchant_type=f"{item['product_description']} (prelevement SEPA)",
                    card_present_or_not="no",
                    amount=round(item["amount"] + np.random.normal() * item["std"], 2)
                ))
        return recurring_transactions


class RemboursementCarteFR(Rule):
    """Interest rate is capped by the French taux d'usure (Code de la consommation,
    recalculated quarterly by Banque de France), which is bracket-dependent on the
    outstanding balance rather than a single flat rate. Approximate monthly-equivalent
    brackets below are derived from Banque de France Q1 2026 published annual rates
    for credit renouvelable (~23.56% APR <= EUR3000, ~15.87% APR EUR3001-6000); a further
    bracket is extrapolated for larger balances, consistent with the general pattern of
    usury caps decreasing as loan size increases. These should be refreshed quarterly
    against the actual published Banque de France rates rather than treated as permanent
    constants.
    """
    BALANCE_BRACKETS = [
        (3000, 0.2356 / 12),
        (6000, 0.1587 / 12),
        (float("inf"), 0.10 / 12),
    ]

    def __init__(self, user_financial_profile):
        self.payment_date = np.random.randint(1, 26)
        self.interest_charge_date = self.payment_date + 2
        self.payment_due, self.interest_due = 0, 0
        self.autopay = user_financial_profile.payment_habit == "automatic_payment"

    def _interest_rate_for_balance(self, balance):
        for cap, monthly_rate in self.BALANCE_BRACKETS:
            if balance <= cap:
                return monthly_rate
        return self.BALANCE_BRACKETS[-1][1]

    def update(self, transactions, all_transactions, today):
        if today.day == self.payment_date:
            self.payment_due = self.compute_payment_due_n_days_ago(all_transactions, today, n=15)
            if self.payment_due > 0.001 and self.autopay:
                transactions.insert(0, Transaction(
                    timestamp=today.strftime(FORMAT_CODE),
                    merchant_name=FR_PAYMENT_MERCHANT_NAME,
                    merchant_type="payment",
                    card_present_or_not="no",
                    amount=-round(self.payment_due, 2)
                ))
        if today.day == self.interest_charge_date:
            late_payment_due = self.compute_payment_due_n_days_ago(all_transactions, today, n=17)
            rate = self._interest_rate_for_balance(late_payment_due)
            self.interest_due = late_payment_due * rate
            if self.interest_due > 0.001:
                transactions.insert(0, Transaction(
                    timestamp=today.strftime(FORMAT_CODE),
                    merchant_name="interets debiteurs",
                    merchant_type="credit interest",
                    card_present_or_not="no",
                    amount=round(self.interest_due, 2)
                ))

    def prompt_text(self, **kwargs):
        today = kwargs.get('today')
        if today.day - 1 == self.payment_date and self.payment_due > 0.001:
            if self.autopay:
                return f"Reminder: An autopayment of EUR{round(self.payment_due, 2)} is posted today. Thank you! Please also pay attention to your compte courant balance."
            else:
                return f"Reminder: Your payment of EUR{round(self.payment_due, 2)} is due today. Please submit a payment immediately or you would be charged interest (taux d'usure capped, bracket-dependent on your balance)."
        if today.day - 1 == self.interest_charge_date and self.interest_due > 0.001:
            return f"Notification: You are charged interest (interets debiteurs) of EUR{round(self.interest_due, 2)}."

    def compute_payment_due_n_days_ago(self, all_transactions, today, n):
        target_date_n_days_ago = today - timedelta(days=n)
        relevant_transactions_start_index = bisect_left(
            [datetime.strptime(t.timestamp, FORMAT_CODE) for t in all_transactions],
            target_date_n_days_ago
        )
        if relevant_transactions_start_index == 0:
            return 0
        starting_running_balance = sum(t.amount for t in all_transactions[:relevant_transactions_start_index])
        cumulative_payment_after_cutoff = 0.0
        for transaction in all_transactions[relevant_transactions_start_index:]:
            if transaction.merchant_type == "payment":
                cumulative_payment_after_cutoff += abs(transaction.amount)
        payment_due = starting_running_balance - cumulative_payment_after_cutoff
        return max(0.0, payment_due)


class LastTimeCarburant(Rule):
    """Same mechanic as LastTimeGas, but detects French merchant_type vocabulary
    (carburant / station-service) instead of the US "gas" substring.
    """
    def __init__(self, user_financial_profile):
        self.activate = user_financial_profile.car_ownership != "no_car"
        self.n_days_ago = 0

    def update(self, transactions, all_transactions, today):
        if self.activate:
            self.n_days_ago += 1
            for transaction in transactions:
                if "carburant" in transaction.merchant_type.lower() or "station-service" in transaction.merchant_type.lower():
                    self.n_days_ago = 0

    def prompt_text(self, **kwargs):
        if not self.activate:
            return None
        n_days_ago = int(self.n_days_ago) if not math.isnan(self.n_days_ago) else "nan"
        if self.n_days_ago > 30:
            return f"You did carburant refilling {n_days_ago} days ago. Your fuel is running low."
        return f"You did carburant refilling {n_days_ago} days ago. A normal frequency will be 1x per 2-4 weeks."


class CompteCourantFR(Rule):
    """Salary is paid monthly in France (not bi-weekly), and income brackets are floored
    at the real net SMIC (~EUR1478/month as of June 2026, government-set minimum wage),
    not an arbitrary low placeholder.
    """
    INCOME_BRACKETS = {
        "no income": 500,
        "low income": 1500,
        "med income": 2800,
        "high income": 4500,
    }
    DEFAULT_SALARY = 8500  # "very high income"
    SALARY_CADENCE_DAYS = 30

    def __init__(self, user_financial_profile):
        self.salary = self.INCOME_BRACKETS.get(user_financial_profile.income_level, self.DEFAULT_SALARY)
        self.salary_arrives_in_n_days = 1
        self.balance = 5000

    def update(self, transactions, all_transactions, today):
        self.salary_arrives_in_n_days -= 1
        if self.salary_arrives_in_n_days == 0:
            self.balance += self.salary
            self.salary_arrives_in_n_days = self.SALARY_CADENCE_DAYS
        for transaction in transactions:
            is_card_payment = any(name in transaction.merchant_name for name in PAYMENT_MERCHANT_NAMES)
            is_sepa_debit = "prelevement" in transaction.merchant_type.lower()
            if is_card_payment or is_sepa_debit:
                self.balance -= abs(transaction.amount)
            self.balance = round(self.balance, 2)

    def prompt_text(self, **kwargs):
        if self.salary <= 0:
            return None
        out = f"Your current compte courant balance is EUR{self.balance}."
        if self.balance < 1000:
            out += (f"\nYour compte courant balance is running low as EUR{self.balance}. Remember to have "
                     "enough balance to pay off your credit card balance. Please reduce spending.")
        return out


class CreditDisponibleFR(Rule):
    """CreditAvailability equivalent. Uses a "depassement-credit" sentinel instead of the
    US "charge-off-warning", and EU consumer-protection framing (referencing the FICP -
    Fichier des Incidents de remboursement des Credits aux Particuliers, the real French
    national credit-incident registry maintained by Banque de France) instead of the
    original's "you will be prosecuted" language, which doesn't reflect how either
    country's consumer credit law actually works.
    """
    def __init__(self, user_financial_profile):
        super(CreditDisponibleFR, self).__init__(user_financial_profile)
        self.credit_avail = self.user_financial_profile.credit_limit
        self.charge_off_count = 0

    def update(self, transactions, all_transactions, today):
        for transaction in transactions:
            self.credit_avail -= transaction.amount
        if self.credit_avail < 0:
            transactions.insert(0, Transaction(
                timestamp=today.strftime(FORMAT_CODE),
                merchant_name="depassement-credit",
                merchant_type="depassement-credit",
                card_present_or_not="depassement-credit",
                amount=0
            ))

    def prompt_text(self, **kwargs):
        if self.credit_avail < 0:
            self.charge_off_count += 1
            payment_to_make = round(abs(self.credit_avail) + self.user_financial_profile.credit_limit, 2)
            return (f"ATTENTION: You have exceeded your authorized credit limit (depassement-credit). "
                    f"Please submit a payment of EUR{payment_to_make} promptly. This is occurrence "
                    f"{self.charge_off_count} of this warning. Continued non-payment can incur "
                    "additional fees and, under French consumer credit law, may lead to a report to "
                    "the Banque de France's FICP (Fichier des Incidents de remboursement des Credits "
                    "aux Particuliers) national credit-incident registry.")
        return f"Your available credit: {round(self.credit_avail, 2)}."


class SCASeuil(Rule):
    """Commission Delegated Regulation (EU) 2018/389 (RTS on Strong Customer
    Authentication under PSD2). Contactless payments are SCA-exempt up to EUR50/transaction
    AND EUR150 cumulative since the last authentication (or 5 consecutive transactions);
    remote/card-not-present payments are exempt up to EUR30/transaction AND EUR100
    cumulative (or 5 consecutive transactions). Whichever cap is hit first resets the
    cumulative counter (as if authentication occurred). This is new behavior with no US
    equivalent - it doesn't exist in generation_tracker.py at all.
    """
    CONTACTLESS_TXN_CAP = 50
    CONTACTLESS_CUM_CAP = 150
    REMOTE_TXN_CAP = 30
    REMOTE_CUM_CAP = 100
    CONSECUTIVE_CAP = 5
    # merchant_type substrings identifying transactions that are not a card purchase by
    # the user in the moment (system-injected payments/interest/SEPA debits), which are
    # out of scope for per-purchase SCA.
    NON_PURCHASE_MARKERS = ("payment", "credit interest", "prelevement", "sepa")

    def __init__(self, user_financial_profile):
        self.contactless_cum = 0.0
        self.contactless_count = 0
        self.remote_cum = 0.0
        self.remote_count = 0
        self.sca_events_today = []

    def _is_purchase(self, transaction):
        merchant_type = transaction.merchant_type.lower()
        return transaction.amount > 0 and not any(m in merchant_type for m in self.NON_PURCHASE_MARKERS)

    def update(self, transactions, all_transactions, today):
        self.sca_events_today = []
        for t in transactions:
            if not self._is_purchase(t):
                continue
            amount = abs(t.amount)
            contactless = t.card_present_or_not == "yes"
            txn_cap = self.CONTACTLESS_TXN_CAP if contactless else self.REMOTE_TXN_CAP
            cum_cap = self.CONTACTLESS_CUM_CAP if contactless else self.REMOTE_CUM_CAP
            cum_attr = "contactless_cum" if contactless else "remote_cum"
            count_attr = "contactless_count" if contactless else "remote_count"
            cum = getattr(self, cum_attr)
            count = getattr(self, count_attr)

            if amount > txn_cap:
                self.sca_events_today.append(("contactless" if contactless else "remote", amount, "over the per-transaction cap"))
                setattr(self, cum_attr, 0.0)
                setattr(self, count_attr, 0)
                continue
            if cum + amount > cum_cap or count + 1 > self.CONSECUTIVE_CAP:
                self.sca_events_today.append(("contactless" if contactless else "remote", amount, "over the cumulative/consecutive cap"))
                setattr(self, cum_attr, 0.0)
                setattr(self, count_attr, 0)
            else:
                setattr(self, cum_attr, cum + amount)
                setattr(self, count_attr, count + 1)

    def prompt_text(self, **kwargs):
        parts = []
        for kind, amount, reason in self.sca_events_today:
            parts.append(f"PSD2 note: a {kind} payment of EUR{amount:.2f} required Strong Customer Authentication (PIN or bank app confirmation) because it was {reason}.")
        parts.append(
            f"Contactless payments are exempt from authentication up to EUR{self.CONTACTLESS_TXN_CAP}/tap and "
            f"EUR{self.CONTACTLESS_CUM_CAP} cumulative (currently EUR{round(self.contactless_cum, 2)} used, "
            f"{self.contactless_count}/{self.CONSECUTIVE_CAP} consecutive taps); online/remote payments are exempt "
            f"up to EUR{self.REMOTE_TXN_CAP} and EUR{self.REMOTE_CUM_CAP} cumulative (currently "
            f"EUR{round(self.remote_cum, 2)} used, {self.remote_count}/{self.CONSECUTIVE_CAP} consecutive). "
            "Beyond these, authentication is required before the payment can go through."
        )
        return " ".join(parts)


class RandomEventsFR(RandomEvents):
    def __init__(self, user_financial_profile, random_event_p):
        with open("./Generators/random_events_fr.json", "r") as f:
            self.events = json.load(f)
        self.random_event_p = random_event_p


class GenerationTrackerFR(GenerationTracker):
    def __init__(self, user_persona: UserPersona, user_financial_profile: UserFinancialProfile, cfg):
        self.cfg = cfg
        self.user_persona = user_persona
        self.user_financial_profile = user_financial_profile
        self.applied_rules = [
            HolidayFR         (None),
            AmountPolarity    (None),
            PrelevementSEPA   (user_financial_profile),
            RemboursementCarteFR(user_financial_profile),
            LastTimeCarburant (user_financial_profile),
            LastTimeGrocery   (user_financial_profile),
            RandomEventsFR    (user_financial_profile, self.cfg.experiment.random_event_p),
            SCASeuil          (user_financial_profile),
            CompteCourantFR   (user_financial_profile),
            CreditBalance     (user_financial_profile),
            CreditDisponibleFR(user_financial_profile),  # CompteCourantFR, CreditBalance and CreditDisponibleFR must be placed at last.
        ]
        start_date = datetime.strptime("2024-01-01", "%Y-%m-%d")
        self.today = start_date + timedelta(days=np.random.randint(0, 365))
        print(self.today)
        self.transactions = []
        # Recurring SEPA direct debits (prelevement SEPA) are a bank-account pull, not a
        # card charge (Regulation (EU) 260/2012) - kept out of self.transactions (the
        # credit-card stream) and tracked here instead. See update_history() below.
        self.compte_courant_transactions = []
        self.trajectory_plans = []

    def update_history(self, user_prompt, response_text):
        try:
            trajectory_plan, transactions = self.parse_transactions(response_text)
            transactions = [Transaction(**t) for t in transactions]
            if any(["deposit" in t.merchant_name.lower() or "deposit" in t.merchant_type.lower() for t in transactions]):
                raise Exception("Very likely a 'deposit' event is generated, which will mess up the generation.")
            for t in transactions:
                datetime.strptime(str(t.timestamp), FORMAT_CODE)  # validate all the timestamp has correct format.
        except:
            print("unsuccessful generation.")
            return False

        for ruleobj in self.applied_rules:
            ruleobj.update(transactions, self.transactions, self.today)

        # Split the day's events: SEPA direct debits go to the compte courant ledger,
        # everything else (card purchases, card payments, card interest) stays on the
        # credit-card stream.
        sepa_debits = [t for t in transactions if "prelevement" in t.merchant_type.lower()]
        card_transactions = [t for t in transactions if "prelevement" not in t.merchant_type.lower()]
        self.compte_courant_transactions = self.compte_courant_transactions + sepa_debits
        self.transactions = self.transactions + card_transactions

        self.trajectory_plans.append({
            "date": self.today.strftime("%Y-%m-%d"),
            "user_prompt": user_prompt,
            "trajectory_plan": trajectory_plan
        })
        self.today = self.today + timedelta(days=1)
        return True

    def export(self, export_json: str):
        assert export_json.endswith(".json")
        out = {}
        out["user_persona"] = self.user_persona.asdict()
        out["user_financial_profile"] = self.user_financial_profile.asdict()
        out["transactions"] = [t.asdict() for t in self.transactions]
        out["compte_courant_transactions"] = [t.asdict() for t in self.compte_courant_transactions]
        out["trajectory_plans"] = self.trajectory_plans
        with open(export_json, "w") as f:
            json.dump(out, f, indent=4)
