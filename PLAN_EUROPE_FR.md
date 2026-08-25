# PersonaLedger — France Pipeline Plan

## Goal
Adapt the PersonaLedger synthetic transaction pipeline for French customers: French personas, EUR currency, French merchants, and a SEPA/PSD2-aware rule engine.

---

## Step 1 — French Persona Generation ✅ Done (pivoted: downloaded, not generated)

The existing Nemotron dataset is entirely US-generated. The original plan was to generate a fresh set of 100K synthetic French personas using Llama-3.3-70B. Instead, we found and downloaded NVIDIA's actual published `nvidia/Nemotron-Personas-France` dataset — real, already grounded in French cities/départements, occupations, and demographics, and an order of magnitude larger (1M personas) than planned. `Generators/persona_generator_fr.py` was never written as a result.

**Output:** `personas/nemotron_persona_fr/` (1000 batch files, 1M personas; richer schema than `nemotron_persona/` — see Files table below)

---

## Step 2 — French Persona Augmentation ✅ Implemented, run for 1,000-user pilot

The financial profile inference (Step 1 of the original pipeline) is steered by few-shot examples that contain US merchants (GEICO, FPL, AT&T, ESPN+). We built French equivalents.

**Changes:**
- New parallel directory `Generators/fewshot_examples_fr/*.json` (7 files) with French personas (EDF, Orange, AXA, MAIF, Trésor Public, etc.) — the original 7 `fewshot_examples/*.json` were **kept, not replaced**, so the US pipeline still works unmodified (deviation from the original "replace all 7" wording).
- Updated the DSPy prompt in `generator_more_info.py` to reference French subscription services (generically — merchant examples for both countries live in `prompt.py`'s `COUNTRY_CONTEXT`)
- Recalibrated credit limit from USD (+$4,000) to EUR (+€1,000), parameterized via `cfg.experiment.credit_limit_offset`
- Added `country: str = "USA"` field to `UserFinancialProfile` (default-backward-compatible)

**Output:** `personas/augmented_persona_fr/` — 1,000 users generated so far (5 of 1000 possible batch files), not the full 1M.

---

## Step 3 — Transaction Sequence Generation ✅ Implemented, smoke-tested only

The LLM system prompt has no geographic grounding, causing it to default to US merchants. We inject explicit French context.

**Changes:**
- `prompt.py`: added a `COUNTRY_CONTEXT` dict and a `country` parameter on `system_prompt()`, injecting French merchant categories (Carrefour, Leclerc, Total Énergies, Pharmacie, Décathlon…), renaming "bi-weekly salary" → "monthly salary", renaming "payment thank you" → "remboursement carte"
- **Bug caught and fixed during testing**: `generation_tracker.py`'s `DebitCard` rule recognized payments by checking `"payment" in merchant_name` — renaming to "remboursement carte" would have silently broken debit-balance tracking for French users, since that string doesn't contain "payment". Fixed by generalizing the check to `PAYMENT_MERCHANT_NAMES`, sourced from `COUNTRY_CONTEXT` (single source of truth for both country's payment-merchant-name strings).
- New config: `config/experiment/generate_fr.yaml` — FR-specific data paths (`data.augmented_persona_path`, `data.export_path`) are passed via CLI override rather than baked into the experiment config, consistent with how Step 2's script works.

---

## Step 4 — SEPA/PSD2-Aware Rule Engine ✅ Implemented

The existing rule engine (`generation_tracker.py`) is US-specific across the board. We built a parallel French engine (`Generators/generation_tracker_fr.py`) without modifying the original — rules that aren't country-specific (`AmountPolarity`, `CreditBalance`, `LastTimeGrocery`) are reused directly rather than duplicated.

Several of the actual implementations came out more specific than the plan originally sketched, once each rule's real regulatory basis was checked. Actual values below (see `PLAN_EUROPE_FR.md` conversation history / commit for citations):

| US Rule | French Replacement | Actual implementation |
|---|---|---|
| `Holiday` (US federal) | `HolidayFR` | `holidays.FR()`. Additionally special-cases May 1st (Fête du Travail): Code du travail Art. L3133-4 legally mandates most businesses close that day, unlike the other 10 French holidays or any US holiday — this is called out explicitly in the prompt text, not just a generic notification. |
| `Subscriptions` | `PrelevementSEPA` | Regulation (EU) 260/2012. **Structurally split**, not just relabeled: a `prélèvement SEPA` is a bank-account pull, not a card charge, so these transactions are now routed to a *separate* `compte_courant_transactions` ledger in the export (not the credit-card `transactions` stream), and `CompteCourantFR` deducts them from the compte courant balance directly. |
| `PaymentAndInterest` | `RemboursementCarteFR` | Interest rate is **bracket-dependent on outstanding balance**, not a flat rate — approximated from Banque de France Q1 2026 published taux d'usure for crédit renouvelable (~23.56%/12 for balances ≤€3,000, ~15.87%/12 for €3,001–6,000, ~10%/12 extrapolated above that). Needs refreshing quarterly against actual published rates. |
| `DebitCard` (bi-weekly, USD) | `CompteCourantFR` | Monthly salary cadence (not bi-weekly). Income brackets floored at real net SMIC (~€1,478/month, June 2026), not the originally-planned €700 (which doesn't correspond to any real full-time French wage): no income=€500, low=€1,500, med=€2,800, high=€4,500, very high=€8,500. |
| `CreditAvailability` ("charge-off") | `CreditDisponibleFR` | `dépassement-crédit` sentinel. Prompt text references the FICP (Fichier des Incidents de remboursement des Crédits aux Particuliers) — the real Banque de France credit-incident registry — instead of the original's fictional "prosecuted crime" framing. |
| `LastTimeGas` | `LastTimeCarburant` | Detects `carburant`/`station-service` merchant types. |
| *(new)* | `SCASeuil` | Commission Delegated Regulation (EU) 2018/389, the RTS on Strong Customer Authentication under PSD2. Stateful, not a flat threshold: contactless exempt ≤€50/transaction **and** ≤€150 cumulative since last authentication (or 5 consecutive transactions); remote/CNP exempt ≤€30/transaction **and** ≤€100 cumulative (or 5 consecutive). Verified end-to-end in a smoke test (cumulative correctly climbed, then correctly reset once a cap was crossed). |

**New file:** `Generators/random_events_fr.json` — 60 deduplicated events (source `random_events.json` had 80 with an accidental duplicate block), `$`→`EUR` swapped, plus targeted substitutions for genuinely US-specific mechanisms: co-pay → dépassement d'honoraires (Sécurité Sociale/mutuelle reimbursement framing), property tax → taxe foncière (billed by Trésor Public, not escrowed — US "mortgage escrow" phrasing removed), passport renewal → mairie appointment + timbre fiscal.

**Known gap, not yet resolved**: `PrelevementSEPA` transactions are tagged `(prélèvement SEPA)` and split out at generation time, but nothing downstream (`postprocess.py`, the illiquidity/identity-theft eval tasks) has been checked for whether it expects a `compte_courant_transactions` key in the export. Verified `postprocess.py`'s existing `"charge-off"` sentinel check is untouched by this (it reads a country-agnostic timestamp marker set directly in `generator.py`, not `CreditDisponibleFR`'s per-turn `"dépassement-crédit"` marker), so no fix was needed there — but the new export key hasn't been validated against the full postprocess → task_creation pipeline.

---

## Files Created / Modified (actual, as of this implementation)

| File | Action |
|---|---|
| `personas/nemotron_persona_fr/` | New — **downloaded**, not generated: real `nvidia/Nemotron-Personas-France` dataset (1M personas, richer schema than originally planned — includes `commune`, `departement`, `cultural_background`, `household_type`; no `bachelors_field`). Step 1 pivoted from "generate synthetic personas with Llama" to "use NVIDIA's actual published French dataset." `Generators/persona_generator_fr.py` was never written as a result. |
| `Generators/fewshot_examples_fr/*.json` | New (7 files) — **parallel directory**, not a replacement of the original 7 `fewshot_examples/*.json` (which are untouched, so the US pipeline still works unmodified). Built from real downloaded French personas with hand-authored financial profiles. |
| `Generators/fewshot_examples_fr_english/*.json` | New (7 files) — English translations of the above, for human review only; not used by the pipeline. |
| `Generators/generation_tracker_fr.py` | New — see Step 4 table above. |
| `Generators/random_events_fr.json` | New — see Step 4 above. |
| `config/experiment/generate_more_info_fr.yaml` | New — `country: France`, `credit_limit_offset: 1000`, `fewshot_examples_path: Generators/fewshot_examples_fr`. |
| `config/experiment/generate_fr.yaml` | New — mirrors `generate.yaml`; FR-specific data paths passed via CLI override, not baked into the experiment config (see Run Order). |
| `config/config.yaml` | Modified — `model.model_id` and `model.tensor_parallel_size` updated for this box's local model path and 4-GPU setup (unrelated to France work, but touched during vLLM deployment). |
| `utils/dataobjs.py` | Modified — `UserFinancialProfile` gained `country: str = "USA"` (default-backward-compatible). `UserPersona` gained optional FR-schema fields (`uuid`, `cultural_background`, `skills_and_expertise`, `hobbies_and_interests`, `household_type`, `commune`, `departement`, `country`) plus made `bachelors_field` optional, so `UserPersona(**item["user_persona"])` doesn't crash on the real French persona schema, which has extra fields and lacks `bachelors_field`. |
| `Generators/prompt.py` | Modified — added `COUNTRY_CONTEXT` dict (USA/France), `system_prompt()` takes a `country` param, genericized the subscriptions-services example list. |
| `Generators/generator_more_info.py` | Modified — `fewshot_examples_path`, `credit_limit_offset`, `country` all parameterized via `cfg.experiment` (defaults preserve US behavior unchanged). |
| `Generators/generation_tracker.py` | Modified — `DebitCard`'s payment-detection substring check (`"payment" in merchant_name`) generalized to `PAYMENT_MERCHANT_NAMES` (sourced from `COUNTRY_CONTEXT`), so it still recognizes `"remboursement carte"` for French users. This was a real bug caught during Step 3 testing, not a stylistic choice. |
| `Generators/generator.py` | Modified — dispatches `GenerationTrackerFR` vs `GenerationTracker` per-user based on `user_persona.country`. |
| `Generators/postprocess.py` | **Not modified** — checked, and no change is needed (see Step 4 "known gap" note above for what *wasn't* checked). |
| `scripts/generate_financial_info_fr.sh` | New — runs Step 2 across all 1000 `nemotron_persona_fr` batch files, capped at 40 parallel workers (not 1000, unlike the original US script's one-process-per-file pattern). |
| `scripts/generate_fr.sh` | New — runs Step 3+4 (they're combined at runtime via `generator.py`'s country dispatch). |
| `Generators/persona_generator_fr.py` | **Not created** — superseded by the Step 1 pivot to downloading real data. |
| `config/experiment/generate_french_personas.yaml` | **Not created** — same reason. |

---

## Actual Progress So Far

- **Step 1**: Done (via download, not generation) — 1M French personas at `personas/nemotron_persona_fr/`.
- **Step 2**: Done for a 1,000-user pilot sample (`personas/augmented_persona_fr/`), not the full 1M — spot-checked and translated to English for review at `personas/augmented_persona_fr_100_english_sample.md`.
- **Step 3 + Step 4**: Code complete and smoke-tested (few-day runs against a local vLLM server), not yet run at any real scale.
- **Local vLLM server**: `meta-llama/Llama-3.3-70B-Instruct` weights (downloaded from the `unsloth` mirror after the gated `meta-llama` repo access request stalled) at `/root/models/70B`, served via a dedicated venv at `generation/.venv_vllm/`. Does **not** persist across sessions — must be restarted each time (`vllm serve /root/models/70B --host localhost --port 8000 --tensor-parallel-size 4 --trust-remote-code`, with `TRITON_PTXAS_PATH` unset — this box's base image sets it to an incompatible system CUDA 13.0 `ptxas`, which breaks triton's PTX version check against the pinned CUDA 12.8 stack).

## Run Order (updated)

```bash
# Step 1 — already done; data lives at personas/nemotron_persona_fr/ (no script to re-run
# unless refreshing from the nvidia/Nemotron-Personas-France dataset).

# vLLM server must be running first (see "Local vLLM server" above).

bash scripts/generate_financial_info_fr.sh                 # Step 2
bash scripts/generate_fr.sh                                # Step 3 + 4
python main.py experiment=postprocess ...                  # Step 5a (untouched, not FR-validated)
python main.py experiment=task_creation ...                # Step 5b (untouched, not FR-validated)
```
