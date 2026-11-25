#!/bin/bash
set -euo pipefail
ulimit -c 0

if [[ $# != 3 ]]; then
    printf 'Usage: %s CURRENT_SO FROZEN_5026a21df_SO exact|bench\n' "$0" >&2
    exit 2
fi
current=$(realpath -e "$1")
baseline=$(realpath -e "$2")
src=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
root=$(cd -- "$src/../../../.." && pwd -P)
scratch="$root/.local-build/scratch"
mkdir -p "$scratch/tmp"
export TMPDIR="$scratch/tmp" TMP="$scratch/tmp" TEMP="$scratch/tmp"

test="$scratch/sse_s4c_f40_check"
"${CXX:-g++}" -O3 -std=c++20 -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off -pthread \
    -I"$src" "$src/tests/sse_s4c_f40_check.cpp" "$current" \
    -Wl,-rpath,"$(dirname -- "$current")" -ldl -o "$test"

for elf in "$current" "$baseline" "$test"; do
    dependencies=$(ldd "$elf")
    printf '%s\n%s\n' "$elf" "$dependencies"
    if [[ $dependencies =~ libpython|not\ found ]]; then exit 1; fi
done

exec /usr/bin/env -i PATH=/nonexistent "LD_LIBRARY_PATH=${LD_LIBRARY_PATH:-}" OPENBLAS_NUM_THREADS=1 \
    "TMPDIR=$TMPDIR" "TMP=$TMP" "TEMP=$TEMP" "$test" "$baseline" "$3"
