#!/bin/bash
# French persona augmentation (PLAN_EUROPE_FR.md, Step 2).
# personas/nemotron_persona_fr has 1000 batch files (000000-000999), so unlike
# generate_financial_info.sh we cap concurrency instead of launching one process per file.
PARALLEL_JOBS="${PARALLEL_JOBS:-40}"

seq -w 0 999 | xargs -P "$PARALLEL_JOBS" -I{} python main.py \
    experiment=generate_more_info_fr \
    experiment.file_idx=000{} \
    data.persona_path=./personas/nemotron_persona_fr \
    data.augmented_persona_path=./personas/augmented_persona_fr
