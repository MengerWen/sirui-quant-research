#!/usr/bin/env bash
# Run under the account guard from the repository root with a private build directory.
set -euo pipefail
dest=${1:?expected an empty absolute task build directory}
[[ "$dest" = /* && ! -e "$dest" ]]
mkdir "$dest"
sdk="$HOME/src/sirui-cpp-sysroot/usr/include"
native=lv2_snapshot_workspace/native
arrow="$HOME/src/sirui-cpp-sysroot/arrow-sdk"
flags=(-std=c++20 -O2 -pthread -I"$arrow/include" -I"$sdk" -I"$sdk/x86_64-linux-gnu")
pids=()
for src in doris_select doris_research_page code_page_groups opening_intent/main; do
    g++ "${flags[@]}" -c "$native/$src.cpp" -o "$dest/${src##*/}.o" &
    pids+=("$!")
done
failure=0
for pid in "${pids[@]}"; do wait "$pid" || failure=1; done
(( failure == 0 ))
g++ -pthread "$dest"/*.o -l:libcrypto.so.3 -L"$arrow/lib" -Wl,-rpath,"$arrow/lib" -lparquet -larrow -o "$dest/probe"
"$dest/probe" --test
if "$dest/probe" 2099-01-01; then exit 1; fi
