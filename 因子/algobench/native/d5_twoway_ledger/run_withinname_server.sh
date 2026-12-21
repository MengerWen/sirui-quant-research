#!/usr/bin/env bash
# Reproducible guarded server pipeline for sirui-factor-1221 [withinname] v28 on sirui-server-wangly.
# Strictly read-only on SHA-verified Dev inputs and A3 four-scale ledgers (v12 exitcapacity + v8 cashbridge).
# Zero re-simulation, zero C++ rebuild, zero new SQL, zero security IDs exported locally (<= 2.0 MiB).
set -euo pipefail

WORK_RO=${1:?usage: run_withinname_server.sh WORK_RO CB_DIR EC_DIR OUT_ROOT}
CB_DIR=${2:?usage: run_withinname_server.sh WORK_RO CB_DIR EC_DIR OUT_ROOT}
EC_DIR=${3:?usage: run_withinname_server.sh WORK_RO CB_DIR EC_DIR OUT_ROOT}
OUT_ROOT=${4:?usage: run_withinname_server.sh WORK_RO CB_DIR EC_DIR OUT_ROOT}

HERE=$(cd -- "$(dirname -- "$0")" && pwd)
PYTHON=${PYTHON:-$(command -v python3.14 || command -v python3 || command -v python)}

mkdir -p "$OUT_ROOT"
OUT_ROOT=$(cd -- "$OUT_ROOT" && pwd)

echo "=== [0/4] Record interpreter & verify signed Dev inputs ==="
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

echo "=== [1/4] Run synthetic counterexamples & direct dense matrix tests ==="
"$PYTHON" -B "$HERE/test_withinname.py"
"$PYTHON" -B "$HERE/test_recenthead.py"

echo "=== [2/4] Strictly read-only 64d pilot gate (40d warmup + 24d eval) ==="
"$PYTHON" -B "$HERE/withinname_report.py" \
    "$WORK_RO" "$CB_DIR/full" "$EC_DIR/full" \
    pilot64 "$OUT_ROOT/pilot64_withinname_report.json" -

echo "=== [3/4] Strictly read-only 308d full run (independent ready_268 / first_114 / second_154) ==="
"$PYTHON" -B "$HERE/withinname_report.py" \
    "$WORK_RO" "$CB_DIR/full" "$EC_DIR/full" \
    full "$OUT_ROOT/full_withinname_report.json" "$OUT_ROOT/withinname-daily.csv"

echo "=== [4/4] Package strictly non-security lossless-gzip receipts (<= 2.0 MiB cap) ==="
PKG="$OUT_ROOT/export_non_security"
rm -rf "$PKG"
mkdir -p "$PKG"
cp -- "$OUT_ROOT/withinname-daily.csv.gz" "$PKG/"
gzip -9 -c "$OUT_ROOT/pilot64_withinname_report.json" > "$PKG/pilot64_withinname_report.json.gz"
gzip -9 -c "$OUT_ROOT/full_withinname_report.json" > "$PKG/full_withinname_report.json.gz"
sha256sum "$OUT_ROOT/pilot64_withinname_report.json" "$OUT_ROOT/full_withinname_report.json" "$OUT_ROOT/withinname-daily.csv" "$PKG"/* > "$PKG/SHA256SUMS.txt"
du -sb "$PKG"
ls -la "$PKG"

echo "=== DONE: withinname v28 server pipeline succeeded ==="
