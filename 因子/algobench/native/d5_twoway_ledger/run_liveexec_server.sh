#!/usr/bin/env bash
# Reproducible guarded server pipeline for sirui-factor-1221 [liveexec] v4 on sirui-server-wangly.
# Read-only on /tmp/wangly-t0live-1221-r3/data/work; streams narrow 09:35..09:38:06 L2 snapshot & trade
# via Doris ResearchGateway (shared SQL limit=2), zero raw events persisted to disk.
set -euo pipefail

WORK_RO=${1:?usage: run_liveexec_server.sh WORK_RO OUT_ROOT MODE [DAYS_CSV]}
OUT_ROOT=${2:?usage: run_liveexec_server.sh WORK_RO OUT_ROOT MODE [DAYS_CSV]}
MODE=${3:?usage: run_liveexec_server.sh WORK_RO OUT_ROOT MODE [DAYS_CSV]}  # pilot | full
DAYS_CSV=${4:-all}

HERE=$(cd -- "$(dirname -- "$0")" && pwd)
NATIVE=$(cd -- "$HERE/.." && pwd)
REPO=$(cd -- "$HERE/../../../.." && pwd)
LV2_NATIVE="$REPO/lv2_snapshot_workspace/native"
CALENDAR_JSON="$REPO/lv2_snapshot_workspace/src/trading_holidays.json"
PYTHON=${PYTHON:-$(command -v python || command -v python3)}
export SIRUI_DB_NAME=l2
export SIRUI_DB_LOGIN_PATH=l2

mkdir -p "$OUT_ROOT"
OUT_ROOT=$(cd -- "$OUT_ROOT" && pwd)

echo "=== [0/5] Record interpreter & environment ==="
"$PYTHON" -B -c "import sys; print({'executable': sys.executable, 'python': sys.version.split()[0]})"
test -f "$CALENDAR_JSON"

echo "=== [1/5] Verify read-only signed inputs ==="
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

echo "=== [2/5] Build & selftest d5-liveexec (no libpython, no Arrow) ==="
BUILD="$OUT_ROOT/build"
if [ ! -x "$BUILD/d5-liveexec" ]; then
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
    for src in doris_select doris_research_page code_page_groups; do
        "$CXX" -std=c++20 -O2 -pthread -c "$LV2_NATIVE/$src.cpp" -o "$BUILD/$src.o"
    done
    "$CXX" -std=c++20 -O2 -pthread -DD5_PREFUND -DD5_HOLDINGS_AUDIT -DD5_LIVEEXEC_AUDIT \
        -I"$BUILD/source" -c "$HERE/sim.cpp" -o "$BUILD/sim.o"
    "$CXX" -pthread "$BUILD/doris_select.o" "$BUILD/doris_research_page.o" "$BUILD/code_page_groups.o" "$BUILD/sim.o" \
        -lcrypto -o "$BUILD/d5-liveexec"
fi
ldd "$BUILD/d5-liveexec" | tee "$OUT_ROOT/ldd.txt"
if grep -qi libpython "$OUT_ROOT/ldd.txt"; then
    echo "Unexpected libpython dependency" >&2
    exit 1
fi
env -i PATH=/nonexistent "$BUILD/d5-liveexec" --selftest
"$PYTHON" -B "$HERE/test_liveexec_report.py"
sha256sum "$BUILD/d5-liveexec" > "$OUT_ROOT/binary.sha256"
cat "$OUT_ROOT/binary.sha256"

echo "=== [3/5] Run d5-liveexec ($MODE, days=$DAYS_CSV) ==="
FULL="$OUT_ROOT/full"
if [ ! -f "$FULL/grid.cfg" ]; then
    rm -rf "$FULL"
    "$PYTHON" -B "$HERE/prefund_grid.py" "$FULL" "$WORK_RO" grid
fi
mkdir -p "$OUT_ROOT/liveexec"
"$BUILD/d5-liveexec" \
    "$WORK_RO/projection" "$WORK_RO" "$FULL/grid.cfg" "$WORK_RO/d4b.scores" - - \
    "$FULL/daily.csv" 1 --max-date 2025-09-30 --sz-only --prefund-days 308 \
    --liveexec-out "$OUT_ROOT/liveexec" \
    --liveexec-days "$DAYS_CSV" \
    --calendar-json "$CALENDAR_JSON"

if [ "$MODE" = "full" ]; then
    echo "=== [4/5] Verify baseline prefund + build anonymous report ==="
    "$PYTHON" -B "$HERE/prefund_grid.py" "$FULL" "$WORK_RO" check
    "$PYTHON" -B "$HERE/liveexec_report.py" \
        "$OUT_ROOT/liveexec" "$FULL" "$WORK_RO" \
        "$OUT_ROOT/liveexec_summary.json" \
        "$OUT_ROOT/liveexec_daily.csv"

    echo "=== [5/5] Package strictly non-security receipts ==="
    PKG="$OUT_ROOT/export_non_security"
    rm -rf "$PKG"
    mkdir -p "$PKG"
    cp -- "$OUT_ROOT/binary.sha256" \
          "$OUT_ROOT/liveexec_summary.json" \
          "$OUT_ROOT/liveexec_daily.csv" \
          "$FULL/d5a-metrics.json" \
          "$PKG/"
    mv "$PKG/d5a-metrics.json" "$PKG/full_verify_metrics.json"
    sha256sum "$PKG"/* > "$PKG/SHA256SUMS.txt"
fi
echo "=== DONE: liveexec v4 ($MODE) succeeded ==="
