#!/usr/bin/env bash
# Strictly read-only guarded server diagnostic for sirui-factor-1221 [tailcost] v22 on sirui-server-wangly.
# Zero new arms, zero re-simulation, zero training, zero SQL.
# Reuses verified v21 roomtail (11 files) & v20 cashroom (10 files) ledgers; packages compact receipts <= 0.85 MiB.
set -euo pipefail

WORK_RO=${1:?usage: run_tailcost_server.sh WORK_RO ROOMTAIL_DIR CASHROOM_DIR OUT_ROOT}
ROOMTAIL_DIR=${2:?usage: run_tailcost_server.sh WORK_RO ROOMTAIL_DIR CASHROOM_DIR OUT_ROOT}
CASHROOM_DIR=${3:?usage: run_tailcost_server.sh WORK_RO ROOMTAIL_DIR CASHROOM_DIR OUT_ROOT}
OUT_ROOT=${4:?usage: run_tailcost_server.sh WORK_RO ROOMTAIL_DIR CASHROOM_DIR OUT_ROOT}

HERE=$(cd -- "$(dirname -- "$0")" && pwd)
PYTHON=${PYTHON:-$(command -v python3.14 || command -v python3 || command -v python)}

mkdir -p "$OUT_ROOT"
OUT_ROOT=$(cd -- "$OUT_ROOT" && pwd)

echo "=== [0/4] Record interpreter & signed Dev inputs ==="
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

echo "=== [1/4] Synthetic counterexample unit tests ==="
"$PYTHON" -B "$HERE/test_tailcost.py"

echo "=== [2/4] Pilot 24d read-only diagnostic gate ==="
"$PYTHON" -B "$HERE/tailcost_report.py" \
    "$ROOMTAIL_DIR/rt/pilot" "$CASHROOM_DIR/cr/pilot" "$WORK_RO" pilot \
    "$OUT_ROOT/pilot_tailcost_report.json" - -

echo "=== [3/4] Full 308d read-only diagnostic across all 4 scales ==="
"$PYTHON" -B "$HERE/tailcost_report.py" \
    "$ROOMTAIL_DIR/rt/full" "$CASHROOM_DIR/cr/full" "$WORK_RO" full \
    "$OUT_ROOT/full_tailcost_report.json" "$OUT_ROOT/tailcost-daily.csv" "$ROOMTAIL_DIR/roomtail-daily.csv.gz"

echo "=== [4/4] Package compact strictly non-security receipts (<= 0.85 MiB cap) ==="
PKG="$OUT_ROOT/export_non_security"
rm -rf "$PKG"
mkdir -p "$PKG"
cp -- "$OUT_ROOT/pilot_tailcost_report.json" \
      "$OUT_ROOT/full_tailcost_report.json" \
      "$OUT_ROOT/tailcost-daily.csv.gz" \
      "$PKG/"
sha256sum "$PKG"/* > "$PKG/SHA256SUMS.txt"
du -sb "$PKG"
echo "=== DONE: tailcost v22 server read-only diagnostic succeeded ==="
