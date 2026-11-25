#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: bash build-linux.sh BUILD_DIR" >&2
    exit 2
fi

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
cmake -S "$source_dir" -B "$1" -DCMAKE_BUILD_TYPE=Release \
    -DARROW_INCLUDE="${ARROW_INCLUDE:?Arrow C++ headers}" \
    -DARROW_LIBRARY="${ARROW_LIBRARY:?Arrow C++ shared library}" \
    -DPOCKETFFT_SOURCE="${POCKETFFT_SOURCE:?frozen PocketFFT source}" \
    -DSVML_SOURCE="${SVML_SOURCE:?frozen SVML source}" \
    -DOPENBLAS_LIBRARY="${OPENBLAS_LIBRARY:?frozen ILP64 OpenBLAS shared library}" \
    -DSCIPY_LSAP_SOURCE="${SCIPY_LSAP_SOURCE:?frozen SciPy LSAP source}" \
    -DSSE340_WINDOWS_CONTRACT_ONLY=OFF \
    -DSSE340_BUILD_DRIVER="${SSE340_BUILD_DRIVER:-OFF}" \
    -DSSE340_BUILD_CONTRACT_FIXTURE="${SSE340_BUILD_CONTRACT_FIXTURE:-OFF}" \
    -DSIRUI_ARROW_ROOT="${SIRUI_ARROW_ROOT:-}" \
    -DDORIS_STREAM_BUILD_LIVE="${DORIS_STREAM_BUILD_LIVE:-ON}"
cmake --build "$1" --parallel "${SSE340_BUILD_JOBS:-4}"
bins=("$1/libsse340_page_core.so" "$1/sse340_page_probe")
if [[ ${SSE340_BUILD_DRIVER:-OFF} == ON ]]; then
    bins+=("$1/sse340_driver" "$1/publication/merge_factor_panels"
        "$1/publication/sirui_object_publish" "$1/doris/doris-stream" "$1/guard/sirui_guard")
    if [[ ${DORIS_STREAM_BUILD_LIVE:-ON} == ON ]]; then
        bins+=("$1/doris/doris_stream_mysql")
    fi
fi
for binary in "${bins[@]}"; do
    deps=$(ldd "$binary")
    printf '%s\n%s\n' "$binary" "$deps"
    if [[ $deps == *libpython* || $deps == *"not found"* ]]; then
        echo "Unexpected dependency in $binary" >&2
        exit 1
    fi
done
