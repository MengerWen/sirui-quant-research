#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd -P)"
cd "$REPO_ROOT"
source scripts/server-env.sh

: "${SIRUI_STUDY_OUTPUT_ROOT:?SIRUI_STUDY_OUTPUT_ROOT is required}"
: "${SIRUI_STUDY_SCRATCH_ROOT:?SIRUI_STUDY_SCRATCH_ROOT is required}"
: "${SIRUI_EXPECTED_REVISION:?SIRUI_EXPECTED_REVISION is required}"
: "${SIRUI_NOTEBOOK_TARGET_ROOT:?SIRUI_NOTEBOOK_TARGET_ROOT is required}"
: "${SIRUI_NOTEBOOK_STAGING_ROOT:?SIRUI_NOTEBOOK_STAGING_ROOT is required}"
STUDY_BASE="$SIRUI_STUDY_OUTPUT_ROOT"
ROOT="$STUDY_BASE/algobench"
REFERENCE_ROOT="${SIRUI_REFERENCE_OUTPUT_ROOT:-$SIRUI_OUTPUT_ROOT/algobench}"
SCRATCH_ROOT="$SIRUI_STUDY_SCRATCH_ROOT"
NOTEBOOK_TARGET_ROOT="$SIRUI_NOTEBOOK_TARGET_ROOT"
NOTEBOOK_STAGING_ROOT="$SIRUI_NOTEBOOK_STAGING_ROOT"
STUDY_CONFIG="因子/algobench/configs/formal_logic_eval_2026q2.yaml"
EVALUATION_CONFIG="因子/algobench/configs/formal_evaluation_windows_v1.yaml"
LABEL_CONFIG="因子/algobench/configs/labels_d1_1030_2026q2.yaml"
REGISTRY="PLAN/factor_preregister_2026q2_logic.yaml"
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
  echo "FORMAL_STUDY_ERROR line=$failed_line cmd=$failed_command" >&2
  exit "$exit_code"
}
trap 'on_error "$LINENO" "$BASH_COMMAND"' ERR

test "$SIRUI_DB_NAME" = l2
test "$SIRUI_L1_DB_NAME" = l1
test "$REVISION" = "$SIRUI_EXPECTED_REVISION"
test -z "$(git status --porcelain)"
test -f lv2_snapshot_workspace/src/snapshot/io.py
case "$STUDY_BASE" in /*) ;; *) echo "study root must be absolute" >&2; exit 2 ;; esac
case "$SCRATCH_ROOT" in /*) ;; *) echo "scratch root must be absolute" >&2; exit 2 ;; esac
case "$REFERENCE_ROOT" in /*) ;; *) echo "reference root must be absolute" >&2; exit 2 ;; esac
case "$NOTEBOOK_TARGET_ROOT" in /*) ;; *) echo "Notebook target root must be absolute" >&2; exit 2 ;; esac
case "$NOTEBOOK_STAGING_ROOT" in /*) ;; *) echo "Notebook staging root must be absolute" >&2; exit 2 ;; esac
test "$ROOT" != "$REFERENCE_ROOT"
[[ "$RUN_ID" =~ ^formal_2026q2_dual_[0-9]{8}T[0-9]{6}Z_${SHORT_REVISION}$ ]]
test "$NOTEBOOK_TARGET_ROOT" = "$REPO_ROOT/因子/algobench/research/新factors"
[[ "$NOTEBOOK_STAGING_ROOT" = "$SCRATCH_ROOT"/* ]]
test -d "$NOTEBOOK_TARGET_ROOT"
test ! -e "$STUDY_BASE"
test ! -e "$SCRATCH_ROOT"
test ! -e "$NOTEBOOK_STAGING_ROOT"

mkdir -p "$RUN_DIR/guards" "$RUN_DIR/logs" "$RUN_DIR/evidence" "$SCRATCH_ROOT"
RUN_ROOT_CREATED=1
export SIRUI_OUTPUT_ROOT="$STUDY_BASE"
export SIRUI_SCRATCH_ROOT="$SCRATCH_ROOT"
printf '%s\n' "$REVISION" > "$RUN_DIR/revision.txt"
sha256sum \
  "$STUDY_CONFIG" \
  "$EVALUATION_CONFIG" \
  "$LABEL_CONFIG" \
  "$REGISTRY" \
  scripts/run_2026q2_logic_study.sh \
  scripts/run_formal_panel.py \
  scripts/calibrate_kernel_scales.py \
  scripts/fetch_l1_turnover.py \
  scripts/build_liquidity_groups.py \
  scripts/build_hist_observations.py \
  scripts/build_hist_baselines.py \
  scripts/evaluate_formal_factors.py \
  scripts/build_formal_notebooks.py \
  scripts/formal_study_control.py \
  因子/algobench/src/algobench/anchors/l1_io.py \
  因子/algobench/src/algobench/anchors/l1_fetch.py \
  因子/algobench/src/algobench/anchors/l1_turnover.py \
  因子/algobench/src/algobench/formal_engine.py \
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
  if [[ -L "$target_path" ]]; then
    test "$(readlink -f "$target_path")" = "$(readlink -f "$source_path")"
  else
    test ! -e "$target_path"
    ln -s "$source_path" "$target_path"
  fi
}

link_cache anchors/raw/reference
link_cache attention/prices/adjusted_daily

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
EVALUATION_BINDINGS=(
  --evaluation-id interday_open1h_formal9_v1
  --evaluation-id intraday_open3m_vwap0944_0945_v1
)

LIQUIDITY_ROOT="$ROOT/calibration/liquidity"
TURNOVER_INPUT_ROOT="$LIQUIDITY_ROOT/input"
guarded "q2_l1_turnover_$SHORT_REVISION" "$TURNOVER_INPUT_ROOT" \
  python -u scripts/fetch_l1_turnover.py \
    --output-root "$TURNOVER_INPUT_ROOT" \
    --start 2026-03-23 \
    --end 2026-03-27
TURNOVER_PARQUET="$TURNOVER_INPUT_ROOT/l1_turnover_rate_2026q2_calibweek_v1.parquet"
TURNOVER_MANIFEST="$TURNOVER_INPUT_ROOT/MANIFEST.json"
test -s "$TURNOVER_PARQUET"
test -s "$TURNOVER_MANIFEST"
guarded "q2_liquidity_groups_$SHORT_REVISION" "$LIQUIDITY_ROOT" \
  python -u scripts/build_liquidity_groups.py \
    --reference-output-root "$REFERENCE_ROOT" \
    --turnover-manifest "$TURNOVER_MANIFEST" \
    --output-root "$LIQUIDITY_ROOT"
LIQUIDITY_MEMBERSHIP="$LIQUIDITY_ROOT/liquidity_group_2026q2_calibweek_v1.parquet"
LIQUIDITY_MAPPING="$LIQUIDITY_ROOT/liquidity_group_2026q2_dates_v1.parquet"
LIQUIDITY_MANIFEST="$LIQUIDITY_ROOT/MANIFEST.json"
test -s "$LIQUIDITY_MEMBERSHIP"
test -s "$LIQUIDITY_MAPPING"
test -s "$LIQUIDITY_MANIFEST"
LIQUIDITY_MEMBERSHIP_HASH="$(python -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["membership_hash"])' "$LIQUIDITY_MANIFEST")"
test "${#LIQUIDITY_MEMBERSHIP_HASH}" -eq 64
export SIRUI_LIQUIDITY_MEMBERSHIP_HASH

guarded "q2_calibration_panel_$SHORT_REVISION" "$ROOT/performance/query_telemetry.jsonl" \
  python -u scripts/run_formal_panel.py \
    --start 2026-03-23 --end 2026-03-27 \
    --phase calibration \
    "${PANEL_RESOURCES[@]}" \
    --train-artifact-mode sufficient \
    --pair-scoring-mode stream \
    --event-replay-mode fused \
    --study-config "$STUDY_CONFIG" \
    --evaluation-config "$EVALUATION_CONFIG" \
    "${EVALUATION_BINDINGS[@]}" \
    --registry "$REGISTRY" \
    --no-build-labels \
    --output-root "$ROOT" \
    --derived-scratch-root "$SCRATCH_ROOT/calibration" \
    --stock-day-progress

for WINDOW_ID in open1h_v1 open3m_v1; do
  if [[ "$WINDOW_ID" = open1h_v1 ]]; then
    WINDOW_TOKEN=win_0930_1030
  else
    WINDOW_TOKEN=win_0930_0933
  fi
  WINDOW_CALIBRATION_ROOT="$ROOT/calibration/$WINDOW_ID"
  guarded "q2_observations_${WINDOW_ID}_$SHORT_REVISION" "$WINDOW_CALIBRATION_ROOT/historical/observations" \
    python -u scripts/build_hist_observations.py \
      --output-root "$ROOT" \
      --evaluation-config "$EVALUATION_CONFIG" \
      --window-id "$WINDOW_ID" \
      --registry "$REGISTRY" \
      --liquidity-membership "$LIQUIDITY_MEMBERSHIP" \
      --source-revision "$REVISION"
  for OMITTED_KIND in cancel_intensity lifetime response_latency; do
    test ! -e "$WINDOW_CALIBRATION_ROOT/historical/observations/${OMITTED_KIND}.parquet"
  done
  for OMITTED_FRAGMENT in hist_cancel_observations hist_lifetime_observations hist_response_observations; do
    test -z "$(find "$ROOT/derived_day_buckets/formal_derived_day_buckets_v1/$WINDOW_TOKEN" -type d -name "$OMITTED_FRAGMENT" -print -quit)"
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
  chmod -R a-w "$ROOT/derived_day_buckets/formal_derived_day_buckets_v1/$WINDOW_TOKEN"
done

guarded "q2_evaluation_panel_$SHORT_REVISION" "$ROOT/performance/query_telemetry.jsonl" \
  python -u scripts/run_formal_panel.py \
    --start 2026-04-01 --end 2026-06-30 \
    --phase evaluation \
    "${PANEL_RESOURCES[@]}" \
    --train-artifact-mode sufficient \
    --pair-scoring-mode stream \
    --event-replay-mode fused \
    --study-config "$STUDY_CONFIG" \
    --evaluation-config "$EVALUATION_CONFIG" \
    "${EVALUATION_BINDINGS[@]}" \
    --registry "$REGISTRY" \
    --frozen-parameters-root "$ROOT" \
    --formal-label-config "$LABEL_CONFIG" \
    --build-labels \
    --output-root "$ROOT" \
    --derived-scratch-root "$SCRATCH_ROOT/evaluation" \
    --stock-day-progress

guarded "q2_factor_evaluation_$SHORT_REVISION" "$ROOT/evaluations" \
  python -u scripts/evaluate_formal_factors.py \
    --start 2026-04-01 --end 2026-06-30 \
    --output-root "$ROOT" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --registry "$REGISTRY" \
    --revision "$REVISION"

EVALUATION_MANIFEST_HASHES="$(python - "$ROOT" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
ids = (
    "interday_open1h_formal9_v1",
    "intraday_open3m_vwap0944_0945_v1",
)
print(json.dumps({
    value: hashlib.sha256(
        (root / "evaluations" / f"evaluation={value}" / "manifest.json").read_bytes()
    ).hexdigest()
    for value in ids
}, sort_keys=True))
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

guarded "q2_notebooks_$SHORT_REVISION" "$NOTEBOOK_STAGING_ROOT" \
  python -u scripts/build_formal_notebooks.py \
    --registry "$REGISTRY" \
    --execute \
    --output-root "$NOTEBOOK_TARGET_ROOT" \
    --staging-root "$NOTEBOOK_STAGING_ROOT"

NOTEBOOK_MANIFEST="$NOTEBOOK_TARGET_ROOT/NOTEBOOK_EXECUTION_MANIFEST.json"
test -s "$NOTEBOOK_MANIFEST"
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

python - <<'PY'
from pathlib import Path
import subprocess

allowed_root = Path("因子/algobench/research/新factors")
status = subprocess.run(
    ["git", "-c", "core.quotepath=false", "status", "--porcelain"],
    check=True,
    capture_output=True,
    text=True,
).stdout.splitlines()
unexpected = []
for line in status:
    path = Path(line[3:])
    if path == allowed_root / "NOTEBOOK_EXECUTION_MANIFEST.json":
        continue
    if allowed_root in path.parents and path.suffix == ".ipynb":
        continue
    unexpected.append(str(path))
if unexpected:
    raise SystemExit(f"unexpected dirty paths after formal study: {unexpected}")
PY
