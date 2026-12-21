#!/usr/bin/env bash
# Compile the streaming Arrow/Parquet extractor in a private task temp directory.
set -euo pipefail
dest=${1:?expected absolute task build directory}
[[ "$dest" = /* ]]
mkdir -p "$dest"
repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)"
sdk="$HOME/src/sirui-cpp-sysroot/usr/include"
arrow="$HOME/src/sirui-cpp-sysroot/arrow-sdk"
g++ -std=c++20 -O2 \
  -I"$arrow/include" -I"$sdk" -I"$sdk/x86_64-linux-gnu" \
  "$repo_root/scripts/absorb/parquet_minute_extract.cpp" \
  -L"$arrow/lib" -Wl,-rpath,"$arrow/lib" -lparquet -larrow \
  -o "$dest/parquet_minute_extract"
"$dest/parquet_minute_extract" --test
