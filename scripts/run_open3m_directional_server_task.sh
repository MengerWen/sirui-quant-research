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
LOG_ROOT="$RUN_OUTPUT/logs"
GUARD_ROOT="$RUN_OUTPUT/guards"

SOURCE_2026="/home/wenjie/hdd-store/outputs/sirui/open3m-fixed-history/open3m_fixed_history_20260105_latest_20260803T032516Z_a429f9f9_38d65485/algobench"
SOURCE_FULL="/home/wenjie/hdd-store/outputs/sirui/open3m-fixed-history/open3m_fixed_history_20250102_20260731_20260804T093315Z_a429f9f9_5952f3e4/algobench"
INTERDAY_LABELS="/home/wenjie/hdd-store/outputs/sirui/open3m-interday-count-comparison/open3m_interday_count_boundary_l1_20250102_20260731_20260805T090000Z_a429f9f9/labels/open3m_d2_open_and_l1_snapshot_vwap0930_0933.parquet"
CONTINUATION="/home/wenjie/hdd-store/outputs/sirui/open3m-fixed-history/open3m_fixed_history_20260105_latest_20260803T032516Z_a429f9f9_38d65485/continuations/open3m_fixed_history_20260105_latest_20260803T032516Z_a429f9f9_38d65485"
RUN_CONFIG="$CONTINUATION/interval_bench_config.yaml"
INTERVAL_CONTRACT="$CONTINUATION/INTERVAL_CONTRACT.json"
FROZEN_PARAMETERS="/home/wenjie/hdd-store/scratch/sirui/open3m-continuous-feasibility/open3m_evaluation_full_20260729T205508Z_a429f9f9/runtime-bundle"
STUDY_CONFIG="/home/wenjie/hdd-store/sirui-quant-research/因子/algobench/configs/formal_logic_intraday_feasibility_2026q2_v4.yaml"
EVALUATION_CONFIG="/home/wenjie/hdd-store/sirui-quant-research/因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml"
REGISTRY="/home/wenjie/hdd-store/sirui-quant-research/PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml"

for required in "$RUN_CONFIG" "$INTERVAL_CONTRACT" "$INTERDAY_LABELS"; do
  [[ -s "$required" ]]
done
for required in "$SOURCE_2026" "$SOURCE_FULL" "$FROZEN_PARAMETERS"; do
  [[ -d "$required" ]]
done
[[ ! -e "$RUN_OUTPUT/COMPLETE" ]]
mkdir -p "$FORMAL_OUTPUT" "$RESULT_OUTPUT" "$LOCAL_ROOT" "$LOG_ROOT" "$GUARD_ROOT"

export SIRUI_REPO_ROOT="$REPO_ROOT"
export SIRUI_OUTPUT_ROOT="$RUN_OUTPUT"
export SIRUI_SCRATCH_ROOT="$LOCAL_ROOT"
export SIRUI_DERIVED_SCRATCH_ROOT="$LOCAL_ROOT/derived"
export SIRUI_REFERENCE_OUTPUT_ROOT="$FORMAL_OUTPUT"

guarded() {
  local stage="$1"
  local watchdog="$2"
  shift 2
  local guard_manifest="$GUARD_ROOT/$stage.manifest.json"
  local stage_log="$LOG_ROOT/$stage.log"
  if [[ -e "$guard_manifest" ]]; then
    mv "$guard_manifest" "$guard_manifest.previous.$(date -u +%Y%m%dT%H%M%SZ)"
  fi
  if [[ -e "$stage_log" ]]; then
    mv "$stage_log" "$stage_log.previous.$(date -u +%Y%m%dT%H%M%SZ)"
  fi
  python -u scripts/run_guarded.py \
    --name "directional_${stage}_${RUN_ID: -8}" \
    --memory-max 100G \
    --lock-name heavy_task \
    --manifest-pointer --manifest-out "$guard_manifest" \
    --log "$stage_log" \
    --poll-interval 1 \
    --watchdog-timeout 7200 \
    --watchdog-check-interval 30 \
    --watchdog-path "$watchdog" \
    --watchdog-cpu-progress \
    --watchdog-cpu-min-delta-seconds 60 \
    -- "$@"
}

PILOT_CODES="$({ python - "$SOURCE_2026/panel_win0930_0933/shards/date=2026-04-01.parquet" <<'PY'
import pandas as pd
import sys
frame = pd.read_parquet(sys.argv[1], columns=["code"])
print(",".join(frame["code"].astype(str).str.zfill(6).head(3)))
PY
} | tail -1)"
[[ "$PILOT_CODES" == *,* ]]
PILOT_OUTPUT="$LOCAL_ROOT/pilot-v2/algobench"
mkdir -p "$PILOT_OUTPUT"

guarded pilot "$PILOT_OUTPUT" \
  env SIRUI_OUTPUT_ROOT="$(dirname "$SOURCE_2026")" \
    SIRUI_REFERENCE_OUTPUT_ROOT="$SOURCE_2026" \
  python -u scripts/run_formal_panel.py \
    --start 2026-04-01 \
    --end 2026-04-01 \
    --phase evaluation \
    --workers 2 \
    --compute-workers 16 \
    --compute-queue-depth 32 \
    --parser-threads 4 \
    --materialized-day-limit 2 \
    --worker-internal-threads 1 \
    --train-artifact-mode sufficient \
    --pair-scoring-mode stream \
    --event-replay-mode fused \
    --response-execution-mode optimized \
    --study-date-subset \
    --codes "$PILOT_CODES" \
    --config "$RUN_CONFIG" \
    --study-config "$STUDY_CONFIG" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --evaluation-id intraday_open3m_vwap0944_0945_v1 \
    --registry "$REGISTRY" \
    --frozen-parameters-root "$FROZEN_PARAMETERS" \
    --no-build-labels \
    --output-root "$PILOT_OUTPUT" \
    --derived-scratch-root "$LOCAL_ROOT/pilot-v2-derived" \
    --stock-day-progress \
    --resume

PYTHONPATH="因子/algobench/src" python - \
  "$PILOT_OUTPUT/panel_win0930_0933/shards/date=2026-04-01.parquet" \
  "$SOURCE_2026/panel_win0930_0933/shards/date=2026-04-01.parquet" \
  "$REGISTRY" "$RUN_OUTPUT/PILOT_VALIDATION.json" <<'PY'
import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd
from algobench.directional_count_comparison import derive_directional_count_panel
from algobench.interday_count_comparison import load_count_factor_metadata

new_path, old_path, registry, output = map(Path, sys.argv[1:])
meta = load_count_factor_metadata(registry)
new = pd.read_parquet(new_path)
derived, audit = derive_directional_count_panel(new, meta)
old = pd.read_parquet(old_path, columns=["code", "date", *meta["formal_column"]])
old["code"] = old["code"].astype(str).str.zfill(6)
new["code"] = new["code"].astype(str).str.zfill(6)
joined = new[["code", "date", *meta["formal_column"]]].merge(
    old, on=["code", "date"], suffixes=("_new", "_old"), validate="one_to_one"
)
errors = []
for column in meta["formal_column"]:
    left = pd.to_numeric(joined[f"{column}_new"], errors="coerce")
    right = pd.to_numeric(joined[f"{column}_old"], errors="coerce")
    valid = left.notna() & right.notna()
    if valid.any():
        errors.append(float(np.max(np.abs(left[valid] - right[valid]))))
payload = {
    "status": "pass",
    "stock_rows": len(new),
    "directional_columns": audit["directional_factor_columns"],
    "max_abs_existing_factor_error": max(errors, default=0.0),
    "identity_audit": audit,
}
if len(new) < 1 or payload["directional_columns"] != 275:
    raise ValueError(payload)
if payload["max_abs_existing_factor_error"] > 1e-12:
    raise ValueError(payload)
output.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(json.dumps(payload, sort_keys=True))
PY

guarded formal_panel "$FORMAL_OUTPUT/panel_win0930_0933/shards" \
  env SIRUI_OUTPUT_ROOT="$(dirname "$SOURCE_2026")" \
    SIRUI_REFERENCE_OUTPUT_ROOT="$SOURCE_2026" \
  python -u scripts/run_formal_panel.py \
    --start 2026-01-05 \
    --end 2026-07-31 \
    --phase evaluation \
    --workers 2 \
    --compute-workers 16 \
    --compute-queue-depth 32 \
    --parser-threads 4 \
    --materialized-day-limit 2 \
    --worker-internal-threads 1 \
    --train-artifact-mode sufficient \
    --pair-scoring-mode stream \
    --event-replay-mode fused \
    --response-execution-mode optimized \
    --config "$RUN_CONFIG" \
    --study-config "$STUDY_CONFIG" \
    --interval-contract "$INTERVAL_CONTRACT" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --evaluation-id intraday_open3m_vwap0944_0945_v1 \
    --registry "$REGISTRY" \
    --frozen-parameters-root "$FROZEN_PARAMETERS" \
    --no-build-labels \
    --output-root "$FORMAL_OUTPUT" \
    --derived-scratch-root "$LOCAL_ROOT/formal-derived" \
    --stock-day-progress \
    --resume

[[ "$(find "$FORMAL_OUTPUT/panel_win0930_0933/shards" -maxdepth 1 -name 'date=*.parquet' | wc -l)" -eq 131 ]]

guarded comparison "$RESULT_OUTPUT" \
  python -u scripts/compare_open3m_directional_count_factors.py \
    --source-root "$FORMAL_OUTPUT" \
    --interday-labels "$INTERDAY_LABELS" \
    --intraday-labels-root "$SOURCE_FULL" \
    --output-root "$RESULT_OUTPUT" \
    --registry "$REGISTRY" \
    --scratch-root "$LOCAL_ROOT/comparison" \
    --compute-workers 16 \
    --persist-workers 4

[[ -s "$RESULT_OUTPUT/COMPLETE" ]]
date -u +'%Y-%m-%dT%H:%M:%SZ' > "$RUN_OUTPUT/COMPLETE"
