#!/usr/bin/env bash
set -euo pipefail

: "${SIRUI_RUNTIME_REPO:?SIRUI_RUNTIME_REPO is required}"
: "${CONTINUATION_REVISION:?CONTINUATION_REVISION is required}"
: "${RUN_ID:?RUN_ID is required}"
: "${EXPECTED_REVISION:?EXPECTED_REVISION is required}"
: "${PREPARATION_ROOT:?PREPARATION_ROOT is required}"
: "${RUNTIME_CACHE_ROOT:?RUNTIME_CACHE_ROOT is required}"
: "${COLLECTION_MANIFEST:?COLLECTION_MANIFEST is required}"
: "${RESUME_ATTEMPT:?RESUME_ATTEMPT is required}"
repo=$(cd -- "$SIRUI_RUNTIME_REPO" && pwd -P)
cd "$repo"
source scripts/server-env.sh
: "${SIRUI_STORAGE_PLAN:?A reviewed full-period storage plan is required}"
/usr/bin/python3.14 scripts/storage_capacity.py validate --plan "$SIRUI_STORAGE_PLAN"
[[ $(id -un) == wangly && "$RUN_ID" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]
[[ $(git rev-parse HEAD) == "$EXPECTED_REVISION" && $(git branch --show-current) == main ]]
[[ -z $(git status --porcelain=v1 --untracked-files=all) ]]
git merge-base --is-ancestor "$EXPECTED_REVISION" "$CONTINUATION_REVISION"
# The published launcher can advance while accepted business source remains pinned.
cmp -- "${BASH_SOURCE[0]}" <(git show "$CONTINUATION_REVISION:scripts/continue_szse_model328_factor_recompute.sh")
run="$SIRUI_OUTPUT_ROOT/published/szse-model328-factor-bank/$RUN_ID"
hot="/tmp/wangly-szse-model328-$RUN_ID"
[[ -d "$run/factor-bank" && -d "$hot/factor-bank" && ! -e "$run/factor-bank/_SUCCESS" ]]
attempts=("$RESUME_ATTEMPT")
if [[ -n ${RETRY_ATTEMPT:-} ]]; then attempts+=("$RETRY_ATTEMPT"); fi
for attempt in "${attempts[@]}"; do
    [[ "$attempt" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ && ! -e "$hot/factor-bank/attempts/$attempt" ]]
done
[[ ${#attempts[@]} == 1 || ${attempts[0]} != "${attempts[1]}" ]]
export BENCHMARK_DATES="$PREPARATION_ROOT/benchmark_dates.json" PERFORMANCE_POLICY=record_only
export PERFORMANCE_GATE="$run/performance_gate.json" SIRUI_MEM_QUOTA_GIB=100
export SIRUI_GUARD_RUNTIME_ROOT="$hot/control/guard-runtime"
export PYTHONPATH="$repo/因子/algobench/src:$repo/lv2_snapshot_workspace/src:$repo/因子/lowlat/src:$repo/scripts:$RUNTIME_CACHE_ROOT/site-packages"
export NUMBA_CACHE_DIR="$RUNTIME_CACHE_ROOT/business-numba" PYTHONPYCACHEPREFIX="$RUNTIME_CACHE_ROOT/business-pycache"
cp -- "${BASH_SOURCE[0]}" "$run/continuation-$RESUME_ATTEMPT-launcher.sh"
export CONTINUATION_REVISION EXPECTED_REVISION RESUME_ATTEMPT
/usr/bin/python3.14 - "$run" <<'PY'
import json,os,sys
from pathlib import Path
root=Path(sys.argv[1])
document=dict(business_revision=os.environ['EXPECTED_REVISION'],launcher_revision=os.environ['CONTINUATION_REVISION'],
              resume_attempt=os.environ['RESUME_ATTEMPT'],runtime_repo=str(Path.cwd()))
(root/f"continuation-{document['resume_attempt']}-identity.json").write_text(json.dumps(document,indent=2)+"\n")
PY
phase=production
finish() {
    local code=$?
    printf '{"exit_code":%s,"phase":"%s","business_revision":"%s","launcher_revision":"%s","attempt":"%s"}\n' \
        "$code" "$phase" "$EXPECTED_REVISION" "$CONTINUATION_REVISION" "$RESUME_ATTEMPT" > "$run/continuation-$RESUME_ATTEMPT-exit.json"
}
trap finish EXIT
guard() {
    local label=$1
    shift
    flock -n "/tmp/sirui-heavy-task-$(id -u).lock" /usr/bin/python3.14 scripts/run_guarded.py \
        --name "model328-$label" --memory-max 100G --cpu-quota 1600% --lock-name heavy_task \
        --trading-window freeze --watchdog-timeout 600 --watchdog-check-interval 30 \
        --watchdog-path "$hot" --watchdog-cpu-progress \
        --manifest-out "$run/${label}_${RESUME_ATTEMPT}_guard.path" --log "$run/${label}_${RESUME_ATTEMPT}.log" -- "$@"
}
completed=false
for ATTEMPT in "${attempts[@]}"; do
    export ATTEMPT
    if bash scripts/run_szse_model328_factor_recompute.sh production; then completed=true; break; fi
    [[ "$ATTEMPT" != "${attempts[-1]}" ]]
    /usr/bin/python3.14 - "$run/factor-bank/attempts/$ATTEMPT/result.json" <<'PY'
import sys
from algobench.prescreen_runtime import ObjectPublication
result=ObjectPublication('/home/wangly/hdd-store','sirui-wangly/wangly').read_json(sys.argv[1])
assert not result['stopped'] and result['failures']
assert all(x['failure_kind']=='date_local' for x in result['failures'])
PY
done
[[ "$completed" == true ]]
phase=final_acceptance
/usr/bin/python3.14 - "$run" "$hot" <<'PY'
import hashlib,json,sys
from pathlib import Path
from algobench.prescreen_runtime import ObjectPublication
root,hot=map(Path,sys.argv[1:]);publisher=ObjectPublication('/home/wangly/hdd-store','sirui-wangly/wangly');attempts=[]
for path in sorted((hot/'factor-bank/attempts').iterdir()):
    name=path.name
    guard=Path((root/f'production_{name}_guard.path').read_text().strip())
    outcome=publisher.read_json(root/f'factor-bank/attempts/{name}/result.json')
    failures=outcome.get('failures',[])
    reason=('; '.join(sorted({x['failure_kind'] for x in failures}))+': repaired sources must bind accepted receipts from subsequent attempts') if failures else None
    attempts.append(dict(attempt=name,guard=dict(path=str(guard),sha256=hashlib.sha256(guard.read_bytes()).hexdigest()),repair_reason=reason))
(root/'attempt-spec.json').write_text(json.dumps(dict(attempts=attempts),indent=2)+"\n")
PY
guard acceptance /usr/bin/python3.14 scripts/build_szse_model328_factor_acceptance.py \
    --run-root "$run/factor-bank" --hot-root "$hot/acceptance" --feature-manifest "$run/inputs/feature-manifest.json" \
    --performance-gate "$PERFORMANCE_GATE" --attempt-spec "$run/attempt-spec.json" --collection-manifest "$COLLECTION_MANIFEST" \
    --object-publication-prefix sirui-wangly/wangly --object-publication-mount /home/wangly/hdd-store
phase=seal_publication
guard seal /usr/bin/python3.14 scripts/build_szse_model328_factor_acceptance.py \
    --run-root "$run/factor-bank" --hot-root "$hot/seal" --seal \
    --formal-link "$SIRUI_OUTPUT_ROOT/formal-results/szse-model328-factor-bank-grouped-v1" \
    --object-publication-prefix sirui-wangly/wangly --object-publication-mount /home/wangly/hdd-store
phase=completed
