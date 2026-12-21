#!/usr/bin/env bash
# Reproducible guarded server pipeline for sirui-factor-1221 [replacebase] v25 on sirui-server-wangly.
# Reuses read-only signed Dev inputs, v8 cashbridge (100M A2/A3/B2/B3), v12 exitcapacity (20/30/50M A3/B3),
# v24 offscale (20/30/50M B2), and v23 historylot (all 4 scales W2).
# Simulates ONLY the 3 truly missing accounts: A2 (priority2_5_c2) at 20M/30M/50M under original prefund priority2.
# Preserves full uncompressed CSV & raw ledgers on server; packages compact lossless gzip receipts <= 2.0 MiB.
set -euo pipefail

WORK_RO=${1:?usage: run_replacebase_server.sh WORK_RO CB_DIR EC_DIR OS_DIR HL_DIR OUT_ROOT [WORKERS]}
CB_DIR=${2:?usage: run_replacebase_server.sh WORK_RO CB_DIR EC_DIR OS_DIR HL_DIR OUT_ROOT [WORKERS]}
EC_DIR=${3:?usage: run_replacebase_server.sh WORK_RO CB_DIR EC_DIR OS_DIR HL_DIR OUT_ROOT [WORKERS]}
OS_DIR=${4:?usage: run_replacebase_server.sh WORK_RO CB_DIR EC_DIR OS_DIR HL_DIR OUT_ROOT [WORKERS]}
HL_DIR=${5:?usage: run_replacebase_server.sh WORK_RO CB_DIR EC_DIR OS_DIR HL_DIR OUT_ROOT [WORKERS]}
OUT_ROOT=${6:?usage: run_replacebase_server.sh WORK_RO CB_DIR EC_DIR OS_DIR HL_DIR OUT_ROOT [WORKERS]}
WORKERS=${7:-3}

HERE=$(cd -- "$(dirname -- "$0")" && pwd)
NATIVE=$(cd -- "$HERE/.." && pwd)
PYTHON=${PYTHON:-$(command -v python3.14 || command -v python3 || command -v python)}

mkdir -p "$OUT_ROOT"
OUT_ROOT=$(cd -- "$OUT_ROOT" && pwd)

echo "=== [0/5] Record interpreter & signed Dev inputs ==="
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

echo "=== [1/5] Build & selftest d5-flowaccount (with --replacebase, no libpython) ==="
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
"$PYTHON" -B "$HERE/test_replacebase.py"
"$PYTHON" -B "$HERE/test_offscale.py"
"$PYTHON" -B "$HERE/test_historylot.py"
sha256sum "$BUILD/d5-flowaccount" > "$OUT_ROOT/binary.sha256"
cat "$OUT_ROOT/binary.sha256"

echo "=== [2/5] Replacebase 3-arm missing A2 pilot 24d gate (20M/30M/50M + 17 reused accounts) ==="
RB_PILOT="$OUT_ROOT/rb/pilot"
rm -rf "$OUT_ROOT/rb"
mkdir -p "$OUT_ROOT/rb"
"$PYTHON" -B "$HERE/replacebase_grid.py" "$RB_PILOT" "$WORK_RO" grid
env -i PATH=/nonexistent "$BUILD/d5-flowaccount" \
    "$WORK_RO/projection" "$WORK_RO" "$RB_PILOT/grid.cfg" "$WORK_RO/d4b.scores" - - \
    "$RB_PILOT/daily.csv" "$WORKERS" --max-date 2025-09-30 --sz-only --prefund-days 24 --replacebase
"$PYTHON" -B "$HERE/replacebase_grid.py" "$RB_PILOT" "$WORK_RO" check
"$PYTHON" -B "$HERE/replacebase_report.py" "$RB_PILOT" "$WORK_RO" "$CB_DIR/pilot" "$EC_DIR/pilot" "$OS_DIR/pilot" "$HL_DIR/pilot" pilot \
    "$OUT_ROOT/pilot_replacebase_report.json" -

echo "=== [3/5] Replacebase 3-arm missing A2 full 308d run (20M/30M/50M + 17 reused accounts) ==="
RB_FULL="$OUT_ROOT/rb/full"
"$PYTHON" -B "$HERE/replacebase_grid.py" "$RB_FULL" "$WORK_RO" grid
env -i PATH=/nonexistent "$BUILD/d5-flowaccount" \
    "$WORK_RO/projection" "$WORK_RO" "$RB_FULL/grid.cfg" "$WORK_RO/d4b.scores" - - \
    "$RB_FULL/daily.csv" "$WORKERS" --max-date 2025-09-30 --sz-only --prefund-days 308 --replacebase
"$PYTHON" -B "$HERE/replacebase_grid.py" "$RB_FULL" "$WORK_RO" check
"$PYTHON" -B "$HERE/replacebase_report.py" "$RB_FULL" "$WORK_RO" "$CB_DIR/full" "$EC_DIR/full" "$OS_DIR/full" "$HL_DIR/full" full \
    "$OUT_ROOT/full_replacebase_report.json" "$OUT_ROOT/replacebase-daily.csv" "$RB_PILOT"

echo "=== [4/5] Package strictly non-security lossless-gzip receipts (<= 2.0 MiB cap) ==="
PKG="$OUT_ROOT/export_non_security"
rm -rf "$PKG"
mkdir -p "$PKG"
cp -- "$OUT_ROOT/binary.sha256" "$OUT_ROOT/replacebase-daily.csv.gz" "$PKG/"
gzip -9 -c "$OUT_ROOT/pilot_replacebase_report.json" > "$PKG/pilot_replacebase_report.json.gz"
gzip -9 -c "$OUT_ROOT/full_replacebase_report.json" > "$PKG/full_replacebase_report.json.gz"
cp -- "$RB_PILOT/d5a-metrics.json" "$PKG/pilot_verify_metrics.json"
cp -- "$RB_FULL/d5a-metrics.json" "$PKG/full_verify_metrics.json"
sha256sum "$OUT_ROOT/pilot_replacebase_report.json" "$OUT_ROOT/full_replacebase_report.json" "$OUT_ROOT/replacebase-daily.csv" "$PKG"/* > "$PKG/SHA256SUMS.txt"
du -sb "$PKG"
ls -la "$PKG"

echo "=== [5/5] DONE: replacebase v25 server pipeline succeeded ==="
