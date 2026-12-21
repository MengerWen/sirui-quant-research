#!/usr/bin/env bash
# Reproducible guarded server pipeline for sirui-factor-1221 [holdings] v3 on sirui-server-wangly.
# Read-only on /tmp/wangly-t0live-1221-r3/data/work and wangly S3 rq1m archive.
# Writes ONLY inside caller-provided isolated temp directory ($OUT_ROOT).
set -euo pipefail

WORK_RO=${1:?usage: run_holdings_server.sh WORK_RO EXPECTED_ROSTERS_JSON OUT_ROOT}
EXPECTED_JSON=${2:?usage: run_holdings_server.sh WORK_RO EXPECTED_ROSTERS_JSON OUT_ROOT}
OUT_ROOT=${3:?usage: run_holdings_server.sh WORK_RO EXPECTED_ROSTERS_JSON OUT_ROOT}

HERE=$(cd -- "$(dirname -- "$0")" && pwd)
NATIVE=$(cd -- "$HERE/.." && pwd)
REPO=$(cd -- "$HERE/../../../.." && pwd)
PYTHON=${PYTHON:-$(command -v python || command -v python3)}

mkdir -p "$OUT_ROOT"
OUT_ROOT=$(cd -- "$OUT_ROOT" && pwd)

echo "=== [0/6] Record interpreter & package versions ==="
"$PYTHON" -B -c "import sys, pyarrow, numpy; print({'executable': sys.executable, 'python': sys.version.split()[0], 'pyarrow': pyarrow.__version__, 'numpy': numpy.__version__})"

echo "=== [1/6] Verify read-only signed inputs ==="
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
echo "8672a909eaa49daed1629a0e72b9d0192f31f6e88c2046a1c267a6f639b330d2  $EXPECTED_JSON" | sha256sum -c

echo "=== [2/6] Build & selftest d5-holdings (no libpython) ==="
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
"$CXX" -std=c++20 -O2 -pthread -DD5_PREFUND -DD5_HOLDINGS_AUDIT -I"$BUILD/source" "$HERE/sim.cpp" -o "$BUILD/d5-holdings"
ldd "$BUILD/d5-holdings" | tee "$OUT_ROOT/ldd.txt"
if grep -qi libpython "$OUT_ROOT/ldd.txt"; then
    echo "Unexpected libpython dependency" >&2
    exit 1
fi
env -i PATH=/nonexistent "$BUILD/d5-holdings" --selftest
"$PYTHON" -B "$HERE/test_holdings_audit.py"
sha256sum "$BUILD/d5-holdings" > "$OUT_ROOT/binary.sha256"
cat "$OUT_ROOT/binary.sha256"

echo "=== [3/6] Reconstruct & verify 308d opening 09:31 rosters on wangly S3 ==="
"$PYTHON" -B "$HERE/holdings_rosters.py" \
    "$WORK_RO" "$EXPECTED_JSON" \
    "$OUT_ROOT/rosters.bin" "$OUT_ROOT/roster_verify.json" \
    --workers 4 --repo-root "$REPO"

echo "=== [4/6] Pilot 24-day gate ==="
PILOT="$OUT_ROOT/pilot"
rm -rf "$PILOT"
"$PYTHON" -B "$HERE/prefund_grid.py" "$PILOT" "$WORK_RO" grid
env -i PATH=/nonexistent "$BUILD/d5-holdings" \
    "$WORK_RO/projection" "$WORK_RO" "$PILOT/grid.cfg" "$WORK_RO/d4b.scores" - - \
    "$PILOT/daily.csv" 1 --max-date 2025-09-30 --sz-only --prefund-days 24 \
    --rosters "$OUT_ROOT/rosters.bin"
"$PYTHON" -B "$HERE/prefund_grid.py" "$PILOT" "$WORK_RO" check
"$PYTHON" -B "$HERE/holdings_report.py" "$PILOT" "$WORK_RO" pilot "$OUT_ROOT/pilot_holdings_report.json"

echo "=== [5/6] Full 308-day run ==="
FULL="$OUT_ROOT/full"
rm -rf "$FULL"
"$PYTHON" -B "$HERE/prefund_grid.py" "$FULL" "$WORK_RO" grid
env -i PATH=/nonexistent "$BUILD/d5-holdings" \
    "$WORK_RO/projection" "$WORK_RO" "$FULL/grid.cfg" "$WORK_RO/d4b.scores" - - \
    "$FULL/daily.csv" 1 --max-date 2025-09-30 --sz-only --prefund-days 308 \
    --rosters "$OUT_ROOT/rosters.bin"
"$PYTHON" -B "$HERE/prefund_grid.py" "$FULL" "$WORK_RO" check
"$PYTHON" -B "$HERE/holdings_report.py" "$FULL" "$WORK_RO" full "$OUT_ROOT/full_holdings_report.json"

echo "=== [6/6] Package strictly non-security receipts ==="
PKG="$OUT_ROOT/export_non_security"
rm -rf "$PKG"
mkdir -p "$PKG"
cp -- "$OUT_ROOT/binary.sha256" \
      "$OUT_ROOT/roster_verify.json" \
      "$OUT_ROOT/pilot_holdings_report.json" \
      "$OUT_ROOT/full_holdings_report.json" \
      "$FULL/daily.csv.holdings_daily.csv" \
      "$FULL/daily.csv.holdings_check.csv" \
      "$FULL/daily.csv.holdings_unique.json" \
      "$PKG/"
cp -- "$PILOT/d5a-metrics.json" "$PKG/pilot_verify_metrics.json"
cp -- "$FULL/d5a-metrics.json" "$PKG/full_verify_metrics.json"
sha256sum "$PKG"/* > "$PKG/SHA256SUMS.txt"
echo "=== DONE: holdings v3 server pipeline succeeded ==="
