#!/bin/sh
set -eu
ulimit -c 0
export LC_ALL=C.UTF-8 GIT_NO_LAZY_FETCH=1 GIT_NO_REPLACE_OBJECTS=1

src=因子/algobench/experiments/szse344_cpp
native=因子/algobench/native
deps=.local-build/keep/frozen-deps
build=.local-build/scratch/s4d
baseline=d3c98f6f0
mkdir -p "$build/common" "$build/tmp" "$build/baseline"
export TMPDIR="$PWD/$build/tmp"

flags='-O3 -std=c++20 -fno-fast-math -ffp-contract=off -Wall -Wextra -Werror -pthread'
formal='-DSZSE344_DEPTH_SVML -DSZSE344_F40_MATCHING -DSZSE344_OPENING_PHASE -DSZSE344_NATIVE_SCORING -DSZSE344_OPENING_CANDIDATES'
compile() {
    g++ $flags $formal -fPIC -ffunction-sections -fdata-sections -fvisibility=hidden \
        -fvisibility-inlines-hidden -I"$source" -I"$src" -isystem "$deps/scipy-lsap" "$@"
}

case "${1:-}" in
    common)
        source=$src
        for unit in opening_replay opening_impacts opening_f40 opening_f40_matching opening_aggressive \
                opening_cancel_lifecycle opening_chains opening_window_states opening_depth; do
            compile -c "$src/$unit.cpp" -o "$build/common/$unit.o"
        done
        compile -c "$native/pair_svml_math.cpp" -o "$build/common/pair_svml_math.o"
        compile -c "$deps/scipy-lsap/rectangular_lsap.cpp" -o "$build/common/rectangular_lsap.o"
        compile -c "$src/tests/s4d_fixture_dot.cpp" -o "$build/common/s4d_fixture_dot.o"
        for assembly in "$deps"/numpy-svml/linux/avx512/*.s; do
            gcc -c "$assembly" -o "$build/common/${assembly##*/}.o"
        done
        ;;
    baseline|current|round1)
        version=$1
        mkdir -p "$build/$version"
        case "$version" in
            baseline)
                source=$build/baseline
                cp "$src"/*.hpp "$source/"
                if command -v git.exe >/dev/null 2>&1; then git_command=git.exe; else git_command=git; fi
                for file in opening_candidates.cpp opening_candidates.hpp opening_scored_orders.cpp \
                        opening_response_templates.cpp opening_response_templates.hpp; do
                    "$git_command" show "$baseline:$src/$file" > "$source/$file"
                done
                ;;
            current) source=$src ;;
            round1) source=$build/round1 ;;
        esac
        for unit in opening_scored_orders opening_response_templates; do
            compile -c "$source/$unit.cpp" -o "$build/$version/$unit.o"
        done
        ;;
    snapshot)
        mkdir -p "$build/round1"
        cp "$src"/*.hpp "$src/opening_candidates.cpp" "$src/opening_scored_orders.cpp" \
            "$src/opening_response_templates.cpp" "$build/round1/"
        ;;
    link)
        version=$2
        case "$version" in
            current) source=$src ;;
            baseline|round1) source=$build/$version ;;
            *) exit 2 ;;
        esac
        case "$version" in
            baseline) current= ;;
            *) current=-DS4D_CURRENT ;;
        esac
        compile $current -c "$src/tests/s4d_graph.cpp" -o "$build/$version/opening_candidates.o"
        sh "$0" runner "$version"
        ;;
    runner)
        version=$2
        case "$version" in
            current) source=$src ;;
            baseline|round1) source=$build/$version ;;
            *) exit 2 ;;
        esac
        case "$version" in baseline) current= ;; *) current=-DS4D_CURRENT ;; esac
        compile $current -c "$src/tests/s4d_runner.cpp" -o "$build/$version/runner.o"
        sh "$0" relink "$version"
        ;;
    strict-current)
        source=$src
        compile -c "$src/opening_candidates.cpp" -o "$build/tmp/strict-opening_candidates.o"
        ;;
    relink)
        version=$2
        # The small offline frozen bundle contains SVML and LSAP. Use the
        # same test dot in both arms unless an offline frozen BLAS is supplied.
        dot=${S4D_FROZEN_BLAS:-$build/common/s4d_fixture_dot.o}
        set --
        if [ -n "${S4D_FROZEN_BLAS:-}" ]; then set -- "-Wl,-rpath,$(dirname "$dot")"; fi
        g++ -shared -pthread -Wl,-z,defs,-Bsymbolic,--gc-sections "$build/$version"/*.o \
            "$build/common"/opening_*.o "$build/common"/pair_svml_math.o "$build/common"/rectangular_lsap.o \
            "$build/common"/*.s.o "$dot" "$@" -o "$build/$version.so"
        ;;
    check)
        g++ $flags "$src/tests/s4d_check.cpp" -ldl -o "$build/s4d_check"
        ;;
    dependencies)
        for binary in "$build/s4d_check" "$build"/*.so; do
            ldd "$binary"
            readelf -d "$binary"
            if ldd "$binary" | grep -E 'libpython|not found'; then exit 1; fi
            if readelf -d "$binary" | grep libpython; then exit 1; fi
        done
        ;;
    *) exit 2 ;;
esac
