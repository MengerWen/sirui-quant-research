#!/bin/bash
set -euo pipefail
root=/tmp/wangly-t0ia-model-w26
repo=/tmp/wangly-t0ia-model-w25/exec-src
test "$TMPDIR" = "$root"
test ! -e "$root/prior_page"
test "$(git -C "$repo" rev-parse HEAD)" = b70d3966419b0d2cc2e10767ee3c52f6fbd443b8
test -z "$(git -C "$repo" status --porcelain --untracked-files=all)"
src="$repo/research/t0_index_alpha/exec"
n="$repo/lv2_snapshot_workspace/native"
test "$(sha256sum "$src/relay_page.cpp" | cut -d' ' -f1)" = 62d3bf4892257131594aa462e65ef4e5b0e511239ea76edcd0e35cc8ae39f5a4
g++ -std=c++20 -O1 -pthread -I"$n" -Dmain=relay_entry -c "$src/relay_page.cpp" -o "$root/relay.o"
g++ -std=c++20 -O1 -pthread -I"$n" "$n"/{doris_research_page,doris_select,code_page_groups}.cpp \
    "$root/relay.o" research/t0_index_alpha/model/prior_page.cpp -Wl,--wrap=bounded_page_read -o "$root/prior_page"
sha256sum "$root/prior_page"
