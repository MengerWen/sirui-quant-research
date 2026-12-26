#!/usr/bin/env bash
set -euo pipefail
root=/tmp/wangly-t0ia-base
test "$PWD" = "$root/repo"
test "$(id -un)" = wangly
test -z "$(git status --porcelain --untracked-files=all)"
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 OMP_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export TMPDIR="$root"
out="$root/$1"
[[ $1 =~ ^gate[0-9]+$ ]]
mkdir "$out"
time bash research/t0_index_alpha/base/build.sh "$out/ready"
time "$2" -B -m research.t0_index_alpha.base.gate "$out"
