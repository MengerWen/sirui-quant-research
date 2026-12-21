#!/usr/bin/env bash
# Reproducible guarded read-only server pipeline for sirui-factor-1221 [profitbreadth] v9 on sirui-server-wangly.
# Strictly read-only on prefund baseline, cashbridge full ledgers, and /tmp/wangly-t0live-1221-r3/data/work.
# Writes ONLY inside caller-provided isolated temp directory ($OUT_ROOT).
set -euo pipefail

PREFUND_FULL=${1:?usage: run_profitbreadth_server.sh PREFUND_FULL CASHBRIDGE_FULL WORK_RO OUT_ROOT}
CASHBRIDGE_FULL=${2:?usage: run_profitbreadth_server.sh PREFUND_FULL CASHBRIDGE_FULL WORK_RO OUT_ROOT}
WORK_RO=${3:?usage: run_profitbreadth_server.sh PREFUND_FULL CASHBRIDGE_FULL WORK_RO OUT_ROOT}
OUT_ROOT=${4:?usage: run_profitbreadth_server.sh PREFUND_FULL CASHBRIDGE_FULL WORK_RO OUT_ROOT}

HERE=$(cd -- "$(dirname -- "$0")" && pwd)
PYTHON=${PYTHON:-$(command -v python3.14 || command -v python3 || command -v python)}

mkdir -p "$OUT_ROOT"
OUT_ROOT=$(cd -- "$OUT_ROOT" && pwd)

echo "=== [0/3] Record interpreter & run unit tests ==="
"$PYTHON" -B -c "import sys; print({'executable': sys.executable, 'python': sys.version.split()[0]})"
"$PYTHON" -B "$HERE/test_profitbreadth.py"

echo "=== [1/3] Run read-only 3-arm bridge & exact stock-level T0 lot PnL breadth ==="
"$PYTHON" -B "$HERE/profitbreadth_report.py" \
    "$PREFUND_FULL" \
    "$CASHBRIDGE_FULL" \
    "$WORK_RO" \
    "$OUT_ROOT/full_profitbreadth_report.json" \
    "$OUT_ROOT/profitbreadth-daily.csv"

echo "=== [2/3] Package strictly non-security receipts ==="
PKG="$OUT_ROOT/export_non_security"
rm -rf "$PKG"
mkdir -p "$PKG"
cp -- "$OUT_ROOT/full_profitbreadth_report.json" \
      "$OUT_ROOT/profitbreadth-daily.csv" \
      "$PKG/"
sha256sum "$PKG"/* > "$PKG/SHA256SUMS.txt"

echo "=== [3/3] DONE: profitbreadth v9 server pipeline succeeded ==="
