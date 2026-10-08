#!/usr/bin/env bash
# usage: run_variant.sh <orig|masked> <YYYY-MM-DD> [diagnostic-stock]
set -euo pipefail
VARIANT=$1; DAY=$2; STOCK=${3:-}
B=/home/wenjie/.cache/sse-oldfactor-visibility-20261007
D=$B/src
PY=/home/wenjie/.cache/sirui-f40/python-runtime-cp314-20260911-r02/bin/python
REV=$(git -C $D rev-parse HEAD)
TAG=${VARIANT}-${DAY}${STOCK:+-$STOCK}
OUT=/home/wenjie/hdd-store/outputs/sirui/old-factor-sse-visibility-20261007/$TAG
SCR=/home/wenjie/hdd-store/scratch/sirui/old-factor-sse-visibility-20261007/$TAG
mkdir -p "$OUT" "$SCR"
ENVV=()
if [ "$VARIANT" = masked ]; then ENVV=(env SIRUI_SSE_VISIBILITY_MASK=1 SIRUI_SSE_VISIBILITY_MASK_LOG=$B/mask-stats-$TAG.jsonl); fi
EXTRA=()
if [ -n "$STOCK" ]; then EXTRA=(--diagnostic-stock $STOCK); fi
cd $D
export SIRUI_VENV=
source $D/scripts/server-env.sh
exec $PY scripts/run_guarded.py --memory-max 100G --lock-name heavy_task --watchdog-timeout 900 --watchdog-check-interval 30 \
  --watchdog-cpu-progress --watchdog-path $OUT \
  --name oldfactor-sse-visibility-$TAG --manifest-out $B/guard-$TAG.path --log $B/business-$TAG.log -- \
  "${ENVV[@]}" $PY scripts/run_open5m_raw_bank.py \
  --config $D/因子/algobench/configs/formal_scoring_open5m_raw_bank_v1.yaml \
  --runtime-parameters /home/wenjie/hdd-store/outputs/sirui/calibration-benchmarks/frozen-parameters-200-b086eab-r19/runtime_parameters.json \
  --output-root $OUT --scratch-root $SCR --expected-revision $REV --date $DAY "${EXTRA[@]}" \
  --local-temp-root /home/wenjie/.cache/sirui-f40/sse-visibility-$TAG --local-spool-root /tmp/sirui-sse-visibility-$TAG \
  --extract-workers 8 --compute-workers 16 --compute-queue-depth 24 --parser-threads 1 --materialized-day-limit 1 \
  --execution-variant optimized --local-derived-scratch --compute-memory-budget-gib 80 \
  --compute-memory-bytes-per-input-row 20000 --publication-workers 16 --release-worker-memory \
  --worker-reclaim-threshold-mib 1536 --f40-candidate-spool --streaming-dispatch-after-extraction --compress-day-manifests
