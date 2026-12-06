#!/usr/bin/env bash
# The original signed source is immutable. Apply the T5 patch only to a
# private build copy, after validation and newline normalization for Linux.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
native=$(cd -- "$here/../.." && pwd)
build=${1:?usage: build.sh NEW_BUILD_DIR}
mkdir -- "$build"
build=$(cd -- "$build" && pwd)
mkdir -- "$build/source"
(
    cd -- "$here"
    sha256sum -c <<'EOF'
0dad966a612662632302a1ffa684e1b31e3bf70057aa34fc4a94b15478035c04  stage1a_ledger.cpp
95e49596524bdbb8fa3f8bc15db11772e34fbbd202850737261769ed6711f80f  stage1a_inputs.hpp
3a70d5f571a4836115a168db75b216615b5ffbac7a5e9a850c07c97c54d778c2  n1_prepare.py
EOF
)
for file in stage1a_ledger.cpp stage1a_inputs.hpp; do
    sed 's/\r$//' "$here/$file" > "$build/source/$file"
done
cp -- "$native/t5_clean_ledger/"{execution,evaluation}.hpp "$build/source/"
git -C "$build/source" apply --unidiff-zero --whitespace=error "$native/t5_clean_ledger/stage1a.patch"
compiler=${CXX:-g++}
"$compiler" --version | head -1
"$compiler" -std=c++20 -O2 -pthread -I"$build/source" "$here/../sim.cpp" -o "$build/d5-ledger"
"$compiler" -std=c++20 -O2 -pthread -I"$build/source" "$native/w5_three_engine/test_fix_f1.cpp" -o "$build/test-f1"
for binary in "$build/d5-ledger" "$build/test-f1"; do
    ldd "$binary"
    if ldd "$binary" | grep -qi libpython; then echo "Unexpected libpython" >&2; exit 1; fi
done
env -i PATH=/nonexistent "$build/d5-ledger" --selftest
env -i PATH=/nonexistent "$build/test-f1"
sha256sum "$build/d5-ledger" "$build/test-f1"
