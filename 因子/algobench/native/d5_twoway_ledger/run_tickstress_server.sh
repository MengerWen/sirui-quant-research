#!/usr/bin/env bash
# Reproducible guarded read-only server pipeline for sirui-factor-1221 [tickstress] v11 on sirui-server-wangly.
# Strictly read-only on prefund baseline, /tmp/wangly-t0live-1221-r3/data/work, v9 & v10 daily CSVs.
# Writes ONLY inside caller-provided isolated temp directory ($OUT_ROOT).
set -euo pipefail

PREFUND_FULL=${1:?usage: run_tickstress_server.sh PREFUND_FULL WORK_RO V9_CSV V10_CSV OUT_ROOT}
WORK_RO=${2:?usage: run_tickstress_server.sh PREFUND_FULL WORK_RO V9_CSV V10_CSV OUT_ROOT}
V9_CSV=${3:?usage: run_tickstress_server.sh PREFUND_FULL WORK_RO V9_CSV V10_CSV OUT_ROOT}
V10_CSV=${4:?usage: run_tickstress_server.sh PREFUND_FULL WORK_RO V9_CSV V10_CSV OUT_ROOT}
OUT_ROOT=${5:?usage: run_tickstress_server.sh PREFUND_FULL WORK_RO V9_CSV V10_CSV OUT_ROOT}

HERE=$(cd -- "$(dirname -- "$0")" && pwd)
PYTHON=${PYTHON:-$(command -v python3.14 || command -v python3 || command -v python)}

mkdir -p "$OUT_ROOT"
OUT_ROOT=$(cd -- "$OUT_ROOT" && pwd)

echo "=== [0/3] Record interpreter & run synthetic physical-share/split/fee unit tests ==="
"$PYTHON" -B -c "import sys; print({'executable': sys.executable, 'python': sys.version.split()[0]})"
"$PYTHON" -B "$HERE/test_tickstress.py"

echo "=== [1/3] Run read-only tickstress v11 analysis ==="
"$PYTHON" -B "$HERE/tickstress_report.py" \
    "$PREFUND_FULL" \
    "$WORK_RO" \
    "$V9_CSV" \
    "$V10_CSV" \
    "$OUT_ROOT/full_tickstress_report.json" \
    "$OUT_ROOT/tickstress-daily.csv"

echo "=== [2/3] Package strictly non-security receipts ==="
PKG="$OUT_ROOT/export_non_security"
rm -rf "$PKG"
mkdir -p "$PKG"
cp -- "$OUT_ROOT/full_tickstress_report.json" \
      "$OUT_ROOT/tickstress-daily.csv" \
      "$PKG/"
sha256sum "$PKG"/* > "$PKG/SHA256SUMS.txt"

echo "=== [3/3] DONE: tickstress v11 server pipeline succeeded ==="
