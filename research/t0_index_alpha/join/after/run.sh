#!/usr/bin/env bash
# Called in the independent deployment, with the existing attested Python environment.
set -euo pipefail
umask 077
W=/tmp/wangly-t0ia-join-w20
J=research/t0_index_alpha/join/after
test "$(pwd -P)" = "$W/repo"
test "$(id -un)" = wangly
test "$(git rev-parse HEAD)" = "$1"
test -z "$(git status --porcelain)"
test "$(sha256sum "$W/reconcile.json" | cut -d' ' -f1)" = "$2"
export PYTHONDONTWRITEBYTECODE=1 GIT_NO_LAZY_FETCH=1
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export SIRUI_OUTPUT_ROOT="$W" TMPDIR="$W"
v=/tmp/wangly-sirui-server-environment/$(sha256sum requirements/server-py314.lock|cut -c1-16)
test -s "$v/COMPLETE.json" && test -x "$v/venv/bin/python" || exit 11
source scripts/server-env.sh
test "$(command -v python)" = "$v/venv/bin/python"
export PYTHONPATH="$PWD:$PWD/scripts"
phase=$3
case "$phase" in
    gate) args=(gate) ;;
    verify|resume)
        test "$(sha256sum "$W/reconcile-gate.guard.json"|cut -d' ' -f1)" = "$5"
        python -B -c 'import json,sys;sys.exit(json.load(open(sys.argv[1]))["passed"] is not True)' "$W/admission.json"
        args=(verify --gate-sha "$4") ;;
    *) exit 10 ;;
esac
test ! -e "$W/reconcile-$phase.guard.json"
timeout -k 8 150 python -B scripts/run_guarded.py --name "join-w20-$phase" --repo-root "$PWD" \
    --memory-max 100G --memory-swap-max 0 --cpu-quota 1600% --poll-interval 0.2 \
    --manifest-out "$W/reconcile-$phase.guard.json" --log "$W/reconcile-$phase.log" -- \
    python -B "$J/launch.py" "${args[@]}" --pin "$2"
if [[ "$phase" = gate ]]; then
    python -B scripts/verify_guard_efficiency.py --guard-json "$W/reconcile-gate.guard.json" \
        --workers 1 --threads-per-worker 1 --target-wall-seconds 120 --max-memory-gib 85 \
        --memory-scaling resident_linear --gate-memory-units 4 --full-memory-units 4 \
        --gate-train-units 4 --full-train-units 4 --out-json "$W/admission.json"
fi
