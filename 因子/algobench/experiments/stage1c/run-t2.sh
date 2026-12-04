#!/usr/bin/env bash
set -euo pipefail
umask 077

work=/tmp/wangly-t2-stage1c-25ens
here="$(cd "$(dirname "$0")" && pwd -P)"
repo="$(cd "$here/../../../.." && pwd -P)"
sdk=/home/wangly/src/sirui-cpp-sysroot
test "$(id -un)" = wangly
test "$(realpath -e "$work")" = "$work"
test "$repo" = "$work/repo"
test -n "${SIRUI_VENV:-}"
scope="$(awk -F: '$1==0 {print $3}' /proc/self/cgroup)"
case "$scope" in */guard-t2-stage1c-*.scope) ;; *) echo 'T2 requires the shared project guard' >&2; exit 2;; esac
cg="/sys/fs/cgroup$scope"
read -r quota period < "$cg/cpu.max"
test "$quota" -eq "$((period * 16))"
test "$(cat "$cg/memory.max")" -eq "$((100 * 1024 * 1024 * 1024))"
test "$(cat "$cg/memory.swap.max")" = 0

mode="$1"
horizon="$2"
workers="$3"
case "$mode" in smoke|probe|dev|eval) ;; *) exit 2;; esac
case "$horizon" in morning|close) ;; *) exit 2;; esac
revision="$(git -C "$repo" rev-parse HEAD)"
test "$revision" = "$4"
cat "$cg/cpu.max" "$cg/memory.max" "$cg/memory.swap.max" > "$work/$mode-$horizon-cgroup.txt"

arrow_root="$SIRUI_VENV/lib/python3.14/site-packages/pyarrow"
light_root="$SIRUI_VENV/lib/python3.14/site-packages/lightgbm/lib"
support="$sdk/usr/lib/x86_64-linux-gnu"
export LD_LIBRARY_PATH="$arrow_root:$light_root:$support"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MALLOC_ARENA_MAX=2
export TMPDIR="$work"
if test ! -x "$work/t2" || test "$(cat "$work/t2-build-revision.txt")" != "$revision"; then
    c++ -std=c++20 -O2 -DNDEBUG -fno-fast-math -ffp-contract=off -pthread \
        -isystem "$arrow_root/include" -isystem "$sdk/usr/include/x86_64-linux-gnu" \
        -isystem "$sdk/usr/include/libxml2" -isystem "$sdk/usr/include" \
        -isystem "$repo/third_party/nlohmann-json" \
        "$here/t2.cpp" "$here/../../native/object_publication/publication.cpp" \
        "$here/../../native/object_publication/s3.cpp" \
        "$arrow_root/libparquet.so.2500" "$arrow_root/libarrow.so.2500" "$light_root/lib_lightgbm.so" \
        -L"$support" -Wl,-rpath-link,"$support" -lcurl -lxml2 -lcrypto -lz -o "$work/t2.partial"
    mv -- "$work/t2.partial" "$work/t2"
    printf '%s\n' "$revision" > "$work/t2-build-revision.txt"
fi
ldd "$work/t2" > "$work/$mode-$horizon-ldd.txt"
if grep -E 'not found|libpython' "$work/$mode-$horizon-ldd.txt"; then exit 2; fi
sha256sum "$work/t2" "$light_root/lib_lightgbm.so" "$work/in/input-contract.json" > "$work/$mode-$horizon-sha256.txt"
identity="$(sha256sum "$work/$mode-$horizon-sha256.txt" | cut -d ' ' -f 1)"
exec /usr/bin/env PATH=/nonexistent "$work/t2" "$mode" "$work" "$horizon" "$workers" "$identity"
