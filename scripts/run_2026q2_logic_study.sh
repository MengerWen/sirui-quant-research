#!/usr/bin/env bash
set -Eeuo pipefail
trap 'echo "FORMAL_STUDY_ERROR line=$LINENO cmd=$BASH_COMMAND" >&2' ERR

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd -P)"
cd "$REPO_ROOT"
source scripts/server-env.sh

STUDY_BASE="${SIRUI_STUDY_OUTPUT_ROOT:-$SIRUI_OUTPUT_ROOT/studies/formal_logic_eval_2026q2_v1}"
ROOT="$STUDY_BASE/algobench"
REFERENCE_ROOT="${SIRUI_REFERENCE_OUTPUT_ROOT:-$SIRUI_OUTPUT_ROOT/algobench}"
SCRATCH_ROOT="${SIRUI_DERIVED_SCRATCH_ROOT}/formal_logic_eval_2026q2_v1"
STUDY_CONFIG="因子/algobench/configs/formal_logic_eval_2026q2.yaml"
EVALUATION_CONFIG="因子/algobench/configs/formal_evaluation_windows_v1.yaml"
LABEL_CONFIG="因子/algobench/configs/labels_d1_1030_2026q2.yaml"
REGISTRY="PLAN/factor_preregister_2026q2_logic.yaml"
REVISION="$(git rev-parse HEAD)"
SHORT_REVISION="$(git rev-parse --short HEAD)"
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)-$SHORT_REVISION"
RUN_DIR="$ROOT/reports/study_runs/$RUN_ID"

test "$SIRUI_DB_NAME" = l2
test "$SIRUI_L1_DB_NAME" = l1
test -z "$(git status --porcelain)"
test -f lv2_snapshot_workspace/src/snapshot/io.py
case "$STUDY_BASE" in /*) ;; *) echo "study root must be absolute" >&2; exit 2 ;; esac
case "$REFERENCE_ROOT" in /*) ;; *) echo "reference root must be absolute" >&2; exit 2 ;; esac
test "$ROOT" != "$REFERENCE_ROOT"

mkdir -p "$RUN_DIR/guards" "$RUN_DIR/logs" "$RUN_DIR/evidence" "$SCRATCH_ROOT"
printf '%s\n' "$REVISION" > "$RUN_DIR/revision.txt"
sha256sum \
  "$STUDY_CONFIG" \
  "$EVALUATION_CONFIG" \
  "$LABEL_CONFIG" \
  "$REGISTRY" \
  scripts/run_2026q2_logic_study.sh \
  scripts/run_formal_panel.py \
  scripts/calibrate_kernel_scales.py \
  scripts/build_liquidity_groups.py \
  scripts/build_hist_observations.py \
  scripts/build_hist_baselines.py \
  scripts/build_nonrandom_placebo.py \
  scripts/build_idio_decomposition.py \
  scripts/evaluate_formal_factors.py \
  > "$RUN_DIR/evidence/input_files.sha256"

python scripts/formal_study_control.py preflight \
  --study-config "$STUDY_CONFIG" \
  --output-root "$ROOT" \
  --json-output "$RUN_DIR/evidence/study_preflight.json"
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
    --manifest-out "$RUN_DIR/guards/$task_name.manifest_path" \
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
guarded "q2_liquidity_groups_$SHORT_REVISION" "$LIQUIDITY_ROOT" \
  python -u scripts/build_liquidity_groups.py \
    --reference-output-root "$REFERENCE_ROOT" \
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
    --stock-day-progress --resume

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
      --liquidity-membership "$LIQUIDITY_MEMBERSHIP" \
      --source-revision "$REVISION"
  guarded "q2_theta_${WINDOW_ID}_$SHORT_REVISION" "$WINDOW_CALIBRATION_ROOT/parameters" \
    python -u scripts/calibrate_kernel_scales.py \
      --output-root "$ROOT" \
      --evaluation-config "$EVALUATION_CONFIG" \
      --window-id "$WINDOW_ID" \
      --registry "$REGISTRY" \
      --revision "$REVISION"
  guarded "q2_baseline_${WINDOW_ID}_$SHORT_REVISION" "$ROOT/hist_baselines/$WINDOW_TOKEN" \
    python -u scripts/build_hist_baselines.py \
      --output-root "$ROOT" \
      --study-config "$STUDY_CONFIG" \
      --evaluation-config "$EVALUATION_CONFIG" \
      --window-id "$WINDOW_ID"
  chmod -R a-w "$WINDOW_CALIBRATION_ROOT/historical"
  chmod -R a-w "$ROOT/hist_baselines/hist_baseline_v1/$WINDOW_TOKEN"
  chmod -R a-w "$ROOT/derived_day_buckets/formal_derived_day_buckets_v1/$WINDOW_TOKEN"
done

guarded "q2_evaluation_panel_$SHORT_REVISION" "$ROOT/performance/query_telemetry.jsonl" \
  python -u scripts/run_formal_panel.py \
    --start 2026-04-01 --end 2026-06-30 \
    --phase evaluation \
    "${PANEL_RESOURCES[@]}" \
    --train-artifact-mode full \
    --pair-scoring-mode store \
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
    --stock-day-progress --resume

DATES_FILE="$RUN_DIR/evidence/evaluation_dates.txt"
python scripts/formal_study_control.py dates \
  --study-config "$STUDY_CONFIG" \
  --output-root "$ROOT" > "$DATES_FILE"

for DAY in $(<"$DATES_FILE"); do
  DAY_TOKEN="${DAY//-/}"
  for WINDOW_ID in open1h_v1 open3m_v1; do
    guarded "q2_nonrandom_${WINDOW_ID}_${DAY_TOKEN}" "$ROOT/panel_stage2_nonrandom" \
      python -u scripts/build_nonrandom_placebo.py \
        --date "$DAY" \
        --output-root "$ROOT" \
        --registry "$REGISTRY" \
        --evaluation-config "$EVALUATION_CONFIG" \
        --window-id "$WINDOW_ID" \
        --resume
    guarded "q2_idio_${WINDOW_ID}_${DAY_TOKEN}" "$ROOT/panel_stage2_idio" \
      python -u scripts/build_idio_decomposition.py \
        --date "$DAY" \
        --liquidity-groups "$LIQUIDITY_MAPPING" \
        --output-root "$ROOT" \
        --registry "$REGISTRY" \
        --evaluation-config "$EVALUATION_CONFIG" \
        --window-id "$WINDOW_ID" \
        --resume
  done
done

guarded "q2_factor_evaluation_$SHORT_REVISION" "$ROOT/evaluations" \
  python -u scripts/evaluate_formal_factors.py \
    --start 2026-04-01 --end 2026-06-30 \
    --output-root "$ROOT" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --registry "$REGISTRY" \
    --plots

python scripts/formal_study_control.py complete \
  --study-config "$STUDY_CONFIG" \
  --output-root "$ROOT" \
  --revision "$REVISION" \
  --json-output "$ROOT/STUDY_COMPLETE.json"
