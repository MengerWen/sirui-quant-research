#!/usr/bin/env bash
# Ubuntu 26.04/amd64. Run as the account that owns the locked Sirui environment.
set -euo pipefail
export LC_ALL=C

fail() {
    printf 'setup_user_cpp_sysroot: %s\n' "$*" >&2
    exit 1
}

[[ $EUID != 0 && $# == 0 ]] || fail 'run without root and without arguments'
. /etc/os-release
[[ $ID == ubuntu && $VERSION_ID == 26.04 && $(dpkg --print-architecture) == amd64 ]] ||
    fail 'expected Ubuntu 26.04 on amd64'

parent=$HOME/src
local_root=$parent/sirui-cpp-sysroot
repo=${SIRUI_CPP_REPO:-$parent/sirui-quant-research}
lock=$repo/requirements/server-py314.lock
[[ -d $parent && -O $parent && $(realpath -- "$parent") == "$parent" && -r $lock ]] ||
    fail 'expected an owned, direct ~/src and the repository server lock'
triplet=$(gcc -print-multiarch)
[[ $triplet == x86_64-linux-gnu ]] || fail "unexpected GCC multiarch directory: $triplet"

# Keep compiler and development/runtime pairs identical on both Ubuntu hosts.
packages=(
    cmake=4.2.3-2ubuntu2 cmake-data=4.2.3-2ubuntu2 ninja-build=1.13.2-1
    pkgconf=2.5.1-4 pkgconf-bin=2.5.1-4 libpkgconf7=2.5.1-4
    libmysqlclient-dev=8.4.13-0ubuntu0.26.04.2 libmysqlclient24=8.4.13-0ubuntu0.26.04.2
    libssl-dev=3.5.5-1ubuntu3.7 libssl3t64=3.5.5-1ubuntu3.7
    libcurl4-openssl-dev=8.18.0-1ubuntu2.8 libcurl4t64=8.18.0-1ubuntu2.8
    libxml2-dev=2.15.2+dfsg-0.1ubuntu0.3 libxml2-16=2.15.2+dfsg-0.1ubuntu0.3
    zlib1g-dev=1:1.3.dfsg+really1.3.1-1ubuntu3.2 zlib1g=1:1.3.dfsg+really1.3.1-1ubuntu3.2
    libzstd-dev=1.5.7+dfsg-3 libzstd1=1.5.7+dfsg-3
    libarchive-dev=3.8.5-1ubuntu2.3 libarchive13t64=3.8.5-1ubuntu2.3
    libjsoncpp26=1.9.6-5 librhash1=1.4.6-1.1
)

# Use the same lock-digest location as prepare_server_environment.default_root().
# Read the completed local environment without running --ensure or installing wheels.
digest=$(sha256sum -- "$lock")
digest=${digest%% *}
env_root=/tmp/$(basename -- "$HOME")-sirui-server-environment/${digest:0:16}
[[ -s $env_root/COMPLETE.json ]] ||
    fail "the completed server environment for $digest is missing"
arrow_expected=$(sed -n 's/^pyarrow==\([^[:space:]#]*\).*/\1/p' "$lock")
[[ -n $arrow_expected ]] || fail 'pyarrow version missing from server lock'
arrow=$(/usr/bin/python3.14 -ISB - "$env_root" "$digest" <<'PY'
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
venv = root / "venv"
complete = json.loads((root / "COMPLETE.json").read_text())
if (complete["complete"] is not True or complete["lock_sha256"] != sys.argv[2]
        or Path(complete["venv"]) != venv):
    sys.exit("server environment completion receipt does not match the repository lock")
print((venv / "lib/python3.14/site-packages/pyarrow").resolve(strict=True))
PY
)
[[ $arrow == "$env_root/"* ]] || fail 'Arrow libraries must come from the locked local wheel'
shopt -s nullglob
arrow_sonames=("$arrow"/libarrow.so.[0-9]*)
parquet_sonames=("$arrow"/libparquet.so.[0-9]*)
[[ ${#arrow_sonames[@]} == 1 && ${#parquet_sonames[@]} == 1 &&
    -f ${arrow_sonames[0]} && -f ${parquet_sonames[0]} ]] ||
    fail 'expected exactly one versioned Arrow library and one Parquet library'

valid_arrow_headers() {
    [[ -r $1/arrow/api.h && -r $1/parquet/arrow/reader.h ]] &&
        grep -Fxq "#define ARROW_VERSION_STRING \"$arrow_expected\"" "$1/arrow/util/config.h"
}

# Lock the parent directory inode while checking and publishing the owned sysroot.
exec {install_lock}<"$parent"
flock -n "$install_lock" || fail 'an installation is already in progress'

link_openssl_headers() {
    local root=$1 header link target
    # FindOpenSSL exposes usr/include; Debian builds put these two in multiarch.
    for header in configuration.h opensslconf.h; do
        link=$root/usr/include/openssl/$header
        target=$root/usr/include/$triplet/openssl/$header
        [[ -f $target && -O $target ]] || fail "missing multiarch OpenSSL header: $target"
        if [[ ! -e $link && ! -L $link ]]; then
            ln -s -- "../$triplet/openssl/$header" "$link"
        fi
        [[ $(readlink -e -- "$link") == "$target" ]] || fail "unexpected OpenSSL header: $link"
    done
}

verify_runtime() {
    local root=$1 lib output
    local search="$root/usr/lib/$triplet:$root/arrow-sdk/lib:$arrow"
    for lib in "$root/usr/bin/"{cmake,ctest,ninja,pkgconf} \
        "$root/usr/lib/$triplet/"{libmysqlclient.so.24,libcurl.so.4,libxml2.so.16,libarchive.so.13} \
        "$root/arrow-sdk/lib/"{libarrow.so,libparquet.so}; do
        output=$(LD_LIBRARY_PATH="$search" ldd "$lib") || fail "ldd failed for $lib"
        if [[ $output == *'not found'* || $output == *libpython* ]]; then
            printf '%s\n' "$output" >&2
            fail "unusable dependencies for $lib"
        fi
    done
    LD_LIBRARY_PATH="$search" "$root/usr/bin/cmake" --version
    LD_LIBRARY_PATH="$search" "$root/usr/bin/ninja" --version
    LD_LIBRARY_PATH="$search" PKG_CONFIG_PATH="$root/usr/lib/$triplet/pkgconfig:$root/usr/share/pkgconfig" \
        "$root/usr/bin/pkgconf" --modversion mysqlclient libcurl libxml-2.0 openssl zlib libzstd libarchive
    printf '#include <openssl/evp.h>\n' |
        gcc -fsyntax-only -x c -isystem "$root/usr/include" -
    printf 'SYSROOT allocated_bytes=%s path=%s\n' "$(du -sB1 -- "$root" | cut -f1)" "$root"
}

if [[ -e $local_root || -L $local_root ]]; then
    [[ -d $local_root && -O $local_root && ! -L $local_root && -s $local_root/env.sh &&
        -f $local_root/package-versions.txt ]] ||
        fail "existing $local_root is not a complete E1 installation"
    cmp -s "$local_root/package-versions.txt" <(printf '%s\n' "${packages[@]}") ||
        fail 'installed package versions differ; keep the existing sysroot for its consumers'
    valid_arrow_headers "$local_root/arrow-sdk/include" ||
        fail 'existing Arrow headers do not match the server lock'
    [[ $(readlink -e -- "$local_root/arrow-sdk/lib/libarrow.so") == "${arrow_sonames[0]}" &&
        $(readlink -e -- "$local_root/arrow-sdk/lib/libparquet.so") == "${parquet_sonames[0]}" ]] ||
        fail 'existing Arrow SDK links differ from the locked wheel'
    link_openssl_headers "$local_root"
    verify_runtime "$local_root"
    exit 0
fi

# The .deb files live on tmpfs. The extracted files count against home quota.
max_bytes=$((180 * 1024 * 1024))
reserve_bytes=$((1024 * 1024 * 1024))
quota_data=$(quota -w 2>/dev/null || :)
device=$(findmnt -n -o SOURCE -T "$parent")
headroom=$(awk -v device="$device" '$1 == device && $3 > 0 && $4 > 0 {
    sub(/\*$/, "", $2)
    print ( ($3 < $4 ? $3 : $4) - $2 )
}' <<<"$quota_data")
[[ $headroom =~ ^[0-9]+$ ]] && ((headroom * 1024 >= max_bytes + reserve_bytes)) ||
    fail 'home quota does not leave 1 GiB after the 180 MiB installation budget'
[[ $(findmnt -n -o FSTYPE -T /tmp) == tmpfs ]] ||
    fail 'expected the server /tmp download cache to use tmpfs'

stage=
cache=
cleanup() {
    if [[ -n $stage && $stage == "$parent"/.sirui-cpp-sysroot.* && -O $stage && ! -L $stage ]]; then
        rm -r --one-file-system -- "$stage"
    fi
    if [[ -n $cache && $cache == /tmp/"$(id -un)"-e1-debs.* && -O $cache && ! -L $cache ]]; then
        rm -r --one-file-system -- "$cache"
    fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

read -r weekday hour minute second < <(TZ=Asia/Shanghai date '+%u %H %M %S')
seconds=$((10#$hour * 3600 + 10#$minute * 60 + 10#$second))
freeze=$((8 * 3600 + 50 * 60))
thaw=$((9 * 3600 + 35 * 60))
download_timeout=600
apt_options=(-o Acquire::Retries=1 -o Acquire::http::Timeout=25 -o Acquire::https::Timeout=25)
if ((weekday <= 5)); then
    ((seconds < freeze || seconds >= thaw)) || fail 'deployment download is paused from 08:50 to 09:35 China time'
    if ((seconds < freeze && seconds + download_timeout >= freeze)); then
        download_timeout=$((freeze - seconds))
    fi
    if ((seconds >= thaw && seconds < 15 * 3600)); then
        apt_options+=(-o Acquire::http::Dl-Limit=300 -o Acquire::https::Dl-Limit=300)
    fi
fi

cache=$(mktemp -d "/tmp/$(id -un)-e1-debs.XXXXXXXX")
stage=$(mktemp -d "$parent/.sirui-cpp-sysroot.XXXXXXXX")
(
    cd -- "$cache"
    timeout "$download_timeout" apt-get "${apt_options[@]}" download "${packages[@]}"
)
debs=("$cache"/*.deb)
[[ ${#debs[@]} == ${#packages[@]} ]] || fail 'incomplete APT download'
printf 'DEB_CACHE allocated_bytes=%s packages=%s\n' "$(du -sB1 -- "$cache" | cut -f1)" "${#debs[@]}"
for deb in "${debs[@]}"; do
    dpkg-deb -x "$deb" "$stage"
done
printf 'EXTRACTED allocated_bytes=%s\n' "$(du -sB1 -- "$stage" | cut -f1)"

# Remove files that the shared-library builds never use.
for docs in "$stage/usr/share/"{doc,man,locale}; do
    if [[ -d $docs && ! -L $docs ]]; then
        rm -r --one-file-system -- "$docs"
    fi
done
find "$stage/usr" -type f -name '*.a' -delete
# The package directories are at two different depths. Give both a fixed prefix.
find "$stage/usr" -type f -name '*.pc' -exec \
    sed -i "s|^prefix=.*|prefix=$local_root/usr|" {} +

while IFS= read -r -d '' link; do
    target=$(readlink -- "$link")
    case "$target" in
        /usr/*|/lib/*)
            mapped=$stage$target
            if [[ ! -e $mapped && $target == /lib/* ]]; then
                mapped=$stage/usr$target
            fi
            if [[ -e $mapped || -L $mapped ]]; then
                ln -sfn -- "$(realpath -ms --relative-to="$(dirname -- "$link")" -- "$mapped")" "$link"
            elif [[ ! -e $target ]]; then
                fail "unresolved system-root symlink: ${link#"$stage"/} -> $target"
            fi
            ;;
    esac
done < <(find "$stage" -type l -print0)

link_openssl_headers "$stage"
mkdir -p -- "$stage/arrow-sdk/lib"
if valid_arrow_headers "$arrow/include"; then
    ln -s -- "$arrow/include" "$stage/arrow-sdk/include"
else
    # Some hot environments retain the native libraries but have pruned their
    # headers. Restore only the locked wheel headers into the owned sysroot.
    wheel_source="$HOME/hdd-store/.venvs/sirui/lib/python3.14/site-packages"
    /usr/bin/python3.14 -ISB - "$wheel_source" "$arrow_expected" "$arrow" "$stage/arrow-headers" <<'PY'
import base64
import csv
import hashlib
from pathlib import Path
import sys

source, version, local_wheel, destination = sys.argv[1:]
source, local_wheel, destination = map(Path, (source, local_wheel, destination))
record = source / f"pyarrow-{version}.dist-info/RECORD"
with record.open(newline="", encoding="utf-8") as f:
    rows = list(csv.reader(f))

def checked_bytes(path, expected, size):
    data = path.read_bytes()
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
    if expected != f"sha256={digest}" or int(size) != len(data):
        sys.exit(f"locked wheel identity mismatch: {path}")
    return data

native_libraries = {p.name for p in local_wheel.glob("libarrow.so.*")}
native_libraries.update(p.name for p in local_wheel.glob("libparquet.so.*"))
headers = 0
for name, expected, size in rows:
    relative = Path(name)
    if relative.parts[:2] == ("pyarrow", "include") and ".." not in relative.parts:
        target = destination.joinpath(*relative.parts[2:])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(checked_bytes(source / relative, expected, size))
        headers += 1
    elif len(relative.parts) == 2 and relative.parts[0] == "pyarrow" and relative.name in native_libraries:
        checked_bytes(local_wheel / relative.name, expected, size)
        native_libraries.remove(relative.name)
if not headers or native_libraries:
    sys.exit("locked wheel RECORD is missing headers or native libraries")
print(f"Restored {headers} Arrow/Parquet headers from the locked wheel RECORD")
PY
    valid_arrow_headers "$stage/arrow-headers" || fail 'restored Arrow headers do not match the server lock'
    ln -s -- ../arrow-headers "$stage/arrow-sdk/include"
fi
for library in "${arrow_sonames[@]}" "${parquet_sonames[@]}"; do
    soname=${library##*/}
    ln -s -- "$library" "$stage/arrow-sdk/lib/$soname"
    ln -s -- "$soname" "$stage/arrow-sdk/lib/${soname%%.so.*}.so"
done
printf '%s\n' "${packages[@]}" >"$stage/package-versions.txt"
printf 'server_lock_sha256=%s\npyarrow=%s\nwheel=%s\n' \
    "$digest" "$arrow_expected" "$arrow" >"$stage/arrow-environment.txt"

cat >"$stage/env.sh" <<'ENV'
# Source in Bash. The local C++ SDK uses the already provisioned pyarrow wheel.
_sirui_cpp_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
_sirui_cpp_lib="$_sirui_cpp_root/usr/lib/x86_64-linux-gnu"
export SIRUI_ARROW_ROOT="$_sirui_cpp_root/arrow-sdk"
export DORIS_ARROW_SDK="$SIRUI_ARROW_ROOT"
export PATH="$_sirui_cpp_root/usr/bin${PATH:+:$PATH}"
export PKG_CONFIG_PATH="$_sirui_cpp_lib/pkgconfig:$_sirui_cpp_root/usr/share/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
export CMAKE_PREFIX_PATH="$_sirui_cpp_root/usr:$SIRUI_ARROW_ROOT${CMAKE_PREFIX_PATH:+:$CMAKE_PREFIX_PATH}"
export SIRUI_CPP_BUILD_RPATH="$_sirui_cpp_lib;$SIRUI_ARROW_ROOT/lib"
export LD_LIBRARY_PATH="$_sirui_cpp_lib:$SIRUI_ARROW_ROOT/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
unset _sirui_cpp_root _sirui_cpp_lib
# CMake example: -DSIRUI_ARROW_ROOT="$SIRUI_ARROW_ROOT" -DDORIS_ARROW_SDK="$DORIS_ARROW_SDK" -DCMAKE_BUILD_RPATH="$SIRUI_CPP_BUILD_RPATH"
ENV

(( $(du -sB1 -- "$stage" | cut -f1) < max_bytes )) || fail 'sysroot exceeds 180 MiB'
verify_runtime "$stage"
mv -T -- "$stage" "$local_root"
stage=
printf 'Installed %s\n' "$local_root"
