#!/usr/bin/env bash
# Reproducible guarded server pipeline for sirui-factor-1221 [roomtail] v21 on sirui-server-wangly.
# Reuses read-only signed Dev inputs and v20 cashroom (U2 all 4 scales).
# Simulates ONLY 4 isolated V2 accounts (20M/30M/50M/100M) inside isolated $OUT_ROOT.
# Preserves full uncompressed CSV & raw ledgers on server; packages compact receipts + lossless gzip CSV <= 1.5 MiB.
set -euo pipefail

WORK_RO=${1:?usage: run_roomtail_server.sh WORK_RO CASHROOM_DIR OUT_ROOT [WORKERS]}
CASHROOM_DIR=${2:?usage: run_roomtail_server.sh WORK_RO CASHROOM_DIR OUT_ROOT [WORKERS]}
OUT_ROOT=${3:?usage: run_roomtail_server.sh WORK_RO CASHROOM_DIR OUT_ROOT [WORKERS]}
WORKERS=${4:-4}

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

echo "=== [1/5] Build & selftest d5-flowaccount (with --roomtail, no libpython) ==="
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
"$PYTHON" -B "$HERE/test_roomtail.py"
"$PYTHON" -B "$HERE/test_cashroom.py"
sha256sum "$BUILD/d5-flowaccount" > "$OUT_ROOT/binary.sha256"
cat "$OUT_ROOT/binary.sha256"

echo "=== [2/5] Roomtail 4-arm V2 pilot 24d gate (20M/30M/50M/100M + read-only U2) ==="
RT_PILOT="$OUT_ROOT/rt/pilot"
rm -rf "$OUT_ROOT/rt"
mkdir -p "$OUT_ROOT/rt"
"$PYTHON" -B "$HERE/roomtail_grid.py" "$RT_PILOT" "$WORK_RO" grid
env -i PATH=/nonexistent "$BUILD/d5-flowaccount" \
    "$WORK_RO/projection" "$WORK_RO" "$RT_PILOT/grid.cfg" "$WORK_RO/d4b.scores" - - \
    "$RT_PILOT/daily.csv" "$WORKERS" --max-date 2025-09-30 --sz-only --prefund-days 24 --roomtail
"$PYTHON" -B "$HERE/roomtail_grid.py" "$RT_PILOT" "$WORK_RO" check
"$PYTHON" -B "$HERE/roomtail_report.py" "$RT_PILOT" "$WORK_RO" "$CASHROOM_DIR/pilot" pilot \
    "$OUT_ROOT/pilot_roomtail_report.json" -

echo "=== [3/5] Roomtail 4-arm V2 full 308d run (20M/30M/50M/100M + read-only U2) ==="
RT_FULL="$OUT_ROOT/rt/full"
"$PYTHON" -B "$HERE/roomtail_grid.py" "$RT_FULL" "$WORK_RO" grid
env -i PATH=/nonexistent "$BUILD/d5-flowaccount" \
    "$WORK_RO/projection" "$WORK_RO" "$RT_FULL/grid.cfg" "$WORK_RO/d4b.scores" - - \
    "$RT_FULL/daily.csv" "$WORKERS" --max-date 2025-09-30 --sz-only --prefund-days 308 --roomtail
"$PYTHON" -B "$HERE/roomtail_grid.py" "$RT_FULL" "$WORK_RO" check
"$PYTHON" -B "$HERE/roomtail_report.py" "$RT_FULL" "$WORK_RO" "$CASHROOM_DIR/full" full \
    "$OUT_ROOT/full_roomtail_report.json" "$OUT_ROOT/roomtail-daily.csv" "$RT_PILOT"

echo "=== [4/5] Package strictly non-security receipts (lossless gzip CSV, <= 1.5 MiB cap) ==="
PKG="$OUT_ROOT/export_non_security"
rm -rf "$PKG"
mkdir -p "$PKG"
cp -- "$OUT_ROOT/binary.sha256" \
      "$OUT_ROOT/pilot_roomtail_report.json" \
      "$OUT_ROOT/full_roomtail_report.json" \
      "$OUT_ROOT/roomtail-daily.csv.gz" \
      "$PKG/"
cp -- "$RT_PILOT/d5a-metrics.json" "$PKG/pilot_verify_metrics.json"
cp -- "$RT_FULL/d5a-metrics.json" "$PKG/full_verify_metrics.json"
sha256sum "$PKG"/* > "$PKG/SHA256SUMS.txt"
du -sb "$PKG"

echo "=== [5/5] DONE: roomtail v21 server pipeline succeeded ==="
