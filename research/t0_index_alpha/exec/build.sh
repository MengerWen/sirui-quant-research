#!/usr/bin/env bash
set -euo pipefail
out=${1:?build directory}
mkdir -p "$out"
src=research/t0_index_alpha/exec
native=lv2_snapshot_workspace/native
flags=(-O2 -std=c++20 -pthread -I"$native" -Wall -Wextra)
pids=()
for f in "$native"/{doris_research_page,doris_select,code_page_groups}.cpp "$src/main.cpp"; do
    g++ "${flags[@]}" -c "$f" -o "$out/$(basename "$f").o" &
    pids+=("$!")
done
for pid in "${pids[@]}"; do wait "$pid"; done
g++ -pthread "$out"/{main,doris_research_page,doris_select,code_page_groups}.cpp.o -l:libcrypto.so.3 -o "$out/replay"
g++ "${flags[@]}" "$src/test.cpp" -l:libcrypto.so.3 -o "$out/test"
"$out/test"
