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
: "${SIRUI_SOURCE_CALIBRATION_OUTPUT_ROOT:?frozen calibration root is required}"
: "${SIRUI_SOURCE_CALIBRATION_RUN_ID:?frozen calibration run id is required}"
: "${SIRUI_SOURCE_CALIBRATION_REVISION:?frozen calibration revision is required}"

STUDY_ROOT="$SIRUI_CANARY_STUDY_ROOT"
ROOT="$STUDY_ROOT/algobench"
SCRATCH_ROOT="$SIRUI_CANARY_SCRATCH_ROOT"
REFERENCE_ROOT="${SIRUI_REFERENCE_OUTPUT_ROOT:-$SIRUI_OUTPUT_ROOT/algobench}"
REVISION="$(git rev-parse HEAD)"
SHORT_REVISION="$(git rev-parse --short=8 HEAD)"
RUN_ID="$(basename "$STUDY_ROOT")"
STUDY_CONFIG="因子/algobench/configs/formal_logic_intraday_2026q2.yaml"
EVALUATION_CONFIG="因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml"
REGISTRY="PLAN/factor_preregister_2026q2_intraday.yaml"

test "$SIRUI_DB_NAME" = l2
test "$REVISION" = "$SIRUI_EXPECTED_REVISION"
test -z "$(git status --porcelain)"
case "$STUDY_ROOT" in /*) ;; *) echo "canary root must be absolute" >&2; exit 2 ;; esac
case "$SCRATCH_ROOT" in /*) ;; *) echo "canary scratch must be absolute" >&2; exit 2 ;; esac
[[ "$RUN_ID" =~ ^formal_response_canary_[0-9]{8}T[0-9]{6}Z_${SHORT_REVISION}$ ]]
[[ "$SIRUI_CANARY_DATE" =~ ^2026-(04|05|06)-[0-9]{2}$ ]]
[[ "$SIRUI_CANARY_CODES" =~ ^[0-9]{6}(,[0-9]{6})*$ ]]
[[ "$SIRUI_RESPONSE_EXECUTION_MODE" =~ ^(legacy|optimized)$ ]]
test ! -e "$STUDY_ROOT"
test ! -e "$SCRATCH_ROOT"
test -d "$SIRUI_SOURCE_CALIBRATION_OUTPUT_ROOT"
test -d "$REFERENCE_ROOT/anchors/raw/reference"

mkdir -p "$STUDY_ROOT" "$SCRATCH_ROOT"
export SIRUI_OUTPUT_ROOT="$STUDY_ROOT"
export SIRUI_SCRATCH_ROOT="$SCRATCH_ROOT"

mkdir -p "$ROOT/anchors/raw"
ln -s "$REFERENCE_ROOT/anchors/raw/reference" "$ROOT/anchors/raw/reference"

python scripts/import_intraday_calibration_handoff.py \
  --source-output-root "$SIRUI_SOURCE_CALIBRATION_OUTPUT_ROOT" \
  --source-run-id "$SIRUI_SOURCE_CALIBRATION_RUN_ID" \
  --source-revision "$SIRUI_SOURCE_CALIBRATION_REVISION" \
  --target-output-root "$ROOT" \
  --target-study-config "$STUDY_CONFIG" \
  --target-revision "$REVISION" \
  --manifest-out "$ROOT/CALIBRATION_HANDOFF.json"

test -s "$ROOT/CALIBRATION_HANDOFF.json"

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
  --frozen-parameters-root "$ROOT" \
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
' "$GUARD_MANIFEST" >/dev/null

COMPLETE_MANIFESTS=(
  "$ROOT/formal_multiwindow/formal_multiwindow_runner_v1/"complete_*.json
)
test "${#COMPLETE_MANIFESTS[@]}" -eq 1
test -s "${COMPLETE_MANIFESTS[0]}"
test ! -e "$ROOT/intraday_labels"
echo "FORMAL_RESPONSE_CANARY_COMPLETE root=$ROOT date=$SIRUI_CANARY_DATE guard=$GUARD_MANIFEST"
