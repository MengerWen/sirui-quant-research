#!/usr/bin/env bash
# Reproducible guarded read-only server pipeline for sirui-factor-1221 [priorreach] v10 on sirui-server-wangly.
# Strictly read-only on prefund baseline, /tmp/wangly-t0live-1221-r3/data/work, and v9 profitbreadth-daily.csv.
# Writes ONLY inside caller-provided isolated temp directory ($OUT_ROOT).
set -euo pipefail

PREFUND_FULL=${1:?usage: run_priorreach_server.sh PREFUND_FULL WORK_RO V9_DAILY_CSV OUT_ROOT}
WORK_RO=${2:?usage: run_priorreach_server.sh PREFUND_FULL WORK_RO V9_DAILY_CSV OUT_ROOT}
V9_DAILY_CSV=${3:?usage: run_priorreach_server.sh PREFUND_FULL WORK_RO V9_DAILY_CSV OUT_ROOT}
OUT_ROOT=${4:?usage: run_priorreach_server.sh PREFUND_FULL WORK_RO V9_DAILY_CSV OUT_ROOT}

HERE=$(cd -- "$(dirname -- "$0")" && pwd)
PYTHON=${PYTHON:-$(command -v python3.14 || command -v python3 || command -v python)}

mkdir -p "$OUT_ROOT"
OUT_ROOT=$(cd -- "$OUT_ROOT" && pwd)

echo "=== [0/3] Record interpreter & run synthetic counterexample unit tests ==="
"$PYTHON" -B -c "import sys; print({'executable': sys.executable, 'python': sys.version.split()[0]})"
"$PYTHON" -B "$HERE/test_priorreach.py"

echo "=== [1/3] Run read-only point-in-time priorreach v10 analysis ==="
"$PYTHON" -B "$HERE/priorreach_report.py" \
    "$PREFUND_FULL" \
    "$WORK_RO" \
    "$V9_DAILY_CSV" \
    "$OUT_ROOT/full_priorreach_report.json" \
    "$OUT_ROOT/priorreach-daily.csv"

echo "=== [2/3] Package strictly non-security receipts ==="
PKG="$OUT_ROOT/export_non_security"
rm -rf "$PKG"
mkdir -p "$PKG"
cp -- "$OUT_ROOT/full_priorreach_report.json" \
      "$OUT_ROOT/priorreach-daily.csv" \
      "$PKG/"
sha256sum "$PKG"/* > "$PKG/SHA256SUMS.txt"

echo "=== [3/3] DONE: priorreach v10 server pipeline succeeded ==="
