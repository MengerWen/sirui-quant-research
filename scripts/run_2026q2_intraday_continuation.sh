#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd -P)"
cd "$REPO_ROOT"
source scripts/server-env.sh

: "${SIRUI_STUDY_OUTPUT_ROOT:?SIRUI_STUDY_OUTPUT_ROOT is required}"
: "${SIRUI_STUDY_SCRATCH_ROOT:?SIRUI_STUDY_SCRATCH_ROOT is required}"
: "${SIRUI_EXPECTED_REVISION:?SIRUI_EXPECTED_REVISION is required}"
: "${SIRUI_SOURCE_CALIBRATION_OUTPUT_ROOT:?SIRUI_SOURCE_CALIBRATION_OUTPUT_ROOT is required}"
: "${SIRUI_SOURCE_CALIBRATION_RUN_ID:?SIRUI_SOURCE_CALIBRATION_RUN_ID is required}"
: "${SIRUI_SOURCE_CALIBRATION_REVISION:?SIRUI_SOURCE_CALIBRATION_REVISION is required}"

STUDY_BASE="$SIRUI_STUDY_OUTPUT_ROOT"
ROOT="$STUDY_BASE/algobench"
REFERENCE_ROOT="${SIRUI_REFERENCE_OUTPUT_ROOT:-$SIRUI_OUTPUT_ROOT/algobench}"
SCRATCH_ROOT="$SIRUI_STUDY_SCRATCH_ROOT"
NOTEBOOK_TARGET_ROOT="$STUDY_BASE/notebooks"
NOTEBOOK_STAGING_ROOT="$SCRATCH_ROOT/notebooks-staging"
SOURCE_ROOT="$SIRUI_SOURCE_CALIBRATION_OUTPUT_ROOT"
SOURCE_RUN_ID="$SIRUI_SOURCE_CALIBRATION_RUN_ID"
SOURCE_REVISION="$SIRUI_SOURCE_CALIBRATION_REVISION"
STUDY_CONFIG="因子/algobench/configs/formal_logic_intraday_2026q2.yaml"
EVALUATION_CONFIG="因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml"
REGISTRY="PLAN/factor_preregister_2026q2_intraday.yaml"
REVISION="$(git rev-parse HEAD)"
SHORT_REVISION="$(git rev-parse --short=8 HEAD)"
RUN_ID="$(basename "$STUDY_BASE")"
RUN_DIR="$ROOT/reports/study_runs/$RUN_ID"
START_EPOCH="$(date +%s)"
RUN_ROOT_CREATED=0

on_error() {
  local exit_code=$?
  local failed_line="$1"
  local failed_command="$2"
  trap - ERR
  if [[ "$RUN_ROOT_CREATED" = 1 && -d "$ROOT" ]]; then
    python scripts/formal_study_control.py fail \
      --study-config "$STUDY_CONFIG" \
      --output-root "$ROOT" \
      --revision "$REVISION" \
      --run-dir "$RUN_DIR" \
      --start-epoch "$START_EPOCH" \
      --error "line=$failed_line command=$failed_command exit=$exit_code" \
      --json-output "$ROOT/FORMAL_STUDY_RESULT.json" || true
  fi
  echo "FORMAL_INTRADAY_STUDY_ERROR line=$failed_line cmd=$failed_command" >&2
  exit "$exit_code"
}
trap 'on_error "$LINENO" "$BASH_COMMAND"' ERR

test "$SIRUI_DB_NAME" = l2
test "$SIRUI_L1_DB_NAME" = l1
test "$REVISION" = "$SIRUI_EXPECTED_REVISION"
test "$SOURCE_REVISION" != "$REVISION"
test -z "$(git status --porcelain)"
test -f lv2_snapshot_workspace/src/snapshot/io.py
case "$STUDY_BASE" in /*) ;; *) echo "study root must be absolute" >&2; exit 2 ;; esac
case "$SCRATCH_ROOT" in /*) ;; *) echo "scratch root must be absolute" >&2; exit 2 ;; esac
case "$REFERENCE_ROOT" in /*) ;; *) echo "reference root must be absolute" >&2; exit 2 ;; esac
case "$SOURCE_ROOT" in /*) ;; *) echo "source root must be absolute" >&2; exit 2 ;; esac
test "$ROOT" != "$REFERENCE_ROOT"
test "$ROOT" != "$SOURCE_ROOT"
[[ "$RUN_ID" =~ ^formal_2026q2_intraday_[0-9]{8}T[0-9]{6}Z_${SHORT_REVISION}$ ]]
test -d "$SOURCE_ROOT"
test -f "$SOURCE_ROOT/RUN_IDENTITY.json"
test ! -e "$STUDY_BASE"
test ! -e "$SCRATCH_ROOT"

mkdir -p "$RUN_DIR/guards" "$RUN_DIR/logs" "$RUN_DIR/evidence" "$SCRATCH_ROOT"
RUN_ROOT_CREATED=1
export SIRUI_OUTPUT_ROOT="$STUDY_BASE"
export SIRUI_SCRATCH_ROOT="$SCRATCH_ROOT"
export SIRUI_NOTEBOOK_TARGET_ROOT="$NOTEBOOK_TARGET_ROOT"
export SIRUI_NOTEBOOK_STAGING_ROOT="$NOTEBOOK_STAGING_ROOT"
printf '%s\n' "$REVISION" > "$RUN_DIR/revision.txt"
printf '%s\n' "$SOURCE_REVISION" > "$RUN_DIR/source_calibration_revision.txt"
sha256sum \
  "$STUDY_CONFIG" \
  "$EVALUATION_CONFIG" \
  "$REGISTRY" \
  scripts/run_2026q2_intraday_continuation.sh \
  scripts/run_formal_response_canary.sh \
  scripts/record_q2_intraday_scope_boundary.py \
  scripts/import_intraday_calibration_handoff.py \
  scripts/run_formal_panel.py \
  scripts/calibrate_kernel_scales.py \
  scripts/build_hist_observations.py \
  scripts/build_hist_baselines.py \
  scripts/evaluate_formal_factors.py \
  scripts/validate_intraday_study_outputs.py \
  scripts/build_formal_notebooks.py \
  scripts/formal_study_control.py \
  因子/algobench/src/algobench/formal_engine.py \
  lv2_snapshot_workspace/src/snapshot/io.py \
  lv2_snapshot_workspace/src/snapshot/query_plan.py \
  lv2_snapshot_workspace/src/snapshot/scheduler.py \
  因子/algobench/src/algobench/formal_preregister_loader.py \
  因子/algobench/src/algobench/formal/*.py \
  因子/algobench/src/algobench/prescreen_runtime.py \
  因子/algobench/src/algobench/artifact_io.py \
  因子/algobench/src/algobench/formal_scorers.py \
  因子/algobench/src/algobench/historical_baselines.py \
  > "$RUN_DIR/evidence/input_files.sha256"

python scripts/formal_study_control.py preflight \
  --study-config "$STUDY_CONFIG" \
  --output-root "$ROOT" \
  --json-output "$ROOT/RUN_IDENTITY.json"
cp "$ROOT/RUN_IDENTITY.json" "$RUN_DIR/evidence/study_preflight.json"
python scripts/validate_reference_cache.py \
  --output-root "$REFERENCE_ROOT" --json \
  > "$RUN_DIR/evidence/l1_reference_validation.json"

link_cache() {
  local relative_path="$1"
  local source_path="$REFERENCE_ROOT/$relative_path"
  local target_path="$ROOT/$relative_path"
  test -d "$source_path"
  mkdir -p "$(dirname "$target_path")"
  test ! -e "$target_path"
  ln -s "$source_path" "$target_path"
}

link_cache anchors/raw/reference

guarded() {
  local task_name="$1"
  local watchdog_path="$2"
  shift 2
  python scripts/run_guarded.py \
    --name "$task_name" \
    --memory-max 100G \
    --lock-name heavy_task \
    --manifest-pointer --manifest-out "$RUN_DIR/guards/$task_name.manifest_path" \
    --log "$RUN_DIR/logs/$task_name.log" \
    --watchdog-timeout 7200 \
    --watchdog-cpu-progress \
    --watchdog-cpu-min-delta-seconds 1 \
    --watchdog-path "$watchdog_path" -- "$@"
}

PANEL_RESOURCES=(
  --workers 2
  --compute-workers 16
  --compute-queue-depth 32
  --parser-threads 4
  --materialized-day-limit 2
  --worker-internal-threads 1
)
EVALUATION_BINDING=(
  --evaluation-id intraday_open3m_vwap0944_0945_v1
)

HANDOFF_MANIFEST="$ROOT/CALIBRATION_HANDOFF.json"
guarded "q2_intraday_handoff_$SHORT_REVISION" "$ROOT" \
  python -u scripts/import_intraday_calibration_handoff.py \
    --source-output-root "$SOURCE_ROOT" \
    --source-run-id "$SOURCE_RUN_ID" \
    --source-revision "$SOURCE_REVISION" \
    --target-output-root "$ROOT" \
    --target-study-config "$STUDY_CONFIG" \
    --target-revision "$REVISION" \
    --manifest-out "$HANDOFF_MANIFEST"
test -s "$HANDOFF_MANIFEST"
cp "$HANDOFF_MANIFEST" "$RUN_DIR/evidence/calibration_handoff.json"
test -L "$ROOT/calibration/liquidity"
test -d "$ROOT/derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0933"
test ! -L "$ROOT/derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0933"
for CALIBRATION_DAY in 2026-03-23 2026-03-24 2026-03-25 2026-03-26 2026-03-27; do
  test -d "$ROOT/derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0933/date=$CALIBRATION_DAY"
  test ! -L "$ROOT/derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0933/date=$CALIBRATION_DAY"
done
test ! -e "$ROOT/derived_day_buckets/formal_derived_day_buckets_v1/win_0930_1030"

LIQUIDITY_ROOT="$ROOT/calibration/liquidity"
LIQUIDITY_MEMBERSHIP="$LIQUIDITY_ROOT/liquidity_group_2026q2_calibweek_v1.parquet"
LIQUIDITY_MAPPING="$LIQUIDITY_ROOT/liquidity_group_2026q2_dates_v1.parquet"
LIQUIDITY_MANIFEST="$LIQUIDITY_ROOT/MANIFEST.json"
test -s "$LIQUIDITY_MEMBERSHIP"
test -s "$LIQUIDITY_MAPPING"
test -s "$LIQUIDITY_MANIFEST"
SIRUI_LIQUIDITY_MEMBERSHIP_HASH="$(python -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["membership_hash"])' "$LIQUIDITY_MANIFEST")"
test "${#SIRUI_LIQUIDITY_MEMBERSHIP_HASH}" -eq 64
export SIRUI_LIQUIDITY_MEMBERSHIP_HASH

WINDOW_ID=open3m_v1
WINDOW_TOKEN=win_0930_0933
WINDOW_CALIBRATION_ROOT="$ROOT/calibration/$WINDOW_ID"
guarded "q2_observations_${WINDOW_ID}_$SHORT_REVISION" "$WINDOW_CALIBRATION_ROOT/historical/observations" \
  python -u scripts/build_hist_observations.py \
    --output-root "$ROOT" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --window-id "$WINDOW_ID" \
    --registry "$REGISTRY" \
    --liquidity-membership "$LIQUIDITY_MEMBERSHIP" \
    --source-revision "$SOURCE_REVISION"
for OMITTED_KIND in cancel_intensity lifetime response_latency; do
  test ! -e "$WINDOW_CALIBRATION_ROOT/historical/observations/${OMITTED_KIND}.parquet"
done

guarded "q2_theta_${WINDOW_ID}_$SHORT_REVISION" "$WINDOW_CALIBRATION_ROOT/parameters" \
  python -u scripts/calibrate_kernel_scales.py \
    --output-root "$ROOT" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --window-id "$WINDOW_ID" \
    --registry "$REGISTRY" \
    --revision "$REVISION"

guarded "q2_baseline_${WINDOW_ID}_$SHORT_REVISION" "$ROOT/hist_baselines/hist_baseline_v1/$WINDOW_TOKEN/frozen" \
  python -u scripts/build_hist_baselines.py \
    --output-root "$ROOT" \
    --study-config "$STUDY_CONFIG" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --window-id "$WINDOW_ID"
for OMITTED_KIND in cancel_intensity lifetime response_latency; do
  test ! -e "$ROOT/hist_baselines/hist_baseline_v1/$WINDOW_TOKEN/frozen/${OMITTED_KIND}.parquet"
  test ! -e "$ROOT/hist_baselines/hist_baseline_v1/$WINDOW_TOKEN/frozen/${OMITTED_KIND}_size_references.parquet"
done
chmod -R a-w "$WINDOW_CALIBRATION_ROOT/historical"
chmod -R a-w "$ROOT/hist_baselines/hist_baseline_v1/$WINDOW_TOKEN"

guarded "q2_intraday_evaluation_panel_$SHORT_REVISION" "$ROOT/performance/query_telemetry.jsonl" \
  python -u scripts/run_formal_panel.py \
    --start 2026-04-01 --end 2026-06-30 \
    --phase evaluation \
    "${PANEL_RESOURCES[@]}" \
    --train-artifact-mode sufficient \
    --pair-scoring-mode stream \
    --event-replay-mode fused \
    --study-config "$STUDY_CONFIG" \
    --evaluation-config "$EVALUATION_CONFIG" \
    "${EVALUATION_BINDING[@]}" \
    --registry "$REGISTRY" \
    --frozen-parameters-root "$ROOT" \
    --build-labels \
    --output-root "$ROOT" \
    --derived-scratch-root "$SCRATCH_ROOT/evaluation" \
    --stock-day-progress

test ! -e "$ROOT/panel_win09301030"
test ! -e "$ROOT/labels_d1_1030"
guarded "q2_intraday_factor_evaluation_$SHORT_REVISION" "$ROOT/evaluations" \
  python -u scripts/evaluate_formal_factors.py \
    --start 2026-04-01 --end 2026-06-30 \
    --output-root "$ROOT" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --registry "$REGISTRY" \
    --revision "$REVISION"

VALIDATION_RESULT="$ROOT/INTRADAY_VALIDATION.json"
guarded "q2_intraday_validation_$SHORT_REVISION" "$ROOT" \
  python -u scripts/validate_intraday_study_outputs.py \
    --output-root "$ROOT" \
    --study-config "$STUDY_CONFIG" \
    --revision "$REVISION" \
    --json-output "$VALIDATION_RESULT"
test -s "$VALIDATION_RESULT"
cp "$VALIDATION_RESULT" "$RUN_DIR/evidence/intraday_validation.json"

EVALUATION_MANIFEST_HASHES="$(python - "$ROOT" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
evaluation_id = "intraday_open3m_vwap0944_0945_v1"
path = root / "evaluations" / f"evaluation={evaluation_id}" / "manifest.json"
print(json.dumps({evaluation_id: hashlib.sha256(path.read_bytes()).hexdigest()}))
PY
)"
export SIRUI_FORMAL_OUTPUT_ROOT="$ROOT"
export SIRUI_EXPECTED_REVISION="$REVISION"
export SIRUI_EVALUATION_MANIFEST_HASHES="$EVALUATION_MANIFEST_HASHES"

PRE_NOTEBOOK_RESULT="$ROOT/FORMAL_STUDY_RESULT_PRE_NOTEBOOK.json"
python scripts/formal_study_control.py prepare \
  --study-config "$STUDY_CONFIG" \
  --output-root "$ROOT" \
  --revision "$REVISION" \
  --run-dir "$RUN_DIR" \
  --start-epoch "$START_EPOCH" \
  --json-output "$PRE_NOTEBOOK_RESULT"
export SIRUI_FORMAL_STUDY_RESULT_PATH="$PRE_NOTEBOOK_RESULT"

guarded "q2_intraday_notebooks_$SHORT_REVISION" "$NOTEBOOK_STAGING_ROOT" \
  python -u scripts/build_formal_notebooks.py \
    --registry "$REGISTRY" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --execute \
    --output-root "$NOTEBOOK_TARGET_ROOT" \
    --staging-root "$NOTEBOOK_STAGING_ROOT"

NOTEBOOK_MANIFEST="$NOTEBOOK_TARGET_ROOT/NOTEBOOK_EXECUTION_MANIFEST.json"
test -s "$NOTEBOOK_MANIFEST"
test "$(find "$NOTEBOOK_TARGET_ROOT" -name '*.ipynb' -type f | wc -l)" -eq 165
python scripts/formal_study_control.py complete \
  --study-config "$STUDY_CONFIG" \
  --output-root "$ROOT" \
  --revision "$REVISION" \
  --run-dir "$RUN_DIR" \
  --start-epoch "$START_EPOCH" \
  --pre-notebook-result "$PRE_NOTEBOOK_RESULT" \
  --notebook-manifest "$NOTEBOOK_MANIFEST" \
  --json-output "$ROOT/FORMAL_STUDY_RESULT.json"
test -s "$ROOT/FORMAL_STUDY_RESULT.json"
test ! -e "$ROOT/panel_win09301030"
test ! -e "$ROOT/labels_d1_1030"
test ! -e "$ROOT/evaluations/evaluation=interday_open1h_formal9_v1"

python - "$ROOT/FORMAL_STUDY_RESULT.json" <<'PY'
import json
from pathlib import Path
import sys

payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
scope = payload["validations"]["study_scope_inventory"]
assert payload["status"] == "complete"
assert payload["validations"]["evaluation_bindings"] == [
    "intraday_open3m_vwap0944_0945_v1"
]
assert scope == {
    "base_active_records": 177,
    "factor_exclusion_records": 12,
    "interday_scope_filtered_records": 0,
    "interday_scope_filtered_evaluation_bundles": 165,
    "final_intraday_study_active_records": 165,
    "final_evaluation_bundle_count": 165,
    "final_notebook_count": 165,
}
assert payload["validations"]["notebooks"]["executed"] == 165
assert payload["validations"]["calibration_handoff"]["status"] == "complete"
PY

echo "FORMAL_INTRADAY_STUDY_COMPLETE root=$ROOT"
