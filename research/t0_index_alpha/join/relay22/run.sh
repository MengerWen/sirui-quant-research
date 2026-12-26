#!/usr/bin/env bash
# Run in a temporary, independent checkout with the matching cold Git objects.
set -euo pipefail
umask 077
W=/tmp/wenjie-t0ia-join-w22
rev=$1
stage=$2
shift 2
R=$W/$rev
test "$(id -un)" = wenjie && test "$(pwd -P)" = "$W/repo" || exit 10
test "$(git rev-parse HEAD)" = "$rev"
test -z "$(git status --porcelain)"
test "$(sha256sum "$W/plan.json" | cut -c1-64)" = 66bf490bb3a10c34ada039abfa3b9cce3a8f468182a7902f91c3f5b767885461
test "$(df -PB1 "$W"|awk 'NR==2{print $4}')" -ge 1073741824
mkdir -p "$R"
export PYTHONDONTWRITEBYTECODE=1 GIT_NO_LAZY_FETCH=1
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export SIRUI_OUTPUT_ROOT="$W" TMPDIR="$W"
v=/tmp/wenjie-sirui-server-environment/$(sha256sum requirements/server-py314.lock|cut -c1-16)
test -s "$v/COMPLETE.json" && test -x "$v/venv/bin/python" || exit 11
source scripts/server-env.sh
test "$(command -v python)" = "$v/venv/bin/python"
export PYTHONPATH="$PWD:$PWD/scripts"
case "$stage" in
    gate) args=(gate);;
    check) args=(gate);;
    audit|resume) args=("$stage" "$@");;
    *) exit 12;;
esac
if [[ $stage != gate ]]; then
    test "$(sha256sum "$R/gate.json" |cut -c1-64)" = "$1"
    python -I -B -c 'import sys,json;sys.exit(json.load(open(sys.argv[1]))["passed"] is not True)' "$R/gate.admission.json"
fi
if [[ $stage == audit || $stage == resume ]]; then
    test "$(sha256sum "$R/check.pass" |cut -c1-64)" = "$(printf %s "$1"|sha256sum|cut -c1-64)"
fi
test ! -e "$R/$stage.guard.json"
timeout -k 8 130 python -B scripts/run_guarded.py --name "join-w22-$stage" --repo-root "$PWD" \
    --memory-max 100G --memory-swap-max 0 --cpu-quota 1600% --poll-interval 0.2 \
    --manifest-out "$R/$stage.guard.json" --log "$R/$stage.log" -- \
    env GIT_DIR="$W/dist.git" GIT_ALTERNATE_OBJECT_DIRECTORIES="$W/repo/.git/objects" \
    python -B -P research/t0_index_alpha/join/relay22/launch.py "${args[@]}"
if [[ $stage == gate ]]; then
    python -B scripts/verify_guard_efficiency.py --guard-json "$R/gate.guard.json" \
        --workers 1 --threads-per-worker 1 --target-wall-seconds 125 --max-memory-gib 85 \
        --memory-scaling resident_linear --gate-memory-units 273 --full-memory-units 5944 \
        --gate-train-units 273 --full-train-units 5944 --out-json "$R/gate.admission.json"
fi
python -I -B - "$R/$stage.guard.json" "$W" <<'PY'
import json,sys,subprocess
x=json.load(open(sys.argv[1]))
size=int(subprocess.check_output(["du","-sb",sys.argv[2]]).split()[0])
if not (x["exit_code"]==0 and len(x["lock_paths"])==2 and x["resource_usage"]["swap_peak_bytes"]==0
        and x["scope_memory_peak_bytes"]+size<=85*1024**3):
    sys.exit(13)
PY
if [[ $stage == check ]]; then
    printf %s "$1" >"$R/check.pass"
fi
