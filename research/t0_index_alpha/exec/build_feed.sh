#!/usr/bin/env bash
set -euo pipefail
out=${1:?build directory}
src=research/t0_index_alpha/exec
bash "$src/build_assumed.sh" "$out"
flags=(-std=c++20 -O2 -pthread -Ilv2_snapshot_workspace/native -Wall -Wextra)
g++ "${flags[@]}" "$src/account_feed.cpp" "$out"/{doris_research_page,doris_select,code_page_groups}.cpp.o -l:libcrypto.so.3 -o "$out/account_feed"
g++ "${flags[@]}" -DACCOUNT_FIXTURE "$src/account_feed.cpp" -l:libcrypto.so.3 -o "$out/feed_fixture"
