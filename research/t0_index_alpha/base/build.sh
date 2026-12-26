#!/usr/bin/env bash
set -euo pipefail
root=/tmp/wangly-t0ia-base
history=$root/history
test "$(git -C "$history" rev-parse HEAD)" = 305adb2654cceff868eed57108dac061fd320843
test -z "$(git -C "$history" status --porcelain --untracked-files=all)"
native="$history/因子/algobench/native"
src="$native/d5_twoway_ledger"
out=$(mktemp -d "$root/build.XXXXXXXX")
here=$(cd "$(dirname "$0")" && pwd)
for file in stage1a_ledger.cpp stage1a_inputs.hpp; do
    sed 's/\r$//' "$src/sz_native/$file" > "$out/$file"
done
cp "$native/t5_clean_ledger/"{execution,evaluation}.hpp "$out/"
git -C "$out" apply --unidiff-zero --whitespace=error "$native/t5_clean_ledger/stage1a.patch"
# Compile the producers and their real self-tests without the full-calendar CLI.
sed '/^int main(/,$d' "$src/sim.cpp" > "$out/producer.hpp"
g++ -std=c++20 -pthread -O2 -DD5_PREFUND -DD5_FLOWACCOUNT -I"$out" -I"$src" \
    -include "$out/producer.hpp" "$here/rank.cpp" -o "$out/rank"
env -i PATH=/nonexistent "$out/rank" --selftest
printf '%s\n' "$out/rank" > "$out/ready"
ln "$out/ready" "$1"
