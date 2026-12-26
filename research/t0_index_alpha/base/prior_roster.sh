#!/usr/bin/env bash
set -euo pipefail
umask 077
root=/tmp/wenjie-t0ia-base-w14
cd "$root/repo"
test "$(id -un)" = wenjie
test "$(pwd -P)" = "$root/repo"
test "$(realpath -e "$root/capacity")" = "$root/capacity"
test "$(date +%s)" -lt "$(date -d '2026-12-26T19:52:00+0800' +%s)"
test "$(git rev-parse HEAD)" = "$2"
test "$(git -C "$root/capacity" rev-parse HEAD)" = 55b8ce2739e333fd2820f07877f98047f14b30f0
for tree in "$PWD" "$root/capacity"; do
    test -z "$(git -C "$tree" status --porcelain --untracked-files=all)"
done
[[ $3 =~ ^[a-z0-9]+$ ]]
case "$1" in
    build) test "$#" = 3 ;;
    verify) test "$#" = 4 && [[ $4 =~ ^[0-9a-f]{64}$ ]] || exit 2 ;;
    *) exit 2 ;;
esac
job="$root/$1-$3"
mkdir -m 700 "$job"
export TMPDIR="$job" SIRUI_GUARD_RUNTIME_ROOT="$job/runtime" SIRUI_OUTPUT_ROOT="$job"
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export PYTHONPATH="$PWD:$PWD/scripts:$PWD/lv2_snapshot_workspace/src:$PWD/因子/algobench/src:$root/capacity/research/t0_index_alpha"
py=$(command -v python)
args=("$1" "$2")
if [[ "$1" = verify ]]; then args+=("$4"); fi
exec "$py" -B "$HOME/src/sirui-quant-research/scripts/run_guarded.py" --repo-root "$PWD" \
    --name "t0ia-base-w14-$1-$3" --cpu-quota 1600% --memory-max 100G --memory-swap-max 0 \
    --manifest-out "$job/guard.json" --log "$job/probe.log" -- \
    timeout -k 3s 140s "$py" -B -u -m research.t0_index_alpha.base.prior_roster "${args[@]}"
