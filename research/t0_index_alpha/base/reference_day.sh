#!/usr/bin/env bash
set -euo pipefail
umask 077
root=/tmp/wangly-t0ia-base
cd "$root/repo"
test "$(id -un)" = wangly
test "$(pwd -P)" = "$root/repo"
test -z "$(git status --porcelain --untracked-files=all)"
test "$(git rev-parse HEAD)" = "$2"
[[ $1 =~ ^(roster|quotes)$ ]]
[[ $3 =~ ^[a-z0-9]+$ ]]
test "$(date -u +%s)" -lt "$(date -u -d '2026-12-26 11:37:00' +%s)"
if [[ $1 = quotes ]]; then [[ $4 =~ ^[a-f0-9]{64}$ ]]; else test "$#" = 3; fi
name="reference-$1-$3"
test ! -e "$root/$name.guard.json" && test ! -e "$root/$name.log" || exit 2
export TMPDIR="$root" PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 OMP_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export PYTHONPATH="$PWD:$PWD/lv2_snapshot_workspace/src:$PWD/因子/algobench/src"
py=$(command -v python)
exec "$py" -B "$HOME/src/sirui-quant-research/scripts/run_guarded.py" --repo-root "$PWD" \
    --name "$name" --cpu-quota 1600% --memory-max 100G --memory-swap-max 0 \
    --manifest-out "$root/$name.guard.json" --log "$root/$name.log" -- \
    timeout -k 4s 160s "$py" -B -u -m research.t0_index_alpha.base.reference "$1" "${4:-}"
