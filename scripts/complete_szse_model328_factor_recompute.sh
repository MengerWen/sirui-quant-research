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
: "${REFERENCE_SAMPLE:?REFERENCE_SAMPLE is required}"
: "${COLLECTION_MANIFEST:?COLLECTION_MANIFEST is required}"
[[ $(id -un) == wangly && "$RUN_ID" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]
[[ $(git rev-parse HEAD) == "$EXPECTED_REVISION" && $(git branch --show-current) == main ]]
[[ -z $(git status --porcelain=v1 --untracked-files=all) ]]
export BENCHMARK_DATES="$PREPARATION_ROOT/benchmark_dates.json" PERFORMANCE_POLICY=record_only
export SIRUI_MEM_QUOTA_GIB=100
run="$SIRUI_OUTPUT_ROOT/published/szse-model328-factor-bank/$RUN_ID"
hot="/tmp/wangly-szse-model328-$RUN_ID"
scratch="$SIRUI_SCRATCH_ROOT/szse-model328-factor-bank/$RUN_ID"
[[ ! -e "$run" && ! -e "$hot" && ! -e "$scratch" ]]
mkdir -p "$run" "$hot/control"
cp -- "$repo/scripts/complete_szse_model328_factor_recompute.sh" "$run/complete-launcher.sh"
export SIRUI_GUARD_RUNTIME_ROOT="$hot/control/guard-runtime"
export PYTHONPATH="$repo/因子/algobench/src:$repo/lv2_snapshot_workspace/src:$repo/因子/lowlat/src:$repo/scripts:$RUNTIME_CACHE_ROOT/site-packages"
export NUMBA_CACHE_DIR="$RUNTIME_CACHE_ROOT/business-numba" PYTHONPYCACHEPREFIX="$RUNTIME_CACHE_ROOT/business-pycache"
phase=preflight
finish() {
    local code=$?
    printf '{"exit_code":%s,"phase":"%s","revision":"%s","run_id":"%s"}\n' \
        "$code" "$phase" "$EXPECTED_REVISION" "$RUN_ID" > "$run/launcher_exit.json"
}
trap finish EXIT
guard() {
    local label=$1
    shift
    flock -n "/tmp/sirui-heavy-task-$(id -u).lock" /usr/bin/python3.14 scripts/run_guarded.py \
        --name "model328-$label" --memory-max 100G --cpu-quota 1600% --lock-name heavy_task \
        --trading-window freeze --watchdog-timeout 600 --watchdog-check-interval 30 \
        --watchdog-path "$hot" --watchdog-cpu-progress \
        --manifest-out "$run/$label-guard.path" --log "$run/$label.log" -- "$@"
}
export ATTEMPT=preflight-r01
bash scripts/run_szse_model328_factor_recompute.sh preflight
input="$run/inputs"
manifest="$input/feature-manifest.json"
qual="$run/qualification/factor-bank"
phase=qualification
guard qualification /usr/bin/python3.14 scripts/run_szse_model328_factor_benchmark.py \
    --feature-manifest "$manifest" --input-preflight "$input/input-preflight.json" \
    --benchmark-dates "$BENCHMARK_DATES" --resource-config 因子/algobench/configs/szse_model328_resources_v1.json \
    --output-root "$qual" --scratch-root "$scratch/qualification" --hot-root "$hot/qualification" \
    --expected-revision "$EXPECTED_REVISION" --attempt qualification-r01 --date 2026-04-22 --role optimized \
    --performance-policy record_only --object-publication-prefix sirui-wangly/wangly --object-publication-mount /home/wangly/hdd-store
phase=equivalence_gate
guard equivalence /bin/bash -c '
set -euo pipefail
root=$1; qualification=$2; manifest=$3; reference=$4
/usr/bin/python3.14 scripts/build_szse_model328_performance_gate.py sample \
    --run-root "$qualification" --guard-manifest "$(cat "$root/qualification-guard.path")" \
    --feature-manifest "$manifest" --output "$root/qualification/complete-process-sample.json" \
    --object-publication-prefix sirui-wangly/wangly --object-publication-mount /home/wangly/hdd-store
/usr/bin/python3.14 - "$root" "$reference" <<"PY"
import json,sys
from pathlib import Path
from algobench.prescreen_runtime import ObjectPublication
root,reference=Path(sys.argv[1]),Path(sys.argv[2])
publisher=ObjectPublication("/home/wangly/hdd-store","sirui-wangly/wangly")
def bound(path):
    return dict(path=str(path),sha256=publisher.readback_sha256(path),object_publication=dict(mount_root=publisher.mount_root,prefix=publisher.prefix,executable=publisher.executable))
spec=dict(sample=bound(root/"qualification/complete-process-sample.json"),reference_sample=bound(reference))
(root/"gate-evidence.json").write_text(json.dumps(spec,indent=2)+"\n")
PY
/usr/bin/python3.14 scripts/build_szse_model328_performance_gate.py gate --evidence-spec "$root/gate-evidence.json" \
    --identity "$qualification/run_identity.json" --output "$root/performance_gate.json" --comparison-output "$root/performance_comparison.json"
' model328-gate "$run" "$qual" "$manifest" "$REFERENCE_SAMPLE"
export PERFORMANCE_GATE="$run/performance_gate.json"
phase=production
for ATTEMPT in production-r01 production-r02; do
    export ATTEMPT
    if bash scripts/run_szse_model328_factor_recompute.sh production; then break; fi
    [[ "$ATTEMPT" == production-r01 ]]
    /usr/bin/python3.14 - "$run/factor-bank/attempts/$ATTEMPT/result.json" <<'PY'
import json,sys
from pathlib import Path
result=json.loads(Path(sys.argv[1]).read_text())
assert not result["stopped"] and result["failures"]
assert all(x["failure_kind"]=="date_local" for x in result["failures"])
PY
done
phase=final_acceptance
/usr/bin/python3.14 - "$run" <<'PY'
import hashlib,json,sys
from pathlib import Path
root=Path(sys.argv[1]);attempts=[]
for path in sorted((root/"factor-bank/attempts").iterdir()):
    name=path.name
    guard=Path((root/f"production_{name}_guard.path").read_text().strip())
    attempts.append(dict(attempt=name,guard=dict(path=str(guard),sha256=hashlib.sha256(guard.read_bytes()).hexdigest()),
        repair_reason="date-local source replaced by a verified accepted source" if name=="production-r01" and (root/"production_production-r02_guard.path").exists() else None))
(root/"attempt-spec.json").write_text(json.dumps(dict(attempts=attempts),indent=2)+"\n")
PY
guard acceptance /usr/bin/python3.14 scripts/build_szse_model328_factor_acceptance.py \
    --run-root "$run/factor-bank" --hot-root "$hot/acceptance" --feature-manifest "$manifest" \
    --performance-gate "$PERFORMANCE_GATE" --attempt-spec "$run/attempt-spec.json" --collection-manifest "$COLLECTION_MANIFEST" \
    --object-publication-prefix sirui-wangly/wangly --object-publication-mount /home/wangly/hdd-store
phase=seal_publication
guard seal /usr/bin/python3.14 scripts/build_szse_model328_factor_acceptance.py \
    --run-root "$run/factor-bank" --hot-root "$hot/seal" --seal \
    --formal-link "$SIRUI_OUTPUT_ROOT/formal-results/szse-model328-factor-bank-grouped-v1" \
    --object-publication-prefix sirui-wangly/wangly --object-publication-mount /home/wangly/hdd-store
phase=completed
