#!/bin/sh
set -eu
ulimit -c 0
src=因子/algobench/experiments/szse344_cpp
native=因子/algobench/native
build=.local-build/scratch
deps=.local-build/keep/frozen-deps
baseline=$build/baseline
mkdir -p "$build/tmp"
export TMPDIR="$PWD/$build/tmp" TMP="$PWD/$build/tmp" TEMP="$PWD/$build/tmp"
flags='-O3 -std=c++20 -fno-fast-math -ffp-contract=off -Wall -Wextra -Werror -pthread'
formal='-DSZSE344_OPENING_CANDIDATES -DSZSE344_F40_MATCHING -DSZSE344_DEPTH_SVML -DSZSE344_OPENING_PHASE'

compile() {
    g++ $flags $formal -I"$src" -I"$native" -isystem "$deps/scipy-lsap" "$@"
}

if [ "${1:-}" != "--current-only" ]; then
    compile -Df40_assignment=s4c_baseline_assignment -c "$baseline/$native/pair_engine.cpp" -o "$build/old-pair.o"
    opening_names='opening_f40_episodes visit_f40_positions visit_f40_positions_parallel visit_f40_candidates
        match_f40_opening match_ranked_positive_graph score_f40_opening f40_assignment'
    rename=''
    for name in $opening_names; do
        rename="$rename -D$name=s4c_baseline_$name"
    done
    for unit in opening_f40 opening_f40_matching; do
        compile $rename -c "$baseline/$src/$unit.cpp" -o "$build/old-$unit.o"
    done
    nm -g --defined-only --format=posix "$build/old-pair.o" |
        awk '$2 == "T" && $1 !~ /^_Z/ {print $1, "s4c_baseline_" $1}' > "$build/symbols.txt"
    for unit in pair opening_f40 opening_f40_matching; do
        objcopy --redefine-syms="$build/symbols.txt" "$build/old-$unit.o"
    done
    compile -c "$src/opening_replay.cpp" -o "$build/replay.o"
    compile -c "$native/pair_svml_math.cpp" -o "$build/svml.o"
    compile -c "$deps/scipy-lsap/rectangular_lsap.cpp" -o "$build/lsap.o"
    for unit in "$deps"/numpy-svml/linux/avx512/*.s; do
        gcc -c "$unit" -o "$build/${unit##*/}.o"
    done
fi

for unit in "$native/pair_engine.cpp" "$src/opening_f40.cpp" "$src/opening_f40_matching.cpp"; do
    compile -c "$unit" -o "$build/${unit##*/}.o"
done
compile "$src/tests/s4c_f40_check.cpp" "$build"/*.cpp.o "$build"/old-*.o \
    "$build"/replay.o "$build"/svml.o "$build"/lsap.o "$build"/*.s.o -o "$build/s4c_check"
printf '%s\n' '严格编译与链接通过'
ldd "$build/s4c_check"
readelf -d "$build/s4c_check"
if ldd "$build/s4c_check" | grep -E 'libpython|not found'; then exit 1; fi
if readelf -d "$build/s4c_check" | grep libpython; then exit 1; fi
