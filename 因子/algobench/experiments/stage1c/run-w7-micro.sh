#!/usr/bin/env bash
set -euo pipefail
umask 077
work=/tmp/wangly-w7-30dev-funnel
here="$(cd "$(dirname "$0")" && pwd -P)"
repo="$(cd "$here/../../../.." && pwd -P)"
test "$(id -un)" = wangly
test "$(realpath -e "$work")" = "$work"
test "$repo" = "$work/repo"
test "$(cat "$work/.owner")" = w7-30dev-micro-funnel-20261205
test "$SIRUI_OUTPUT_ROOT" = "$work/guard-output"
test -n "${SIRUI_VENV:-}"
mode="$1"; revision="$2"
case "$mode" in probe|full|model) ;; *) exit 2;; esac
test "$(GIT_NO_LAZY_FETCH=1 git -C "$repo" rev-parse HEAD)" = "$revision"
scope="$(awk -F: '$1==0 {print $3}' /proc/self/cgroup)"
case "$scope" in */guard-w7-micro-*.scope) ;; *) echo 'W7 requires the shared project guard' >&2; exit 2;; esac
cgroup="/sys/fs/cgroup$scope"
read -r quota period < "$cgroup/cpu.max"
test "$quota" -eq "$((period * 16))"
test "$(cat "$cgroup/memory.max")" -eq "$((100 * 1024 * 1024 * 1024))"
test "$(cat "$cgroup/memory.swap.max")" = 0
export TMPDIR="$work" PYTHONDONTWRITEBYTECODE=1 MALLOC_ARENA_MAX=2
source /home/wangly/src/sirui-cpp-sysroot/env.sh
light="$SIRUI_VENV/lib/python3.14/site-packages/lightgbm/lib/lib_lightgbm.so"
export LD_LIBRARY_PATH="$(dirname "$light"):$LD_LIBRARY_PATH"
build="$work/build-micro"
if test ! -x "$build/w7_micro" || test ! -x "$build/w7_auction_model" || test "$(cat "$work/micro-revision.txt")" != "$revision"; then
    cmake -S "$here" -B "$build" -DCMAKE_BUILD_TYPE=Release -DBUILD_TESTING=OFF \
        -DSIRUI_ARROW_ROOT="$SIRUI_ARROW_ROOT" -DDORIS_ARROW_SDK="$DORIS_ARROW_SDK" \
        -DCMAKE_BUILD_RPATH="$SIRUI_CPP_BUILD_RPATH" -DW7_LIGHTGBM="$light"
    cmake --build "$build" --parallel 8 --target w7_micro w7_auction_model
    printf '%s\n' "$revision" > "$work/micro-revision.txt"
fi
ldd "$build/w7_micro" > "$work/micro-ldd.txt"
ldd "$build/w7_auction_model" > "$work/auction-model-ldd.txt"
if grep -E 'not found|libpython' "$work/micro-ldd.txt" "$work/auction-model-ldd.txt"; then exit 2; fi
calendar="$repo/lv2_snapshot_workspace/src/trading_holidays.json"
if test "$mode" = probe; then
    exec "$build/w7_micro" "$work" "$calendar" 12 first-day-only
elif test "$mode" = full; then
    exec "$build/w7_micro" "$work" "$calendar" 12
fi
test -f "$work/in/auction-contract.json"
# Four physical 2024/2025 shards, six G2 columns; no 2026 source is opened.
# Owner-approved read-only references, created only within this task's tmpfs.
for digest in b00387e73b356f0eba1ecf073ea5eb53df2f18785419f68296a5ebf8e65e37b8 \
    bf65abaafccb61cfd812cb7949cde1678b375431796c74a4741bad477c96fb15 \
    839884ae1c69d644e409a2f3be4bcd5e77ae7ff331ab104b215c3a1eb152e926 \
    f1daccb60ac51b180b032aaa9ffa35cd331062e1a4dbfd8dcdba2275e3f916b2; do
    source="/tmp/wangly-w2-ext-factors/in/$digest.parquet"
    test -f "$source"
    destination="$work/in/$digest.parquet"
    if test -L "$destination"; then test "$(readlink "$destination")" = "$source"; else ln -s "$source" "$destination"; fi
done
sha256sum "$build/w7_auction_model" "$light" "$work/in/auction-contract.json" > "$work/auction-model-sha256.txt"
identity="$(sha256sum "$work/auction-model-sha256.txt" | cut -d ' ' -f 1)"
exec /usr/bin/env PATH=/nonexistent "$build/w7_auction_model" "$work" 16 "$identity"
