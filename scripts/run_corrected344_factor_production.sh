#!/usr/bin/env bash
set -euo pipefail

cd /home/wangly/src/sirui-quant-research
: "${EXPECTED_REVISION:?EXPECTED_REVISION is required}"
[[ $(git rev-parse HEAD) == "$EXPECTED_REVISION" ]]
[[ $(git branch --show-current) == main ]]
[[ -z $(git status --porcelain=v1 --untracked-files=all) ]]
source scripts/server-env.sh
control=/home/wangly/.local/state/sirui/corrected344-production-20261024T1547Z
hot=/tmp/wangly-corrected344-production-20261024T1547Z
run=/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/corrected344-production-20261024T1547Z/factor-bank
scratch=/home/wangly/hdd-store/scratch/sirui/corrected344-production-20261024T1547Z
mkdir -p "$control" "$hot"
export SIRUI_MEM_QUOTA_GIB=100
export SIRUI_GUARD_RUNTIME_ROOT="$control/guard-runtime"
export PYTHONPATH="$PWD/因子/algobench/src:$PWD/lv2_snapshot_workspace/src:$PWD/因子/lowlat/src:$PWD/scripts"
export NUMBA_CACHE_DIR=/tmp/wangly-corrected344-p75-20261024/business-numba-r03
export PYTHONPYCACHEPREFIX=/tmp/wangly-corrected344-p75-20261024/business-pycache-r03
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1 NUMBA_NUM_THREADS=1
export NUMPY_MADVISE_HUGEPAGE=0 MIMALLOC_ALLOW_THP=0 ARROW_DEFAULT_MEMORY_POOL=mimalloc

attempt=${ATTEMPT:-production-$(date -u +%Y%m%dT%H%M%SZ)}
input="$control/input-preflight-$EXPECTED_REVISION.json"
args=(--input-preflight "$input"
 --accepted-preflight /home/wangly/.local/state/sirui/corrected344-p75-20261024/inputs-r10/input-preflight.json
 --state-root "$control" --resource-config "$PWD/因子/algobench/configs/szse_model328_resources_v1.json"
 --output-root "$run" --scratch-root "$scratch" --hot-root "$hot"
 --expected-revision "$EXPECTED_REVISION" --attempt "$attempt"
 --object-publication-prefix sirui-wangly/wangly --object-publication-mount /home/wangly/hdd-store)
guard=(/usr/bin/python3.14 scripts/run_guarded.py --memory-max 100G --cpu-quota 1600%
 --lock-name heavy_task --trading-window freeze --watchdog-timeout 600
 --watchdog-check-interval 30 --watchdog-cpu-progress --watchdog-path "$control")

exec 9>/tmp/sirui-heavy-task-1007.lock
flock -n 9
if [[ ! -f "$input" ]]; then
 "${guard[@]}" --name corrected344-production-preflight --manifest-pointer --manifest-out "$control/preflight-$attempt-guard.path" \
  --log "$control/preflight-$attempt.log" -- "$SIRUI_VENV/bin/python" scripts/run_corrected344_factor_production.py prepare "${args[@]}"
fi
exec "${guard[@]}" --name corrected344-production --manifest-pointer --manifest-out "$control/$attempt-guard.path" \
 --log "$control/$attempt.log" -- "$SIRUI_VENV/bin/python" scripts/run_corrected344_factor_production.py run "${args[@]}"
