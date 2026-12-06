#!/usr/bin/env bash
set -Eeuo pipefail

EXPECTED_REVISION=''
OUTPUT_ROOT=''
SCRATCH_ROOT=''
START_DATE=''
END_DATE=''
STUDY_CONFIG=''
FROZEN_PARAMETERS=''
FROZEN_PARAMETERS_SHA256=''
FROZEN_GATE_BUNDLE_HASH='809263ff18aba5e75f5a8843720d31ff3938f5b52c0a512d502b92cc5faf1004'
FORMAL_CONFIG='因子/algobench/configs/open5m_count_proxy_factor_matrix_v2.yaml'
EVALUATION_CONFIG='因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml'
PROXY_REGISTRY='PLAN/factor_preregister_intraday_open5m_cancel_phase_v1.yaml'

while (($#)); do
  case "$1" in
    --expected-revision) EXPECTED_REVISION="$2"; shift 2 ;;
    --output-root) OUTPUT_ROOT="$2"; shift 2 ;;
    --scratch-root) SCRATCH_ROOT="$2"; shift 2 ;;
    --start) START_DATE="$2"; shift 2 ;;
    --end) END_DATE="$2"; shift 2 ;;
    --study-config) STUDY_CONFIG="$2"; shift 2 ;;
    --registry) PROXY_REGISTRY="$2"; shift 2 ;;
    --frozen-parameters) FROZEN_PARAMETERS="$2"; shift 2 ;;
    --frozen-parameters-sha256) FROZEN_PARAMETERS_SHA256="$2"; shift 2 ;;
    --resume) shift ;;
    --no-resume) printf '%s\n' '--no-resume is forbidden' >&2; exit 64 ;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 64 ;;
  esac
done

[[ "$EXPECTED_REVISION" =~ ^[0-9a-f]{40}$ ]]
[[ "$OUTPUT_ROOT" = /* && "$OUTPUT_ROOT" != / ]]
[[ "$SCRATCH_ROOT" = /* && "$SCRATCH_ROOT" != / ]]
[[ "$FROZEN_PARAMETERS" = /* ]]
[[ "$FROZEN_PARAMETERS_SHA256" =~ ^[0-9a-f]{64}$ ]]
[[ "$START_DATE" == 2025-01-02 && "$END_DATE" == 2026-06-30 ]]
[[ "$STUDY_CONFIG" == '因子/algobench/configs/formal_logic_intraday_open5m_count_proxy_v2.yaml' ]]
[[ "$PROXY_REGISTRY" == 'PLAN/factor_preregister_intraday_open5m_cancel_phase_v1.yaml' ]]
[[ "$OUTPUT_ROOT" != "$SCRATCH_ROOT" ]]

test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain)"
test -d "$OUTPUT_ROOT/run/logs"
test -d "$OUTPUT_ROOT/run/guards"
test -d "$OUTPUT_ROOT/output"
test -d "$SCRATCH_ROOT"
test -f "$STUDY_CONFIG"
test "$(sha256sum "$FROZEN_PARAMETERS" | awk '{print $1}')" = \
  "$FROZEN_PARAMETERS_SHA256"
test ! -e "$OUTPUT_ROOT/FORMAL_STUDY_RESULT.json"
test ! -e "$OUTPUT_ROOT/evaluation/EVALUATION_RESULT.json"

INTERVAL_CONTRACT="$OUTPUT_ROOT/run/history_contract/INTERVAL_CONTRACT.json"
PRECALIBRATION_COMPLETE="$OUTPUT_ROOT/output/formal_multiwindow/formal_multiwindow_runner_v2/complete_2025-01-02_2026-03-20.json"
test -s "$INTERVAL_CONTRACT"
test -s "$PRECALIBRATION_COMPLETE"

SHORT_REVISION="$(git rev-parse --short=12 HEAD)"
RUN_TOKEN="$(printf '%s' "$OUTPUT_ROOT/resume/$EXPECTED_REVISION" | sha256sum | cut -c1-16)"
PROGRESS_HOT_ROOT="/tmp/sirui-open5m-resume-$RUN_TOKEN"
test ! -e "$PROGRESS_HOT_ROOT"
mkdir -p "$PROGRESS_HOT_ROOT"
export SIRUI_PROGRESS_HOT_ROOT="$PROGRESS_HOT_ROOT"
export NUMBA_CACHE_DIR="${NUMBA_CACHE_DIR:-/tmp/sirui-numba-$EXPECTED_REVISION}"
mkdir -p "$NUMBA_CACHE_DIR"

FORMAL_LOG="$OUTPUT_ROOT/run/logs/formal_panel.resume_$SHORT_REVISION.log"
FORMAL_GUARD_POINTER="$OUTPUT_ROOT/run/guards/formal_panel.manifest_path"
FORMAL_GUARD_BACKUP="$OUTPUT_ROOT/run/guards/formal_panel.pre_resume_$SHORT_REVISION.manifest_path"
EVALUATION_LOG="$OUTPUT_ROOT/run/logs/evaluation.log"
EVALUATION_GUARD_POINTER="$OUTPUT_ROOT/run/guards/evaluation.manifest_path"
test -s "$FORMAL_GUARD_POINTER"
test ! -e "$FORMAL_GUARD_BACKUP"
test ! -e "$FORMAL_LOG"
test ! -e "$EVALUATION_LOG"
test ! -e "$EVALUATION_GUARD_POINTER"
mv -- "$FORMAL_GUARD_POINTER" "$FORMAL_GUARD_BACKUP"

python -u scripts/run_guarded.py \
  --name "open5m_proxy_bank_panel_resume_$SHORT_REVISION" \
  --memory-max 100G \
  --lock-name heavy_task \
  --manifest-pointer --manifest-out "$FORMAL_GUARD_POINTER" \
  --log "$FORMAL_LOG" \
  --watchdog-timeout 7200 \
  --watchdog-check-interval 30 \
  --watchdog-path "$OUTPUT_ROOT/output" \
  --watchdog-cpu-progress \
  -- \
  python -u scripts/run_formal_panel.py \
    --start "$START_DATE" \
    --end "$END_DATE" \
    --phase evaluation \
    --exclude-dates 2026-03-23,2026-03-24,2026-03-25,2026-03-26,2026-03-27 \
    --interval-contract "$INTERVAL_CONTRACT" \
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
    --config "$FORMAL_CONFIG" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --study-config "$STUDY_CONFIG" \
    --evaluation-id intraday_open5m_vwap0944_0945_v1 \
    --registry "$PROXY_REGISTRY" \
    --frozen-parameters-root "$FROZEN_PARAMETERS" \
    --build-labels \
    --resume \
    --output-root "$OUTPUT_ROOT/output" \
    --derived-scratch-root "$SCRATCH_ROOT/derived"

python -u scripts/run_guarded.py \
  --name "open5m_proxy_bank_evaluation_resume_$SHORT_REVISION" \
  --memory-max 100G \
  --lock-name heavy_task \
  --manifest-pointer --manifest-out "$EVALUATION_GUARD_POINTER" \
  --log "$EVALUATION_LOG" \
  --watchdog-timeout 7200 \
  --watchdog-check-interval 30 \
  --watchdog-path "$OUTPUT_ROOT/evaluation" \
  --watchdog-cpu-progress \
  -- \
  python -u scripts/evaluate_open5m_count_proxy_bank.py \
    --panel-root "$OUTPUT_ROOT/output" \
    --output-root "$OUTPUT_ROOT/evaluation" \
    --run-kind full_history \
    --start "$START_DATE" \
    --end "$END_DATE" \
    --registry "$PROXY_REGISTRY" \
    --interval-contract "$INTERVAL_CONTRACT" \
    --result-json "$OUTPUT_ROOT/evaluation/EVALUATION_RESULT.json"

test ! -e "$OUTPUT_ROOT/output/pair_candidates"
test ! -e "$OUTPUT_ROOT/output/.pair-candidate-staging"
python -u scripts/build_open5m_count_proxy_bank_result.py \
  --expected-revision "$EXPECTED_REVISION" \
  --output-root "$OUTPUT_ROOT" \
  --scratch-root "$SCRATCH_ROOT" \
  --run-kind full_history \
  --start "$START_DATE" \
  --end "$END_DATE" \
  --registry "$PROXY_REGISTRY" \
  --interval-contract "$INTERVAL_CONTRACT" \
  --expected-frozen-gate-bundle-hash "$FROZEN_GATE_BUNDLE_HASH" \
  --result-json "$OUTPUT_ROOT/FORMAL_STUDY_RESULT.json"

tar -C "$OUTPUT_ROOT" -czf "$OUTPUT_ROOT/open5m_count_proxy_bank_evidence.tar.gz" \
  FORMAL_STUDY_RESULT.json evaluation run output/panel_win0930_0935/shards \
  output/panel_win0930_0935/factor_blocks
sha256sum \
  "$OUTPUT_ROOT/FORMAL_STUDY_RESULT.json" \
  "$OUTPUT_ROOT/open5m_count_proxy_bank_evidence.tar.gz" \
  > "$OUTPUT_ROOT/EVIDENCE_SHA256SUMS"
sha256sum -c "$OUTPUT_ROOT/EVIDENCE_SHA256SUMS"
