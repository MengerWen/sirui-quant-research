#!/bin/sh
set -eu
ulimit -c 0

build=.local-build/scratch
deps=${S4A_FROZEN_DEPS:-.local-build/keep/frozen-deps}
src=因子/algobench/experiments/szse344_cpp
native=因子/algobench/native
mkdir -p "$build/tmp" "$build/common"
export TMPDIR="$PWD/$build/tmp" TMP="$PWD/$build/tmp" TEMP="$PWD/$build/tmp"
export LC_ALL=C.UTF-8

flags="-O3 -std=c++20 -fno-fast-math -ffp-contract=off -Wall -Wextra -Werror -pthread"
dso_flags="-fPIC -ffunction-sections -fdata-sections -fvisibility=hidden -fvisibility-inlines-hidden"
macros="-DSZSE344_OPENING_CANDIDATES -DSZSE344_F40_MATCHING -DSZSE344_DEPTH_SVML -DSZSE344_OPENING_PHASE"

compile() {
    g++ $flags $dso_flags $macros -I"$src" -isystem "$deps/scipy-lsap" "$@"
}

case "$1" in
    common)
        for unit in opening_replay opening_impacts opening_f40 opening_f40_matching opening_aggressive \
                opening_cancel_lifecycle opening_chains opening_response_templates opening_scored_orders; do
            compile -c "$src/$unit.cpp" -o "$build/common/$unit.o"
        done
        compile -c "$native/pair_svml_math.cpp" -o "$build/common/pair_svml_math.o"
        compile -c "$deps/scipy-lsap/rectangular_lsap.cpp" -o "$build/common/rectangular_lsap.o"
        for assembly in "$deps"/numpy-svml/linux/avx512/*.s; do
            gcc -c "$assembly" -o "$build/common/${assembly##*/}.o"
        done
        ;;
    baseline|baseline-audit|baseline-hotfix-audit|current|current-*)
        file="$src/opening_candidates.cpp"
        case "$1" in baseline*) file="$build/baseline.cpp" ;; esac
        case "$1" in
            *-audit)
                marker='    if (!graph.count) return {};'
                awk -v marker="$marker" -v version="$1" '
                    { sub(/\r$/, "") }
                    $0 == marker { print "    s4a::capture_graph(factor, graph);"; ++hits }
                    version == "baseline-hotfix-audit" && /const auto release_batch_bytes =/ {
                        print "if (trace) std::osyncstream(std::clog) << \"S4A_BASELINE_CHUNK \""
                        print "    << chunk.side << \" \" << chunk.work << \" \" << replacement_batch << std::endl;"
                        ++baseline_hits
                    }
                    { print }
                    END { if (hits != 1 || (version == "baseline-hotfix-audit" && baseline_hits != 1)) exit 1 }
                ' "$file" > "$build/$1.cpp"
                compile -include "$src/tests/s4a_edge_capture.hpp" -c "$build/$1.cpp" -o "$build/$1.o"
                ;;
            *)
                compile -c "$file" -o "$build/$1.o"
                ;;
        esac
        ;;
    harness)
        compile -c "$src/tests/s4a_replacement_outer_runner.cpp" -o "$build/runner.o"
        g++ $flags "$src/tests/s4a_replacement_outer_check.cpp" -ldl -o "$build/s4a_check"
        ;;
    link)
        version="$2"
        g++ -shared -pthread -Wl,-z,defs,-Bsymbolic,--gc-sections "$build/runner.o" "$build/$version.o" \
            "$build"/common/*.o -o "$build/$version.so"
        ;;
    *) exit 2 ;;
esac
