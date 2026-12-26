#!/bin/bash
# Offline synthetic harness. Use a fresh scratch directory under the exec tree.
set -euo pipefail
out=.local-output/t0ia-exec/w23/tmp
root="$PWD/$out"
export TMPDIR="$root"
repo="$root/archive"
src="$repo/research/t0_index_alpha/exec"
n="$repo/lv2_snapshot_workspace/native"
build="$repo/research/t0_index_alpha/model/build_depth.sh"
check() { echo "$1  $2" | sha256sum -c -; }
check d0136c7920eaf84c918a58db0da53f3b4e048c0e8fa19c445c967a73f2b46e6e "$build"
sed '1,/^python -B - /d; /^PY$/,$d' "$build" | python3 -B - "$src/relay_page.cpp" "$root/depth_page.cpp"
check 642b71226b0939bf34447ed3b98473d1ef94839ec0517d5b6754592c319f7e91 "$root/depth_page.cpp"
test ! -e "$root/depth_page"
g++ -std=c++20 -O1 -pthread -I"$n" -I"$src" "$n"/{doris_research_page,doris_select,code_page_groups}.cpp \
    "$root/depth_page.cpp" -Wl,--wrap=bounded_page_read -o "$root/depth_page"
sha256sum "$root/depth_page"
