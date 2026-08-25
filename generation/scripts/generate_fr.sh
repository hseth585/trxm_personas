#!/bin/bash
# French/EU-regulation-aware transaction generation (PLAN_EUROPE_FR.md, Step 3 + 4).
# Uses GenerationTrackerFR (Generators/generation_tracker_fr.py), auto-selected by
# Generator based on each user_persona's country field.
python main.py experiment=generate_fr \
    experiment.json_name="000000" \
    experiment.start_idx=0 \
    experiment.end_idx=5 \
    data.augmented_persona_path=./personas/augmented_persona_fr \
    data.export_path=generated_transactions_fr/
