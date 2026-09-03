#!/usr/bin/env bash
set -Eeuo pipefail

# This check is intentionally before every mkdir or launcher path construction.
FULL_HISTORY_APPROVAL_ERROR='full_history requires explicit human approval'

EXPECTED_REVISION=''
OUTPUT_ROOT=''
SCRATCH_ROOT=''
RUN_KIND=''
ANALYSIS_MODE='actual_only'
FULL_HISTORY_AUTHORIZED='false'
REGISTRY='PLAN/factor_preregister_intraday_open5m_new_factor_prescreen_v1.yaml'
PERFORMANCE_CONFIG='因子/algobench/configs/intraday_open5m_new_factor_prescreen_single_day_performance_v1.yaml'
FULL_HISTORY_CONFIG='因子/algobench/configs/intraday_open5m_new_factor_prescreen_full_history_v1.yaml'

while (($#)); do
  case "$1" in
    --expected-revision) EXPECTED_REVISION="$2"; shift 2 ;;
    --output-root) OUTPUT_ROOT="$2"; shift 2 ;;
    --scratch-root) SCRATCH_ROOT="$2"; shift 2 ;;
    --run-kind) RUN_KIND="$2"; shift 2 ;;
    --analysis-mode) ANALYSIS_MODE="$2"; shift 2 ;;
    --full-history-authorized) FULL_HISTORY_AUTHORIZED="$2"; shift 2 ;;
    --resume) printf '%s\n' '--resume is forbidden' >&2; exit 64 ;;
    *) printf 'unknown argument: %s\n' "$1" >&2; exit 64 ;;
  esac
done

if [[ "$RUN_KIND" == full_history && "$FULL_HISTORY_AUTHORIZED" != true ]]; then
  printf '%s\n' "$FULL_HISTORY_APPROVAL_ERROR" >&2
  exit 77
fi

[[ "$EXPECTED_REVISION" =~ ^[0-9a-f]{40}$ ]]
[[ "$OUTPUT_ROOT" = /home/wenjie/hdd-store/outputs/sirui/* ]]
[[ "$SCRATCH_ROOT" = /home/wenjie/hdd-store/scratch/sirui/* ]]
[[ "$OUTPUT_ROOT" != "$SCRATCH_ROOT" ]]
[[ "$ANALYSIS_MODE" == actual_only ]]
case "$RUN_KIND" in
  compute_profile|cold_e2e)
    START_DATE='2026-04-01'
    END_DATE='2026-04-01'
    ;;
  full_history)
    START_DATE='2024-01-01'
    END_DATE='2026-06-30'
    [[ "$ANALYSIS_MODE" == actual_only ]]
    ;;
  *) printf '%s\n' 'unknown run kind' >&2; exit 64 ;;
esac

test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain)"
test -d "$OUTPUT_ROOT"
if [[ "$RUN_KIND" != full_history ]]; then
  while IFS= read -r existing; do
    case "$(basename "$existing")" in
      launcher.sh|launcher.log|launcher.pid|formal.log|guard_manifest.json) ;;
      *) printf 'output root is not fresh: %s\n' "$existing" >&2; exit 64 ;;
    esac
  done < <(find "$OUTPUT_ROOT" -mindepth 1 -maxdepth 1 -print)
  test ! -e "$SCRATCH_ROOT"
fi
test -f "$REGISTRY"
test -f "$PERFORMANCE_CONFIG"
test -f "$FULL_HISTORY_CONFIG"
mkdir -p "$SCRATCH_ROOT"

python -u scripts/run_open5m_new_factor_prescreen.py \
  --mode "$RUN_KIND" \
  --analysis-mode "$ANALYSIS_MODE" \
  --date "$START_DATE" \
  --end "$END_DATE" \
  --registry "$REGISTRY" \
  --performance-config "$PERFORMANCE_CONFIG" \
  --output-root "$OUTPUT_ROOT" \
  --scratch-root "$SCRATCH_ROOT" \
  --expected-revision "$EXPECTED_REVISION" \
  --full-history-authorized "$FULL_HISTORY_AUTHORIZED" \
  --full-history-config "$FULL_HISTORY_CONFIG" \
  --progress-path "$OUTPUT_ROOT/progress.json"

# A full-history launcher.sh is created by the operator only after this business
# command has passed the approval check above; the task never self-authorizes.
