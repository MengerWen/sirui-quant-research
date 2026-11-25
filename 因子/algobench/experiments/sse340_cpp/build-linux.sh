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
    -DSSE340_WINDOWS_CONTRACT_ONLY=OFF +    -DSSE340_BUILD_CONTRACT_FIXTURE="${SSE340_BUILD_CONTRACT_FIXTURE:-OFF}"
cmake --build "$1" --parallel "${SSE340_BUILD_JOBS:-4}"
for binary in "$1/libsse340_page_core.so" "$1/sse340_page_probe"; do
    deps=$(ldd "$binary")
    printf '%s\n%s\n' "$binary" "$deps"
    if [[ $deps == *libpython* || $deps == *"not found"* ]]; then
        echo "Unexpected dependency in $binary" >&2
        exit 1
    fi
done
