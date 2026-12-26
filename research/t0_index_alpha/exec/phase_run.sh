#!/usr/bin/env bash
set -euo pipefail
umask 077
W=/tmp/wangly-t0ia-exec-w24
test "$(id -un)" = wangly
test "$(pwd -P)" = "$W/repo"
test "$(git rev-parse HEAD)" = "$2"
test -z "$(git status --porcelain)"
export TMPDIR="$W" SIRUI_OUTPUT_ROOT="$W" PYTHONDONTWRITEBYTECODE=1 GIT_NO_LAZY_FETCH=1
v=/tmp/wangly-sirui-server-environment/$(sha256sum requirements/server-py314.lock |cut -c1-16)
test -s "$v/COMPLETE.json"
source scripts/server-env.sh
test "$(command -v python)" = "$v/venv/bin/python"
export PYTHONPATH="$PWD:$PWD/scripts"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
mod=research.t0_index_alpha.exec
stage=$1
case "$stage" in
  stage)
    python -B -m "$mod.phase_build" "$W/project"
    python -B -m "$mod.phase_run" "$@"
    exit ;;
  gate) test "$#" -eq 3 ;;
  verify|resume)
    test "$#" -eq 4
    python -B -c 'import json,sys;sys.exit(json.load(open(sys.argv[1]))["passed"] is not True)' "$W/admission.json" ;;
  *) exit 4 ;;
esac
test ! -e "$W/$stage.guard.json"
timeout -k 5 150 python -B scripts/run_guarded.py --name "exec-w24-$stage" --repo-root "$PWD" \
  --memory-max 100G --memory-swap-max 0 --cpu-quota 1600% --poll-interval 0.2 \
  --manifest-out "$W/$stage.guard.json" --log "$W/$stage.log" -- python -B -m "$mod.phase_run" "$@"
if [[ "$stage" = gate ]]; then
  python -B scripts/verify_guard_efficiency.py --guard-json "$W/gate.guard.json" \
    --workers 1 --threads-per-worker 1 --target-wall-seconds 120 --max-memory-gib 85 \
    --memory-scaling resident_linear --gate-memory-units 4 --full-memory-units 4 \
    --gate-train-units 4 --full-train-units 4 --out-json "$W/admission.json"
fi
