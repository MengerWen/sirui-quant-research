#!/usr/bin/env bash
set -Eeuo pipefail

EXPECTED_REVISION=''
OUTPUT_ROOT=''
SCRATCH_ROOT=''
RUN_KIND=''
START_DATE=''
END_DATE=''
STUDY_CONFIG=''
FROZEN_PARAMETERS=''
FROZEN_PARAMETERS_SHA256=''
FROZEN_GATE_BUNDLE_HASH='809263ff18aba5e75f5a8843720d31ff3938f5b52c0a512d502b92cc5faf1004'
FORMAL_CONFIG='因子/algobench/configs/open5m_count_proxy_factor_matrix_v2.yaml'
EVALUATION_CONFIG='因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml'
PROXY_REGISTRY='PLAN/factor_preregister_intraday_open5m_cancel_phase_v1.yaml'
FULL_HISTORY_COMPLETENESS='/home/wenjie/hdd-store/outputs/sirui/open5m-readiness/open5m_20250102_20260630_ced0f4b06c9b46e9c22d191715d9edc21a09b3bf/DATA_COMPLETENESS.json'
FULL_HISTORY_COMPLETENESS_SHA256='bdacaed81d4ff8da05906c7cdb4fcfc8e043cdf9215e9677d0b1c330c9c2b555'
while (($#)); do
  case "$1" in
    --expected-revision) EXPECTED_REVISION="$2"; shift 2 ;;
    --output-root) OUTPUT_ROOT="$2"; shift 2 ;;
    --scratch-root) SCRATCH_ROOT="$2"; shift 2 ;;
    --run-kind) RUN_KIND="$2"; shift 2 ;;
    --start) START_DATE="$2"; shift 2 ;;
    --end) END_DATE="$2"; shift 2 ;;
    --study-config) STUDY_CONFIG="$2"; shift 2 ;;
    --registry) PROXY_REGISTRY="$2"; shift 2 ;;
    --frozen-parameters) FROZEN_PARAMETERS="$2"; shift 2 ;;
    --frozen-parameters-sha256) FROZEN_PARAMETERS_SHA256="$2"; shift 2 ;;
    --resume) printf '%s\n' '--resume is forbidden' >&2; exit 64 ;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 64 ;;
  esac
done

[[ "$EXPECTED_REVISION" =~ ^[0-9a-f]{40}$ ]]
[[ "$OUTPUT_ROOT" = /* && "$OUTPUT_ROOT" != / ]]
[[ "$SCRATCH_ROOT" = /* && "$SCRATCH_ROOT" != / ]]
[[ "$FROZEN_PARAMETERS" = /* ]]
[[ "$FROZEN_PARAMETERS_SHA256" =~ ^[0-9a-f]{64}$ ]]

[[ "$STUDY_CONFIG" == "因子/algobench/configs/formal_logic_intraday_open5m_count_proxy_v2.yaml" ]]
[[ "$PROXY_REGISTRY" == "PLAN/factor_preregister_intraday_open5m_cancel_phase_v1.yaml" ]]
[[ "$OUTPUT_ROOT" != "$SCRATCH_ROOT" ]]
case "$RUN_KIND:$START_DATE:$END_DATE" in
  canary:2026-04-01:2026-04-01|q2:2026-04-01:2026-06-30|full_history:2025-01-02:2026-06-30) ;;
  *) printf '%s\n' 'run kind and interval do not match the frozen contract' >&2; exit 64 ;;
esac
test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain)"
test -d "$OUTPUT_ROOT/run/logs"
test -d "$OUTPUT_ROOT/run/guards"
test -d "$SCRATCH_ROOT"
test -f "$STUDY_CONFIG"
test "$(sha256sum "$FROZEN_PARAMETERS" | awk '{print $1}')" = "$FROZEN_PARAMETERS_SHA256"

command -v findmnt >/dev/null
RUN_TOKEN="$(printf '%s' "$SCRATCH_ROOT" | sha256sum | cut -c1-16)"
PROGRESS_HOT_ROOT="/tmp/sirui-open5m-progress-$RUN_TOKEN"
test ! -e "$PROGRESS_HOT_ROOT"
mkdir -p "$PROGRESS_HOT_ROOT"
PROGRESS_HOT_FSTYPE="$(findmnt -n -o FSTYPE -T "$PROGRESS_HOT_ROOT" | tr -d '[:space:]')"
case "$PROGRESS_HOT_FSTYPE" in
  fuse*|nfs*|cifs|smb3)
    printf 'progress hot root must use a local filesystem, got %s\n' \
      "$PROGRESS_HOT_FSTYPE" >&2
    exit 64
    ;;
esac
export SIRUI_PROGRESS_HOT_ROOT="$PROGRESS_HOT_ROOT"
export NUMBA_CACHE_DIR="${NUMBA_CACHE_DIR:-/tmp/sirui-numba-$EXPECTED_REVISION}"
mkdir -p "$NUMBA_CACHE_DIR"

FORMAL_LOG="$OUTPUT_ROOT/run/logs/formal_panel.log"
FORMAL_GUARD_POINTER="$OUTPUT_ROOT/run/guards/formal_panel.manifest_path"
EVALUATION_LOG="$OUTPUT_ROOT/run/logs/evaluation.log"
EVALUATION_GUARD_POINTER="$OUTPUT_ROOT/run/guards/evaluation.manifest_path"
STARTED_EPOCH="$(date +%s)"
printf '%s\n' "$STARTED_EPOCH" > "$OUTPUT_ROOT/run/started_epoch"
EXCLUDED_DATE_ARGS=()
STUDY_DATE_ARGS=()
INTERVAL_CONTRACT_ARGS=()
LABEL_ARGS=(--build-labels)
CANARY_APPROVAL_ARGS=()
if [[ "$RUN_KIND" == canary ]]; then
  STUDY_DATE_ARGS=(--study-date-subset)
  LABEL_ARGS=(--no-build-labels)
  CANARY_APPROVAL_ARGS=(--allow-unapproved-research-canary)
fi
if [[ "$RUN_KIND" == full_history ]]; then
  EXCLUDED_DATE_ARGS=(
    --exclude-dates
    2026-03-23,2026-03-24,2026-03-25,2026-03-26,2026-03-27
  )
  test -s "$FULL_HISTORY_COMPLETENESS"
  test "$(sha256sum "$FULL_HISTORY_COMPLETENESS" | awk '{print $1}')" = \
    "$FULL_HISTORY_COMPLETENESS_SHA256"
  HISTORY_EVIDENCE_ROOT="$OUTPUT_ROOT/run/history_contract"
  PANEL_READINESS="$HISTORY_EVIDENCE_ROOT/PANEL_READINESS.json"
  INTERVAL_CONTRACT="$HISTORY_EVIDENCE_ROOT/INTERVAL_CONTRACT.json"
  mkdir -p "$HISTORY_EVIDENCE_ROOT"
  python -u scripts/prepare_open5m_count_proxy_history_contract.py \
    --config "$FORMAL_CONFIG" \
    --study-config "$STUDY_CONFIG" \
    --evaluation-config "$EVALUATION_CONFIG" \
    --registry "$PROXY_REGISTRY" \
    --business-revision "$EXPECTED_REVISION" \
    --requested-start "$START_DATE" \
    --requested-end "$END_DATE" \
    --data-completeness "$FULL_HISTORY_COMPLETENESS" \
    --readiness-output "$PANEL_READINESS" \
    --contract-output "$INTERVAL_CONTRACT"
  INTERVAL_CONTRACT_ARGS=(--interval-contract "$INTERVAL_CONTRACT")
fi

python -u scripts/run_guarded.py \
  --name "open5m_proxy_bank_panel_$(git rev-parse --short=12 HEAD)" \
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
    "${EXCLUDED_DATE_ARGS[@]}" \
    "${STUDY_DATE_ARGS[@]}" \
    "${INTERVAL_CONTRACT_ARGS[@]}" \
    "${CANARY_APPROVAL_ARGS[@]}" \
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
    "${LABEL_ARGS[@]}" \
    --output-root "$OUTPUT_ROOT/output" \
    --derived-scratch-root "$SCRATCH_ROOT/derived"

if [[ "$RUN_KIND" != canary ]]; then
python -u scripts/run_guarded.py \
  --name "open5m_proxy_bank_evaluation_$(git rev-parse --short=12 HEAD)" \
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
    --run-kind "$RUN_KIND" \
    --start "$START_DATE" \
    --end "$END_DATE" \
    --registry "$PROXY_REGISTRY" \
    "${INTERVAL_CONTRACT_ARGS[@]}" \
    --result-json "$OUTPUT_ROOT/evaluation/EVALUATION_RESULT.json"
fi

test ! -e "$OUTPUT_ROOT/output/pair_candidates"
test ! -e "$OUTPUT_ROOT/output/.pair-candidate-staging"
python -u scripts/build_open5m_count_proxy_bank_result.py \
  --expected-revision "$EXPECTED_REVISION" \
  --output-root "$OUTPUT_ROOT" \
  --scratch-root "$SCRATCH_ROOT" \
  --run-kind "$RUN_KIND" \
  --start "$START_DATE" \
  --end "$END_DATE" \
  --registry "$PROXY_REGISTRY" \
  "${INTERVAL_CONTRACT_ARGS[@]}" \
  "${CANARY_APPROVAL_ARGS[@]}" \
  --expected-frozen-gate-bundle-hash "$FROZEN_GATE_BUNDLE_HASH" \
  --result-json "$OUTPUT_ROOT/FORMAL_STUDY_RESULT.json"

if [[ "$RUN_KIND" == canary ]]; then
  exit 0
fi

tar -C "$OUTPUT_ROOT" -czf "$OUTPUT_ROOT/open5m_count_proxy_bank_evidence.tar.gz" \
  FORMAL_STUDY_RESULT.json evaluation run output/panel_win0930_0935/shards \
  output/panel_win0930_0935/factor_blocks
sha256sum \
  "$OUTPUT_ROOT/FORMAL_STUDY_RESULT.json" \
  "$OUTPUT_ROOT/open5m_count_proxy_bank_evidence.tar.gz" \
  > "$OUTPUT_ROOT/EVIDENCE_SHA256SUMS"
sha256sum -c "$OUTPUT_ROOT/EVIDENCE_SHA256SUMS"
