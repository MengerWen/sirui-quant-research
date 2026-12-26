#!/bin/bash
set -euo pipefail
root=/tmp/wangly-t0ia-model-w25
test "$TMPDIR" = "$root"
test ! -e "$root/depth_page"
repo="$root/exec-src"
test "$(git -C "$repo" rev-parse HEAD)" = b70d3966419b0d2cc2e10767ee3c52f6fbd443b8
test -z "$(git -C "$repo" status --porcelain --untracked-files=all)"
src="$repo/research/t0_index_alpha/exec"
n="$repo/lv2_snapshot_workspace/native"
python -B - "$src/relay_page.cpp" "$root/depth_page.cpp" <<'PY'
import hashlib, pathlib, sys
p = pathlib.Path(sys.argv[1]).read_bytes()
if hashlib.sha256(p).hexdigest() != "0e174ce960b74e6b231a76e69969b05d6c3b4ee9d109b832257c1cf08e08d222":
    raise ValueError("exec digest")
s = p.decode()
for before, after in [
    ('const std::string day = "2024-09-27";', 'std::string day;'),
    ('argc == 4', 'argc == 5'),
    ('I d = integer(argv[2]);', '''I d = integer(argv[2]);
    day = argv[4];
    require(day=="2024-12-16" || day=="2024-12-17" || day=="2024-12-20" || day=="2024-12-25", "day");
    require(code.starts_with("00") || code.starts_with("30"), "venue");'''),
    ('d >= 46800*sec && d < 53814*sec && d%sec == 0', 'd == 34505*sec || d == 40800*sec')
]:
    if s.count(before)!=1:
        raise ValueError("exec template")
    s=s.replace(before,after)
with open(sys.argv[2],"x") as out:
    out.write(s)
PY
g++ -std=c++20 -O1 -pthread -I"$n" -I"$src" "$n"/{doris_research_page,doris_select,code_page_groups}.cpp \
    "$root/depth_page.cpp" -Wl,--wrap=bounded_page_read -o "$root/depth_page"
sha256sum "$root/depth_page"
