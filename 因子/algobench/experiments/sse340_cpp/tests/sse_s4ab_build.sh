#!/usr/bin/env bash
set -euo pipefail

# Run from the worktree root. BASELINE_ROOT is the source archive of 97b9493b1.
repo=$PWD
scratch=$repo/.local-build/scratch
sse=因子/algobench/experiments/sse340_cpp
calibration=因子/algobench/native/sse_calibration_cpp
mkdir -p "$scratch/tmp"
export TMPDIR="$scratch/tmp" TMP="$scratch/tmp" TEMP="$scratch/tmp"

flags=(-O3 -Wall -Wextra -Werror -fno-fast-math -ffp-contract=off)
common=(
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_FLAGS="${flags[*]}"
    -DCMAKE_CXX_COMPILER_LAUNCHER="${CMAKE_CXX_COMPILER_LAUNCHER:-}"
    -DCMAKE_EXE_LINKER_FLAGS="${LDFLAGS:-}" -DCMAKE_SHARED_LINKER_FLAGS="${LDFLAGS:-}"
    -DARROW_INCLUDE="${ARROW_INCLUDE:?frozen Arrow include directory}"
    -DARROW_LIBRARY="${ARROW_LIBRARY:?frozen Arrow library}"
    -DSIRUI_ARROW_ROOT="${SIRUI_ARROW_ROOT:?frozen Arrow SDK}"
    -DDORIS_ARROW_SDK="$SIRUI_ARROW_ROOT" -DDORIS_STREAM_BUILD_LIVE=OFF
    -DPOCKETFFT_SOURCE="${POCKETFFT_SOURCE:?frozen PocketFFT directory}"
    -DSVML_SOURCE="${SVML_SOURCE:?frozen SVML directory}"
    -DOPENBLAS_LIBRARY="${OPENBLAS_LIBRARY:?frozen ILP64 OpenBLAS library}"
    -DSCIPY_LSAP_SOURCE="${SCIPY_LSAP_SOURCE:?frozen LSAP directory}"
)
configure() { cmake -S "$1" -B "$2" "${common[@]}" "${@:3}"; }
build() { cmake --build "$1" --parallel "${BUILD_JOBS:-4}" "${@:2}"; }

case "${1:-}" in
    baseline)
        configure "${BASELINE_ROOT:?archive of 97b9493b1}/$sse" "$scratch/baseline-build"
        build "$scratch/baseline-build" --target sse340_page_core
        ;;
    current)
        configure "$repo/$sse" "$scratch/sse-build" -DSSE340_BUILD_CONTRACT_FIXTURE=ON \
            -DSSE340_BUILD_DRIVER=ON -DSSE340_STAGE4B_BASELINE_LIBRARY="$scratch/baseline-build/libsse340_page_core.so"
        build "$scratch/sse-build"
        ;;
    calibration)
        configure "$repo/$calibration" "$scratch/cal-build" -DSSE_CALIBRATION_TESTS=ON
        build "$scratch/cal-build" --target sse-calibration sse_calibration_fixture sse_calibration_reference_test \
            stock_structural_scales sirui_guard
        ;;
    harness)
        link_search=(-Wl,-rpath-link,"$(dirname "$ARROW_LIBRARY")" -Wl,-rpath-link,"$(dirname "$OPENBLAS_LIBRARY")")
        if [[ -n ${OPENSSL_ROOT_DIR:-} ]]; then
            link_search+=(-Wl,-rpath-link,"$OPENSSL_ROOT_DIR/lib")
        fi
        "${CXX:-g++}" -std=c++20 "${flags[@]}" "$repo/$sse/tests/sse_s4ab_check.cpp" \
            -L"$scratch/sse-build" "${link_search[@]}" -lsse340_page_core -ldl -pthread -o "$scratch/sse_s4ab_check"
        ;;
    *) echo "usage: $0 baseline|current|calibration|harness" >&2; exit 2 ;;
esac
