#!/usr/bin/env bash
# Reproducible guarded server pipeline for sirui-factor-1221 [cashbridge] v8 on sirui-server-wangly.
# Reuses read-only /tmp/wangly-t0live-1221-r3/data/work and verified prefund baseline (if present).
# Writes ONLY inside caller-provided isolated temp directory ($OUT_ROOT).
set -euo pipefail

WORK_RO=${1:?usage: run_cashbridge_server.sh WORK_RO BASELINE_DIR OUT_ROOT}
BASELINE_DIR=${2:?usage: run_cashbridge_server.sh WORK_RO BASELINE_DIR OUT_ROOT}
OUT_ROOT=${3:?usage: run_cashbridge_server.sh WORK_RO BASELINE_DIR OUT_ROOT}

HERE=$(cd -- "$(dirname -- "$0")" && pwd)
NATIVE=$(cd -- "$HERE/.." && pwd)
PYTHON=${PYTHON:-$(command -v python3.14 || command -v python3 || command -v python)}

mkdir -p "$OUT_ROOT"
OUT_ROOT=$(cd -- "$OUT_ROOT" && pwd)

echo "=== [0/5] Record interpreter & signed inputs ==="
"$PYTHON" -B -c "import sys; print({'executable': sys.executable, 'python': sys.version.split()[0]})"
(
    cd -- "$WORK_RO"
    sha256sum -c <<'EOF'
51a4cc90919f33ae93359ab4c3e6487ecdb0335415a034ea7efc30484f434154  d4b.scores
129ea9b7588bf3cd48d049655cad98b529903941df38d1ea0b99ea0e72efad94  calendar.txt
0f909a53d6c86d6458dcad9f0233e1b10b0ec0730c8aa1c5a9d359e8762b39db  codes.txt
01a8a44a2c21e57625ecd35f03fc9d1fb59bf9bb520ed2830595710273d641b0  prepare-audit.json
9eaedd10c18e0c2693a0879724b5536df96d83da4b8c116da9a905447ba4c054  capacity-warmup.bin
EOF
)

echo "=== [1/5] Build & selftest d5-flowaccount (with cashbridge, no libpython) ==="
BUILD="$OUT_ROOT/build"
rm -rf "$BUILD"
mkdir -p "$BUILD/source"
(
    cd -- "$HERE/sz_native"
    sha256sum -c <<'EOF'
0dad966a612662632302a1ffa684e1b31e3bf70057aa34fc4a94b15478035c04  stage1a_ledger.cpp
95e49596524bdbb8fa3f8bc15db11772e34fbbd202850737261769ed6711f80f  stage1a_inputs.hpp
EOF
)
for f in stage1a_ledger.cpp stage1a_inputs.hpp; do
    sed 's/\r$//' "$HERE/sz_native/$f" > "$BUILD/source/$f"
done
cp -- "$NATIVE/t5_clean_ledger/execution.hpp" "$NATIVE/t5_clean_ledger/evaluation.hpp" "$BUILD/source/"
git -C "$BUILD/source" apply --unidiff-zero --whitespace=error "$NATIVE/t5_clean_ledger/stage1a.patch"

CXX=${CXX:-g++}
("$CXX" --version || true) | head -n 1
"$CXX" -std=c++20 -O2 -pthread -DD5_PREFUND -DD5_FLOWACCOUNT -I"$BUILD/source" "$HERE/sim.cpp" -o "$BUILD/d5-flowaccount"
ldd "$BUILD/d5-flowaccount" | tee "$OUT_ROOT/ldd.txt"
if grep -qi libpython "$OUT_ROOT/ldd.txt"; then
    echo "Unexpected libpython dependency" >&2
    exit 1
fi
env -i PATH=/nonexistent "$BUILD/d5-flowaccount" --selftest
"$PYTHON" -B "$HERE/test_cashbridge.py"
"$PYTHON" -B "$HERE/test_flowaccount.py"
sha256sum "$BUILD/d5-flowaccount" > "$OUT_ROOT/binary.sha256"
cat "$OUT_ROOT/binary.sha256"

echo "=== [2/5] Verify reusable prefund 6-file baseline (no redundant rerun if intact) ==="
BASE_PILOT="$BASELINE_DIR/pilot"
BASE_FULL="$BASELINE_DIR/full"
if [ ! -f "$BASE_PILOT/daily.csv" ] || [ ! -f "$BASE_FULL/daily.csv" ]; then
    echo "Baseline dir missing; running prefund 6-account baseline inside $OUT_ROOT/baseline"
    BASE_PILOT="$OUT_ROOT/baseline/pilot"
    BASE_FULL="$OUT_ROOT/baseline/full"
    rm -rf "$OUT_ROOT/baseline"
    mkdir -p "$OUT_ROOT/baseline"
    "$PYTHON" -B "$HERE/prefund_grid.py" "$BASE_PILOT" "$WORK_RO" grid
    env -i PATH=/nonexistent "$BUILD/d5-flowaccount" \
        "$WORK_RO/projection" "$WORK_RO" "$BASE_PILOT/grid.cfg" "$WORK_RO/d4b.scores" - - \
        "$BASE_PILOT/daily.csv" 1 --max-date 2025-09-30 --sz-only --prefund-days 24
    "$PYTHON" -B "$HERE/prefund_grid.py" "$BASE_PILOT" "$WORK_RO" check
    "$PYTHON" -B "$HERE/prefund_grid.py" "$BASE_FULL" "$WORK_RO" grid
    env -i PATH=/nonexistent "$BUILD/d5-flowaccount" \
        "$WORK_RO/projection" "$WORK_RO" "$BASE_FULL/grid.cfg" "$WORK_RO/d4b.scores" - - \
        "$BASE_FULL/daily.csv" 1 --max-date 2025-09-30 --sz-only --prefund-days 308
    "$PYTHON" -B "$HERE/prefund_grid.py" "$BASE_FULL" "$WORK_RO" check
else
    echo "Reusing verified read-only prefund baseline at $BASELINE_DIR"
fi

echo "=== [3/5] Cashbridge 4-arm (2%/3% ON vs OFF) pilot 24d gate ==="
CB_PILOT="$OUT_ROOT/cb/pilot"
rm -rf "$OUT_ROOT/cb"
mkdir -p "$OUT_ROOT/cb"
"$PYTHON" -B "$HERE/cashbridge_grid.py" "$CB_PILOT" "$WORK_RO" grid
env -i PATH=/nonexistent "$BUILD/d5-flowaccount" \
    "$WORK_RO/projection" "$WORK_RO" "$CB_PILOT/grid.cfg" "$WORK_RO/d4b.scores" - - \
    "$CB_PILOT/daily.csv" 1 --max-date 2025-09-30 --sz-only --prefund-days 24 --cashbridge
"$PYTHON" -B "$HERE/cashbridge_grid.py" "$CB_PILOT" "$WORK_RO" check
"$PYTHON" -B "$HERE/cashbridge_report.py" "$CB_PILOT" "$BASE_PILOT" pilot \
    "$OUT_ROOT/pilot_cashbridge_report.json"

echo "=== [4/5] Cashbridge 4-arm (2%/3% ON vs OFF) full 308d run ==="
CB_FULL="$OUT_ROOT/cb/full"
"$PYTHON" -B "$HERE/cashbridge_grid.py" "$CB_FULL" "$WORK_RO" grid
env -i PATH=/nonexistent "$BUILD/d5-flowaccount" \
    "$WORK_RO/projection" "$WORK_RO" "$CB_FULL/grid.cfg" "$WORK_RO/d4b.scores" - - \
    "$CB_FULL/daily.csv" 1 --max-date 2025-09-30 --sz-only --prefund-days 308 --cashbridge
"$PYTHON" -B "$HERE/cashbridge_grid.py" "$CB_FULL" "$WORK_RO" check
"$PYTHON" -B "$HERE/cashbridge_report.py" "$CB_FULL" "$BASE_FULL" full \
    "$OUT_ROOT/full_cashbridge_report.json" "$OUT_ROOT/cashbridge-daily.csv"

echo "=== [5/5] Package strictly non-security receipts ==="
PKG="$OUT_ROOT/export_non_security"
rm -rf "$PKG"
mkdir -p "$PKG"
cp -- "$OUT_ROOT/binary.sha256" \
      "$OUT_ROOT/pilot_cashbridge_report.json" \
      "$OUT_ROOT/full_cashbridge_report.json" \
      "$OUT_ROOT/cashbridge-daily.csv" \
      "$PKG/"
cp -- "$CB_PILOT/d5a-metrics.json" "$PKG/pilot_verify_metrics.json"
cp -- "$CB_FULL/d5a-metrics.json" "$PKG/full_verify_metrics.json"
sha256sum "$PKG"/* > "$PKG/SHA256SUMS.txt"
echo "=== DONE: cashbridge v8 server pipeline succeeded ==="
