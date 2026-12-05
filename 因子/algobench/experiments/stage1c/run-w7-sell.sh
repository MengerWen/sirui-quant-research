#!/usr/bin/env bash
set -euo pipefail
umask 077
work=/tmp/wangly-w7-30dev-funnel
here="$(cd "$(dirname "$0")" && pwd -P)"
repo="$(cd "$here/../../../.." && pwd -P)"
sdk=/home/wangly/src/sirui-cpp-sysroot
test "$(id -un)" = wangly
test "$(realpath -e "$work")" = "$work"
test "$repo" = "$work/repo"
test "$(cat "$work/.owner")" = w7-30dev-micro-funnel-20261205
test "$SIRUI_OUTPUT_ROOT" = "$work/guard-output"
test -n "${SIRUI_VENV:-}"
mode="$1"; workers="$2"; revision="$3"
test "$(GIT_NO_LAZY_FETCH=1 git -C "$repo" rev-parse HEAD)" = "$revision"
case "$mode" in smoke|dev|dev378) ;; *) exit 2;; esac
scope="$(awk -F: '$1==0 {print $3}' /proc/self/cgroup)"
case "$scope" in */guard-w7-*.scope) ;; *) echo 'W7 requires the shared project guard' >&2; exit 2;; esac
cgroup="/sys/fs/cgroup$scope"
read -r quota period < "$cgroup/cpu.max"
test "$quota" -eq "$((period * 16))"
test "$(cat "$cgroup/memory.max")" -eq "$((100 * 1024 * 1024 * 1024))"
test "$(cat "$cgroup/memory.swap.max")" = 0
arrow_root="$SIRUI_VENV/lib/python3.14/site-packages/pyarrow"
light_root="$SIRUI_VENV/lib/python3.14/site-packages/lightgbm/lib"
support="$sdk/usr/lib/x86_64-linux-gnu"
export LD_LIBRARY_PATH="$arrow_root:$light_root:$support"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MALLOC_ARENA_MAX=2
export TMPDIR="$work" PYTHONDONTWRITEBYTECODE=1
if test ! -x "$work/w7-sell" || test "$(cat "$work/sell-build-revision.txt")" != "$revision"; then
    c++ -std=c++20 -O2 -DNDEBUG -fno-fast-math -ffp-contract=off -pthread \
        -isystem "$arrow_root/include" -isystem "$sdk/usr/include/x86_64-linux-gnu" \
        -isystem "$sdk/usr/include/libxml2" -isystem "$sdk/usr/include" \
        -isystem "$repo/third_party/nlohmann-json" \
        "$here/w7_sell.cpp" "$here/../../native/object_publication/publication.cpp" \
        "$here/../../native/object_publication/s3.cpp" \
        "$arrow_root/libparquet.so.2500" "$arrow_root/libarrow.so.2500" "$light_root/lib_lightgbm.so" \
        -L"$support" -Wl,-rpath-link,"$support" -lcurl -lxml2 -lcrypto -lz -o "$work/w7-sell.partial"
    mv -- "$work/w7-sell.partial" "$work/w7-sell"
    printf '%s\n' "$revision" > "$work/sell-build-revision.txt"
fi
ldd "$work/w7-sell" > "$work/sell-ldd.txt"
if grep -E 'not found|libpython' "$work/sell-ldd.txt"; then exit 2; fi
mkdir -p "$work/in" "$work/out"
printf '%s\n' '{"candidate_stock_continuous_representatives":[]}' > "$work/in/dev-contract.json"
proof="$work/sell-sha256.txt"
if test "$mode" = dev378; then
    proof="$work/sell378-sha256.txt"
    test -f "$work/in/auction-contract.json"
    test -f "$work/in/dev-g2-receipt.json"
    sha256sum "$work/w7-sell" "$light_root/lib_lightgbm.so" "$work/in/auction-contract.json" \
        "$work/in/dev-g2-receipt.json" > "$proof"
else
    sha256sum "$work/w7-sell" "$light_root/lib_lightgbm.so" "$work/in/dev-contract.json" > "$proof"
fi
identity="$(sha256sum "$proof" | cut -d ' ' -f 1)"
if test "$mode" = dev; then
    /usr/bin/env PATH=/nonexistent "$work/w7-sell" smoke "$work" "$workers" "$identity" > "$work/sell-smoke.log"
fi
exec /usr/bin/env PATH=/nonexistent "$work/w7-sell" "$mode" "$work" "$workers" "$identity"
