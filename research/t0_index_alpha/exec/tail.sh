#!/usr/bin/env bash
set -euo pipefail
umask 077
W=/tmp/wenjie-t0ia-exec-w25
test "$(id -un)" = wenjie
test "$(pwd -P)" = "$W/repo"
test "$(git rev-parse HEAD)" = "$2"
test -z "$(git status --porcelain)"
test "$(TZ=Asia/Shanghai date +%Y%m%d%H%M)" -lt 202612270202
export TMPDIR="$W" SIRUI_OUTPUT_ROOT="$W" PYTHONDONTWRITEBYTECODE=1 GIT_NO_LAZY_FETCH=1
v=/tmp/wenjie-sirui-server-environment/$(sha256sum requirements/server-py314.lock |cut -c1-16)
test -s "$v/COMPLETE.json"
source scripts/server-env.sh
test "$(command -v python)" = "$v/venv/bin/python"
test "$SIRUI_DB_NAME" = l2 && test "$SIRUI_DB_LOGIN_PATH" = l2
export PYTHONPATH="$PWD:$PWD/scripts"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
mod=research.t0_index_alpha.exec
stage=$1
if [[ $stage = build ]];then
  python -B -m "$mod.tail_gateway" "$W/pilot_page"
  exit
fi
case "$stage" in
  register|precheck|gate|check|day1|day2|day3|verify|resume) ;;
  *) exit 4 ;;
esac
test ! -e "$W/$stage.guard.json"
if [[ "$stage" = day* ]]; then
  test -s "$W/check.guard.json"
  python -B -c 'import json,sys; assert all(json.load(open(x))["exit_code"]==0 for x in sys.argv[1:])' "$W/check.guard.json" "$W/gate.guard.json"
fi
timeout -k 5 158 python -B scripts/run_guarded.py --name "exec-w25-$stage" --repo-root "$PWD" \
  --memory-max 100G --memory-swap-max 0 --cpu-quota 1600% --poll-interval 0.2 \
  --manifest-out "$W/$stage.guard.json" --log "$W/$stage.log" -- python -B -m "$mod.tail_run" "$@"
if [[ "$stage" = gate ]]; then
  python -B scripts/verify_guard_efficiency.py --guard-json "$W/gate.guard.json" \
    --workers 1 --threads-per-worker 1 --target-wall-seconds 600 --max-memory-gib 85 \
    --memory-scaling resident_linear --gate-memory-units 1 --full-memory-units 4 \
    --gate-train-units 1 --full-train-units 4 --out-json "$W/admission.json"
fi
