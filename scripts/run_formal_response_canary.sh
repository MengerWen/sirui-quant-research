#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd -P)"
cd "$REPO_ROOT"
source scripts/server-env.sh

: "${SIRUI_CANARY_STUDY_ROOT:?fresh absolute canary study root is required}"
: "${SIRUI_CANARY_SCRATCH_ROOT:?fresh absolute canary scratch root is required}"
: "${SIRUI_CANARY_DATE:?one explicit YYYY-MM-DD canary date is required}"
: "${SIRUI_CANARY_CODES:?one or more comma-separated SZSE codes are required}"
: "${SIRUI_RESPONSE_EXECUTION_MODE:?legacy or optimized is required}"
: "${SIRUI_EXPECTED_REVISION:?expected git revision is required}"
: "${SIRUI_RUNTIME_BUNDLE_ROOT:?prepared response runtime bundle is required}"

STUDY_ROOT="$SIRUI_CANARY_STUDY_ROOT"
ROOT="$STUDY_ROOT/algobench"
SCRATCH_ROOT="$SIRUI_CANARY_SCRATCH_ROOT"
RUNTIME_ROOT="$SIRUI_RUNTIME_BUNDLE_ROOT"
REVISION="$(git rev-parse HEAD)"
SHORT_REVISION="$(git rev-parse --short=8 HEAD)"
STUDY_CONFIG="因子/algobench/configs/formal_logic_intraday_2026q2.yaml"
EVALUATION_CONFIG="因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml"
REGISTRY="PLAN/factor_preregister_2026q2_intraday.yaml"

test "$SIRUI_DB_NAME" = l2
test "$REVISION" = "$SIRUI_EXPECTED_REVISION"
test -z "$(git status --porcelain)"
case "$STUDY_ROOT" in /*) ;; *) echo "canary root must be absolute" >&2; exit 2 ;; esac
case "$SCRATCH_ROOT" in /*) ;; *) echo "canary scratch must be absolute" >&2; exit 2 ;; esac
case "$RUNTIME_ROOT" in /*) ;; *) echo "runtime root must be absolute" >&2; exit 2 ;; esac
test "$(realpath -m -- "$STUDY_ROOT")" = "$STUDY_ROOT"
test "$(realpath -m -- "$SCRATCH_ROOT")" = "$SCRATCH_ROOT"
test "$(realpath -m -- "$RUNTIME_ROOT")" = "$RUNTIME_ROOT"
[[ "$STUDY_ROOT" == /tmp/* ]]
[[ "$SCRATCH_ROOT" == /tmp/* ]]
[[ "$SIRUI_CANARY_DATE" =~ ^2026-(04|05|06)-[0-9]{2}$ ]]
[[ "$SIRUI_CANARY_CODES" =~ ^[0-9]{6}(,[0-9]{6})*$ ]]
[[ "$SIRUI_RESPONSE_EXECUTION_MODE" =~ ^(legacy|optimized)$ ]]
test ! -e "$STUDY_ROOT"
test ! -e "$SCRATCH_ROOT"
test -d "$RUNTIME_ROOT"

RUNTIME_MANIFEST="$RUNTIME_ROOT/RUNTIME_BUNDLE.json"
test -s "$RUNTIME_MANIFEST"
jq -e '
  (.status == "complete")
  and (.pending_parameter_set_count == 0)
  and (.pending_calibration_specification_count == 0)
  and (.contains_raw_l2_rows == false)
  and (.copied_source_day_bucket_files == 0)
  and (.contains_derived_day_buckets == false)
  and (.contains_placebo == false)
' "$RUNTIME_MANIFEST" >/dev/null

PARAM_RELATIVE="$(jq -er '.params_frozen.relative_path' "$RUNTIME_MANIFEST")"
PARAM_MANIFEST_RELATIVE="$(jq -er '.parameter_manifest.relative_path' "$RUNTIME_MANIFEST")"
BASELINE_MANIFEST_RELATIVE="$(jq -er '.baseline_manifest.relative_path' "$RUNTIME_MANIFEST")"
for relative in \
  "$PARAM_RELATIVE" \
  "$PARAM_MANIFEST_RELATIVE" \
  "$BASELINE_MANIFEST_RELATIVE"
do
  case "$relative" in
    /*|../*|*/../*|*/..) echo "unsafe runtime relative path: $relative" >&2; exit 2 ;;
  esac
done
PARAM_PATH="$RUNTIME_ROOT/$PARAM_RELATIVE"
PARAM_MANIFEST_PATH="$RUNTIME_ROOT/$PARAM_MANIFEST_RELATIVE"
BASELINE_MANIFEST_PATH="$RUNTIME_ROOT/$BASELINE_MANIFEST_RELATIVE"
test -s "$PARAM_PATH"
test -s "$PARAM_MANIFEST_PATH"
test -s "$BASELINE_MANIFEST_PATH"
test "$(sha256sum "$PARAM_PATH" | awk '{print $1}')" = \
  "$(jq -er '.params_frozen.sha256' "$RUNTIME_MANIFEST")"
test "$(sha256sum "$PARAM_MANIFEST_PATH" | awk '{print $1}')" = \
  "$(jq -er '.parameter_manifest.sha256' "$RUNTIME_MANIFEST")"
test "$(sha256sum "$BASELINE_MANIFEST_PATH" | awk '{print $1}')" = \
  "$(jq -er '.baseline_manifest.sha256' "$RUNTIME_MANIFEST")"

LIQUIDITY_DATES_PATH="$(jq -er '
  .source_liquidity_artifacts[]
  | select(.relative_path | endswith("liquidity_group_2026q2_dates_v1.parquet"))
  | .path
' "$RUNTIME_MANIFEST")"
LIQUIDITY_DATES_HASH="$(jq -er '
  .source_liquidity_artifacts[]
  | select(.relative_path | endswith("liquidity_group_2026q2_dates_v1.parquet"))
  | .sha256
' "$RUNTIME_MANIFEST")"
test -s "$LIQUIDITY_DATES_PATH"
test "$(sha256sum "$LIQUIDITY_DATES_PATH" | awk '{print $1}')" = \
  "$LIQUIDITY_DATES_HASH"
LIQUIDITY_ROOT="$(dirname "$LIQUIDITY_DATES_PATH")"

REFERENCE_ROOT="$(jq -er '.source_reference.path' "$RUNTIME_MANIFEST")"
test -d "$REFERENCE_ROOT"
test "$(jq -er '.source_reference.artifacts | length' "$RUNTIME_MANIFEST")" -eq 3
while IFS=$'\t' read -r path expected_hash
do
  test -s "$path"
  test "$(sha256sum "$path" | awk '{print $1}')" = "$expected_hash"
done < <(
  jq -er '.source_reference.artifacts[] | [.path, .sha256] | @tsv' \
    "$RUNTIME_MANIFEST"
)

mkdir -p "$STUDY_ROOT" "$SCRATCH_ROOT"
export SIRUI_OUTPUT_ROOT="$STUDY_ROOT"
export SIRUI_SCRATCH_ROOT="$SCRATCH_ROOT"

mkdir -p \
  "$ROOT/hist_baselines/hist_baseline_v1/win_0930_0933" \
  "$ROOT/calibration" \
  "$ROOT/anchors/raw"
ln -s \
  "$RUNTIME_ROOT/hist_baselines/hist_baseline_v1/win_0930_0933/frozen" \
  "$ROOT/hist_baselines/hist_baseline_v1/win_0930_0933/frozen"
ln -s "$LIQUIDITY_ROOT" "$ROOT/calibration/liquidity"
ln -s "$REFERENCE_ROOT" "$ROOT/anchors/raw/reference"
ln -s "$RUNTIME_MANIFEST" "$ROOT/RUNTIME_BUNDLE.json"

mkdir -p "$STUDY_ROOT/guards" "$STUDY_ROOT/logs"
GUARD_POINTER="$STUDY_ROOT/guards/panel.manifest_path"
GUARD_LOG="$STUDY_ROOT/logs/panel.log"
python scripts/run_guarded.py \
  --name "formal_response_${SIRUI_RESPONSE_EXECUTION_MODE}_${SHORT_REVISION}" \
  --memory-max 100G \
  --manifest-out "$GUARD_POINTER" \
  --log "$GUARD_LOG" \
  --watchdog-timeout 7200 \
  --watchdog-check-interval 30 \
  --watchdog-cpu-progress \
  --watchdog-path "$ROOT/performance/query_telemetry.jsonl" \
  --watchdog-path "$ROOT/formal_multiwindow" -- \
  python -u scripts/run_formal_panel.py \
  --start "$SIRUI_CANARY_DATE" \
  --end "$SIRUI_CANARY_DATE" \
  --phase evaluation \
  --workers 2 \
  --compute-workers 16 \
  --compute-queue-depth 18 \
  --parser-threads 4 \
  --materialized-day-limit 1 \
  --worker-internal-threads 1 \
  --train-artifact-mode sufficient \
  --pair-scoring-mode stream \
  --event-replay-mode fused \
  --response-execution-mode "$SIRUI_RESPONSE_EXECUTION_MODE" \
  --capture-exactness-evidence \
  --evaluation-config "$EVALUATION_CONFIG" \
  --evaluation-id intraday_open3m_vwap0944_0945_v1 \
  --registry "$REGISTRY" \
  --frozen-parameters-root "$SIRUI_RUNTIME_BUNDLE_ROOT" \
  --no-build-labels \
  --codes "$SIRUI_CANARY_CODES" \
  --output-root "$ROOT" \
  --derived-scratch-root "$SCRATCH_ROOT/evaluation" \
  --stock-day-progress

test -s "$GUARD_POINTER"
GUARD_MANIFEST="$(cat "$GUARD_POINTER")"
test -s "$GUARD_MANIFEST"
jq -e '
  (.exit_code == 0)
  and (.killed_by_guard == false)
  and (.termination_reason == null)
  and (.guard_error == null)
  and (.watchdog.enabled == true)
  and (.watchdog.triggered == false)
  and (
    .resource_usage
    | has("wall_seconds")
      and has("cpu_usage_seconds")
      and has("cpu_user_seconds")
      and has("cpu_system_seconds")
      and has("cpu_throttled_seconds")
      and has("average_effective_cores")
      and has("io_read_bytes")
      and has("io_write_bytes")
      and has("io_read_operations")
      and has("io_write_operations")
      and has("memory_peak_bytes")
      and has("memory_current_end_bytes")
  )
  and (.resource_usage.wall_seconds >= 0)
  and (.resource_usage.cpu_usage_seconds >= 0)
  and (.resource_usage.cpu_user_seconds >= 0)
  and (.resource_usage.cpu_system_seconds >= 0)
  and (
    (.resource_usage.cpu_throttled_seconds == null)
    or (.resource_usage.cpu_throttled_seconds >= 0)
  )
  and (.resource_usage.average_effective_cores >= 0)
  and (
    (.resource_usage.io_read_bytes == null)
    or (.resource_usage.io_read_bytes >= 0)
  )
  and (
    (.resource_usage.io_write_bytes == null)
    or (.resource_usage.io_write_bytes >= 0)
  )
  and (
    (.resource_usage.io_read_operations == null)
    or (.resource_usage.io_read_operations >= 0)
  )
  and (
    (.resource_usage.io_write_operations == null)
    or (.resource_usage.io_write_operations >= 0)
  )
  and (.resource_usage.memory_peak_bytes >= 0)
  and (.resource_usage.memory_current_end_bytes >= 0)
' "$GUARD_MANIFEST" >/dev/null

COMPLETE_MANIFESTS=(
  "$ROOT/formal_multiwindow/formal_multiwindow_runner_v1/"complete_*.json
)
test "${#COMPLETE_MANIFESTS[@]}" -eq 1
test -s "${COMPLETE_MANIFESTS[0]}"
test ! -e "$ROOT/intraday_labels"
EVALUATION_BUCKET="$ROOT/derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0933/date=$SIRUI_CANARY_DATE"
test ! -e "$EVALUATION_BUCKET"
echo "FORMAL_RESPONSE_CANARY_COMPLETE root=$ROOT date=$SIRUI_CANARY_DATE guard=$GUARD_MANIFEST"
