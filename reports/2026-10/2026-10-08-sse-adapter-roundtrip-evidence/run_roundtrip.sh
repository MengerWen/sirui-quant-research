#!/usr/bin/env bash
# usage: run_roundtrip.sh <orig|rt|rt-c62|rt-c62-fixed|rt-off1|rt-tv|rt-tv1s-fix10|rt-tv-fix10|rt-tv100ms-fix1s> <YYYY-MM-DD>
#   orig          production path in the experiment copy (no transform)
#   rt            SZSE -> SSE publication -> SSE adapter, clock not compressed
#   rt-c62        publication clock compressed to 0.62, adapter does not rescale
#   rt-c62-fixed  publication clock compressed to 0.62, adapter rescales by 1/0.62
#   rt-off1       as rt, orders executed on entry priced one tick beyond their worst execution
#   rt-tv         publication clock compressed per 10 s bucket by the measured SSE/SZSE rate ratio,
#                 adapter rescales by one per-day factor (1 / window mean ratio)
#   rt-tv1s-fix10 clock compressed per 1 s bucket; adapter corrects with 10 s bucket scales
#   rt-tv-fix10   clock compressed per 10 s bucket; adapter corrects with the same 10 s scales
#   rt-tv100ms-fix1s clock compressed per 100 ms bucket; adapter corrects with 1 s bucket scales
set -euo pipefail
VARIANT=$1; DAY=$2
B=/home/wenjie/.cache/sse-adapter-roundtrip-20261008
D=$B/src
PY=/home/wenjie/.cache/sirui-f40/python-runtime-cp314-20260911-r02/bin/python
REV=$(git -C $D rev-parse HEAD)
TAG=${VARIANT}-${DAY}
OUT=/home/wenjie/hdd-store/outputs/sirui/sse-adapter-roundtrip-20261008/$TAG
SCR=/home/wenjie/hdd-store/scratch/sirui/sse-adapter-roundtrip-20261008/$TAG
mkdir -p "$OUT" "$SCR"
ENVV=(env SIRUI_SSE_ROUNDTRIP_LOG=$B/roundtrip-$TAG.jsonl SIRUI_SSE_VISIBILITY_MASK_LOG=$B/mask-$TAG.jsonl)
case $VARIANT in
  orig) ;;
  rt) ENVV+=(SIRUI_SSE_ROUNDTRIP=1 SIRUI_SSE_VISIBILITY_MASK=1) ;;
  rt-c62) ENVV+=(SIRUI_SSE_ROUNDTRIP=1 SIRUI_SSE_VISIBILITY_MASK=1 SIRUI_SSE_ROUNDTRIP_COMPRESS=0.62 SIRUI_SSE_ROUNDTRIP_CLOCK=0.5) ;;
  rt-c62-fixed) ENVV+=(SIRUI_SSE_ROUNDTRIP=1 SIRUI_SSE_VISIBILITY_MASK=1 SIRUI_SSE_ROUNDTRIP_COMPRESS=0.62) ;;
  rt-off1) ENVV+=(SIRUI_SSE_ROUNDTRIP=1 SIRUI_SSE_VISIBILITY_MASK=1 SIRUI_SSE_ROUNDTRIP_PRICE_OFFSET_TICKS=1) ;;
  rt-tv) ENVV+=(SIRUI_SSE_ROUNDTRIP=1 SIRUI_SSE_VISIBILITY_MASK=1 SIRUI_SSE_ROUNDTRIP_CLOCK_PROFILE=$B/clock-profile-$DAY.json) ;;
  rt-tv1s-fix10) ENVV+=(SIRUI_SSE_ROUNDTRIP=1 SIRUI_SSE_VISIBILITY_MASK=1 SIRUI_SSE_ROUNDTRIP_CLOCK_PROFILE=$B/clock-profile-1s-$DAY.json SIRUI_SSE_ROUNDTRIP_ADAPTER_PROFILE=$B/adapter-profile-10s-$DAY.json) ;;
  rt-tv100ms-fix1s) ENVV+=(SIRUI_SSE_ROUNDTRIP=1 SIRUI_SSE_VISIBILITY_MASK=1 SIRUI_SSE_ROUNDTRIP_CLOCK_PROFILE=$B/clock-profile-100ms-$DAY.json SIRUI_SSE_ROUNDTRIP_ADAPTER_PROFILE=$B/adapter-profile-1s-$DAY.json) ;;
  rt-tv-fix10) ENVV+=(SIRUI_SSE_ROUNDTRIP=1 SIRUI_SSE_VISIBILITY_MASK=1 SIRUI_SSE_ROUNDTRIP_CLOCK_PROFILE=$B/clock-profile-$DAY.json SIRUI_SSE_ROUNDTRIP_ADAPTER_PROFILE=$B/adapter-profile-10s-$DAY.json) ;;
  *) echo "unknown variant $VARIANT" >&2; exit 2 ;;
esac
cd $D
export SIRUI_VENV=
source $D/scripts/server-env.sh
exec $PY scripts/run_guarded.py --memory-max 100G --lock-name heavy_task --watchdog-timeout 900 --watchdog-check-interval 30 \
  --watchdog-cpu-progress --watchdog-path $OUT \
  --name sse-roundtrip-$TAG --manifest-out $B/guard-$TAG.path --log $B/business-$TAG.log -- \
  "${ENVV[@]}" $PY scripts/run_open5m_raw_bank.py \
  --config $D/因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml \
  --runtime-parameters /home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-b086eab-r19/runtime_parameters.json \
  --output-root $OUT --scratch-root $SCR --expected-revision $REV --date $DAY \
  --local-temp-root /home/wenjie/.cache/sirui-f40/sse-roundtrip-$TAG --local-spool-root /tmp/sirui-sse-roundtrip-$TAG \
  --extract-workers 8 --compute-workers 16 --compute-queue-depth 24 --parser-threads 1 --materialized-day-limit 1 \
  --execution-variant optimized --local-derived-scratch --compute-memory-budget-gib 80 \
  --compute-memory-bytes-per-input-row 20000 --publication-workers 16 --release-worker-memory \
  --worker-reclaim-threshold-mib 1536 --f40-candidate-spool --streaming-dispatch-after-extraction --compress-day-manifests
