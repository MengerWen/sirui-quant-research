#!/usr/bin/env bash
set -euo pipefail
out=${1:?build directory}
mkdir -p "$out"
src=research/t0_index_alpha/exec
native=lv2_snapshot_workspace/native
flags=(-std=c++20 -O2 -pthread -I"$native" -Wall -Wextra)
pids=()
for f in "$native"/{doris_research_page,doris_select,code_page_groups}.cpp "$src/assumed.cpp"; do
    g++ "${flags[@]}" -c "$f" -o "$out/$(basename "$f").o" &
    pids+=("$!")
done
g++ "${flags[@]}" -DASSUMED_SYNTHETIC "$src/assumed.cpp" -l:libcrypto.so.3 -o "$out/assumed_fixture"
for pid in "${pids[@]}"; do wait "$pid"; done
g++ -pthread "$out"/{assumed,doris_research_page,doris_select,code_page_groups}.cpp.o -l:libcrypto.so.3 -o "$out/assumed"
g++ "${flags[@]}" "$src/test_assumed.cpp" -l:libcrypto.so.3 -o "$out/test_assumed"
"$out/test_assumed"
