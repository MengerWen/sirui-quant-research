#!/usr/bin/env bash
set -euo pipefail

repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
cd "$repo"
source scripts/server-env.sh
: "${SIRUI_STORAGE_PLAN:?A reviewed full-period storage plan is required}"
/usr/bin/python3.14 scripts/storage_capacity.py validate --plan "$SIRUI_STORAGE_PLAN"
: "${RUN_ID:?RUN_ID is required}"
: "${EXPECTED_REVISION:?EXPECTED_REVISION is required}"
: "${PREPARATION_ROOT:?PREPARATION_ROOT is required}"
: "${RUNTIME_CACHE_ROOT:?RUNTIME_CACHE_ROOT is required}"
: "${BENCHMARK_DATES:?BENCHMARK_DATES is required}"
mode=${1:-preflight}
[[ "$mode" == preflight || "$mode" == production ]]
[[ "$RUN_ID" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]
[[ $(git rev-parse HEAD) == "$EXPECTED_REVISION" ]]
[[ $(git branch --show-current) == main ]]

run="$SIRUI_OUTPUT_ROOT/published/szse-model328-factor-bank/$RUN_ID"
hot="/tmp/wangly-szse-model328-$RUN_ID"
scratch="$SIRUI_SCRATCH_ROOT/szse-model328-factor-bank/$RUN_ID"
configs="$repo/因子/algobench/configs"
attempt=${ATTEMPT:-$(date -u +%Y%m%dT%H%M%SZ)}
[[ "$attempt" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]
mkdir -p "$run" "$hot" "$scratch"
cp -- "$repo/scripts/run_szse_model328_factor_recompute.sh" "$run/launcher.sh"
export SIRUI_MEM_QUOTA_GIB=100
export SIRUI_GUARD_RUNTIME_ROOT="$hot/guard-runtime"
export PYTHONPATH="$repo/因子/algobench/src:$repo/lv2_snapshot_workspace/src:$repo/因子/lowlat/src:$repo/scripts:$RUNTIME_CACHE_ROOT/site-packages"
export NUMBA_CACHE_DIR="${NUMBA_CACHE_DIR:-$RUNTIME_CACHE_ROOT/numba-cache}"
export PYTHONPYCACHEPREFIX="${PYTHONPYCACHEPREFIX:-$RUNTIME_CACHE_ROOT/pycache}"

args=(--feature-manifest "$run/inputs/feature-manifest.json"
 --input-preflight "$run/inputs/input-preflight.json" --benchmark-dates "$BENCHMARK_DATES"
 --priority-dates-file "$BENCHMARK_DATES" --resource-config "$configs/szse_model328_resources_v1.json"
 --output-root "$run/factor-bank" --scratch-root "$scratch" --hot-root "$hot/factor-bank"
 --expected-revision "$EXPECTED_REVISION" --attempt "$attempt"
 --performance-policy "${PERFORMANCE_POLICY:-strict}"
 --object-publication-prefix sirui-wangly/wangly --object-publication-mount /home/wangly/hdd-store)
guard=(/usr/bin/python3.14 scripts/run_guarded.py --name "model328-$mode"
 --memory-max 100G --cpu-quota 1600% --lock-name heavy_task --trading-window freeze
 --watchdog-timeout 600 --watchdog-check-interval 30 --watchdog-path "$hot" --watchdog-cpu-progress
 --manifest-out "$run/${mode}_${attempt}_guard.path" --log "$run/${mode}_${attempt}.log")
if [[ "$mode" == preflight ]]; then
 flock -n "/tmp/sirui-heavy-task-$(id -u).lock" "${guard[@]}" -- /bin/bash -c '
  set -euo pipefail
  /usr/bin/python3.14 scripts/build_szse_model328_feature_manifest.py \
   --authority-observation "$1/szse_model328_authority_observation_v1.json" \
   --output "$2/inputs/feature-manifest.json" --input-preflight-out "$2/inputs/input-preflight.json" \
   --config "$1/formal_scoring_open5m_model328_v1.yaml" \
   --dates-file "$1/open5m_calibration_dates_full_2024_2026q2_v1.txt" \
   --runtime-parameters "$SIRUI_OUTPUT_ROOT/published/structural-calibration-grouped-v1/full-601d-exact-20261011T1209Z/calibration/runtime_parameters_v2.json" \
   --quote-tick-validation-root "$PREPARATION_ROOT/quote-validation" \
   --runtime-cache-manifest "$RUNTIME_CACHE_ROOT/runtime_cache.json" --expected-revision "$EXPECTED_REVISION"
  shift 2
  exec /usr/bin/python3.14 scripts/run_szse_model328_factor_recompute.py --preflight-only "$@"
 ' model328-preflight "$configs" "$run" "${args[@]}"
else
 : "${PERFORMANCE_GATE:?PERFORMANCE_GATE is required}"
 flock -n "/tmp/sirui-heavy-task-$(id -u).lock" "${guard[@]}" -- /usr/bin/python3.14 \
  scripts/run_szse_model328_factor_recompute.py --resume --performance-gate "$PERFORMANCE_GATE" "${args[@]}"
fi
