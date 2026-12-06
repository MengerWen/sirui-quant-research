#!/usr/bin/env bash
set -euo pipefail

REPO=/home/wenjie/src/sirui-quant-research
STUDY=/home/wenjie/hdd-store/outputs/sirui/ml-no-rf-development/mlnorf_development_20260819T025951Z_9145ecae
RUN_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
RUN_ID=$(basename "$RUN_ROOT")
OUTPUT_ROOT="$RUN_ROOT/output"
SCRATCH_ROOT="/home/wenjie/hdd-store/scratch/sirui/$RUN_ID"
PROGRESS_PATH="$RUN_ROOT/progress.json"
: "${EXPECTED_REVISION:?EXPECTED_REVISION is required}"

cd "$REPO"
source scripts/server-env.sh
test "$(git branch --show-current)" = main
test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain=v1)"
mkdir -p "$SCRATCH_ROOT/tmp"
export TMPDIR="$SCRATCH_ROOT/tmp"

python scripts/run_guarded.py \
  --name "$RUN_ID" \
  --memory-max 100G \
  --manifest-pointer --manifest-out "$RUN_ROOT/guard_manifest.json" \
  --log "$RUN_ROOT/formal.log" \
  --lock-name heavy_task \
  --watchdog-timeout 43200 \
  --watchdog-check-interval 30 \
  --watchdog-path "$PROGRESS_PATH" \
  --watchdog-cpu-progress \
  -- python scripts/run_intraday_ml_all14_final_posthoc.py \
    --selection "$STUDY/lifecycle/design_selection_20260819T142440Z_9145ecae/AUTOMATIC_SELECTION.json" \
    --original-freeze "$STUDY/runs/freeze_20260819T142514Z_9145ecae/output/DESIGN_FREEZE.json" \
    --dataset-manifest "$STUDY/runs/dataset_build_20260819T030053Z_9145ecae/output/dataset/MANIFEST.json" \
    --development-feature-root /home/wenjie/hdd-store/outputs/sirui/ml-norf-performance-v2/real_dataset/dataset/features_same_day_robust_z_clip10 \
    --development-label-root /home/wenjie/hdd-store/outputs/sirui/ml-norf-performance-v2/real_dataset/dataset/labels_development \
    --final-feature-root /home/wenjie/hdd-store/outputs/sirui/ml-norf-performance-v2/real_dataset/dataset/features_same_day_robust_z_clip10 \
    --final-label-root "$STUDY/capabilities/final_290d9ea94c6ab173/labels" \
    --formal-prediction-root "$STUDY/runs/final_prediction_20260819T145042Z_9145ecae/output/predictions" \
    --config "$REPO/因子/algobench/configs/intraday_ml_open5m_total127_v1.yaml" \
    --output-root "$OUTPUT_ROOT" \
    --progress "$PROGRESS_PATH" \
    --business-revision "$EXPECTED_REVISION"
