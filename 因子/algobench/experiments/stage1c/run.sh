#!/usr/bin/env bash
set -euo pipefail
umask 077

work=/tmp/wangly-stage1c-residual-retrain
here="$(cd "$(dirname "$0")" && pwd -P)"
repo="$(cd "$here/../../../.." && pwd -P)"
sdk=/home/wangly/src/sirui-cpp-sysroot
test "$(id -un)" = wangly
test "$(realpath -e "$work")" = "$work"
test -n "${SIRUI_VENV:-}"
scope="$(awk -F: '$1==0 {print $3}' /proc/self/cgroup)"
case "$scope" in */guard-stage1c-*.scope) ;; *) echo 'Stage 1C requires its project guard' >&2; exit 2;; esac
cg="/sys/fs/cgroup$scope"
read -r quota period < "$cg/cpu.max"
test "$quota" -le "$((period * 8))"
test "$(cat "$cg/memory.max")" -le "$((48 * 1024 * 1024 * 1024))"
test "$(cat "$cg/memory.swap.max")" = 0

run_name="$1"
mode="$2"
threads="$3"
workers="$4"
shift 4
case "$run_name" in trial1|trial4|trial8|dev|eval|preflight) ;; *) exit 2;; esac
cd "$repo"
revision="$(git rev-parse HEAD)"
printf '%s\n' "$revision" > "$work/$run_name-revision.txt"
cat "$cg/cpu.max" "$cg/memory.max" "$cg/memory.swap.max" > "$work/$run_name-cgroup.txt"

expected_membership=fa98d0d8a31684ae94b31697a7b1e60a2cc84c2fc50cc43b1981cddda6b21369
printf '%s  %s\n' "$expected_membership" "$work/in/membership.json.xz" | sha256sum -c -
if test ! -s "$work/in/membership.json"; then
    xz -dc -- "$work/in/membership.json.xz" > "$work/in/membership.json.partial"
    mv -- "$work/in/membership.json.partial" "$work/in/membership.json"
fi

arrow_root="$SIRUI_VENV/lib/python3.14/site-packages/pyarrow"
light_root="$SIRUI_VENV/lib/python3.14/site-packages/lightgbm/lib"
support="$sdk/usr/lib/x86_64-linux-gnu"
export LD_LIBRARY_PATH="$arrow_root:$light_root:$support"
export OPENBLAS_NUM_THREADS=1
export OMP_NUM_THREADS=1
export MALLOC_ARENA_MAX=2
export TMPDIR="$work"
if test ! -x "$work/stage1c" || test "$(cat "$work/stage1c-build-revision.txt")" != "$revision"; then
    c++ -std=c++20 -O2 -DNDEBUG -fno-fast-math -ffp-contract=off -pthread \
        -isystem "$arrow_root/include" -isystem "$sdk/usr/include/x86_64-linux-gnu" \
        -isystem "$sdk/usr/include/libxml2" -isystem "$sdk/usr/include" \
        -isystem "$repo/third_party/nlohmann-json" \
        "$here/stage1c.cpp" "$here/../../native/object_publication/publication.cpp" \
        "$here/../../native/object_publication/s3.cpp" \
        "$arrow_root/libparquet.so.2500" "$arrow_root/libarrow.so.2500" "$light_root/lib_lightgbm.so" \
        -L"$support" -Wl,-rpath-link,"$support" -lcurl -lxml2 -lcrypto -lz -o "$work/stage1c.partial"
    mv -- "$work/stage1c.partial" "$work/stage1c"
    printf '%s\n' "$revision" > "$work/stage1c-build-revision.txt"
fi
ldd "$work/stage1c" > "$work/$run_name-ldd.txt"
if grep -E 'not found|libpython' "$work/$run_name-ldd.txt"; then exit 2; fi
sha256sum "$work/stage1c" > "$work/$run_name-executable.sha256"
if test "$mode" = trial; then
    if test -e "$work/smoke"; then echo 'Save prior trial receipts before retrying' >&2; exit 2; fi
fi
/usr/bin/env PATH=/nonexistent "$work/stage1c" "$mode" "$work" "$threads" "$workers" "$@"
if test "$mode" = trial; then
    mv -- "$work/smoke" "$work/$run_name"
fi
