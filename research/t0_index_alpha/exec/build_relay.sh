#!/bin/bash
set -eu
n=lv2_snapshot_workspace/native
src="$(dirname "$0")"
test -d "$TMPDIR" && test ! -e "$TMPDIR/relay_page"
g++ -std=c++20 -O1 -pthread -I"$n" "$n"/{doris_research_page,doris_select,code_page_groups}.cpp \
  "$src/relay_page.cpp" -Wl,--wrap=bounded_page_read -o "$TMPDIR/relay_page"
