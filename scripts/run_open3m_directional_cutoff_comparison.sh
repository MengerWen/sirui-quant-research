#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd -P)"
cd "$REPO_ROOT"
source scripts/server-env.sh

RUN_ID="${1:?run id required}"
RUN_OUTPUT="/home/wenjie/hdd-store/outputs/sirui/open3m-directional/$RUN_ID"
FORMAL_OUTPUT="$RUN_OUTPUT/formal/algobench"
RESULT_OUTPUT="$RUN_OUTPUT/comparison"
LOCAL_ROOT="/home/wenjie/${RUN_ID}-runtime"
SOURCE_FULL="/home/wenjie/hdd-store/outputs/sirui/open3m-fixed-history/open3m_fixed_history_20250102_20260731_20260804T093315Z_a429f9f9_5952f3e4/algobench"
INTERDAY_LABELS="/home/wenjie/hdd-store/outputs/sirui/open3m-interday-count-comparison/open3m_interday_count_boundary_l1_20250102_20260731_20260805T090000Z_a429f9f9/labels/open3m_d2_open_and_l1_snapshot_vwap0930_0933.parquet"
REGISTRY="/home/wenjie/hdd-store/sirui-quant-research/PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml"
LOG="$RUN_OUTPUT/logs/comparison_cutoff_20260701.log"
GUARD_MANIFEST="$RUN_OUTPUT/guards/comparison_cutoff_20260701.manifest.json"

[[ "$(find "$FORMAL_OUTPUT/panel_win0930_0933/shards" -maxdepth 1 -name 'date=*.parquet' | wc -l)" -eq 110 ]]
[[ "$(find "$FORMAL_OUTPUT/panel_win0930_0933/shards" -maxdepth 1 -name 'date=*.parquet' -printf '%f\n' | sort | tail -1)" = "date=2026-07-01.parquet" ]]
[[ ! -e "$RESULT_OUTPUT/COMPLETE" ]]
mkdir -p "$RESULT_OUTPUT" "$LOCAL_ROOT/comparison-cutoff" "$(dirname "$LOG")" "$(dirname "$GUARD_MANIFEST")"
if [[ -e "$LOG" ]]; then
  mv "$LOG" "$LOG.previous.$(date -u +%Y%m%dT%H%M%SZ)"
fi
if [[ -e "$GUARD_MANIFEST" ]]; then
  mv "$GUARD_MANIFEST" "$GUARD_MANIFEST.previous.$(date -u +%Y%m%dT%H%M%SZ)"
fi

python -u scripts/run_guarded.py \
  --name "directional_comparison_cutoff_20260701" \
  --memory-max 100G \
  --lock-name heavy_task \
  --manifest-pointer --manifest-out "$GUARD_MANIFEST" \
  --log "$LOG" \
  --poll-interval 1 \
  --watchdog-timeout 7200 \
  --watchdog-check-interval 30 \
  --watchdog-path "$RESULT_OUTPUT" \
  --watchdog-cpu-progress \
  --watchdog-cpu-min-delta-seconds 60 \
  -- \
  python -u scripts/compare_open3m_directional_count_factors.py \
    --source-root "$FORMAL_OUTPUT" \
    --interday-labels "$INTERDAY_LABELS" \
    --intraday-labels-root "$SOURCE_FULL" \
    --output-root "$RESULT_OUTPUT" \
    --registry "$REGISTRY" \
    --scratch-root "$LOCAL_ROOT/comparison-cutoff" \
    --compute-workers 16 \
    --persist-workers 4

[[ -s "$RESULT_OUTPUT/COMPLETE" ]]
python - "$RESULT_OUTPUT/run_manifest.json" <<'PY'
import json
from pathlib import Path
import sys

manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
periods = {row["period_id"]: row for row in manifest["periods"]}
assert periods["2026q2"]["trading_days"] == 60
assert periods["2026_to_20260701"]["trading_days"] == 110
assert periods["2026_to_20260701"]["end"] == "2026-07-01"
assert manifest["daily_ic_rows"] == 110 * 55 * 5 * 3
assert manifest["comparison_rows_all_55"] == 2 * 55 * 5 * 3
assert manifest["comparison_rows_valid_54"] == 2 * 54 * 5 * 3
PY
date -u +'%Y-%m-%dT%H:%M:%SZ' > "$RUN_OUTPUT/CUTOFF_20260701_COMPLETE"
cp "$RUN_OUTPUT/CUTOFF_20260701_COMPLETE" "$RUN_OUTPUT/COMPLETE"
