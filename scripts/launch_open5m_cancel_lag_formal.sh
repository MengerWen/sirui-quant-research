#!/usr/bin/env bash
set -Eeuo pipefail

: "${RUN_ID:?RUN_ID is required}"
: "${RUN_ROOT:?RUN_ROOT is required}"
: "${SCRATCH_ROOT:?SCRATCH_ROOT is required}"
: "${BUSINESS_REVISION:?BUSINESS_REVISION is required}"
: "${APPROVED_TIMEOUT:?APPROVED_TIMEOUT is required}"

REPO_ROOT="${REPO_ROOT:-/home/wenjie/src/sirui-quant-research}"
cd "${REPO_ROOT}"
# shellcheck disable=SC1091
source scripts/server-env.sh
PYTHON="${SIRUI_VENV}/bin/python"
CONFIG="因子/algobench/configs/open5m_cancel_lag_2026h1_v1.yaml"
REPORT="${RUN_ROOT}/report/open5m_cancel_lag_2026h1.md"

test "$(git rev-parse HEAD)" = "${BUSINESS_REVISION}"
test -z "$(git status --porcelain=v1)"
mkdir -p "${RUN_ROOT}/progress" "${SCRATCH_ROOT}"

set +e
"${PYTHON}" scripts/run_guarded.py \
  --name "${RUN_ID}" \
  --memory-max 100G \
  --manifest-pointer --manifest-out "${RUN_ROOT}/guard_manifest.json" \
  --log "${RUN_ROOT}/formal.log" \
  --lock-name heavy_task \
  --watchdog-timeout "${APPROVED_TIMEOUT}" \
  --watchdog-check-interval 30 \
  --watchdog-path "${RUN_ROOT}/progress/completed_dates.json" \
  --watchdog-cpu-progress \
  -- "${PYTHON}" -u scripts/run_open5m_cancel_lag.py \
    --config "${CONFIG}" \
    --output-root "${RUN_ROOT}" \
    --scratch-root "${SCRATCH_ROOT}" \
    --start 2026-01-05 \
    --end 2026-06-30 \
    --extract-workers 2 \
    --compute-workers 16 \
    --compute-queue-depth 32 \
    --parser-threads 4 \
    --materialized-day-limit 2 \
    --progress-hot-root /tmp/sirui-open5m-cancel-lag-progress \
    --progress-path "${RUN_ROOT}/progress/completed_dates.json" \
    --execute
guard_rc=$?
set -e

if (( guard_rc != 0 )); then
  printf 'guarded business run failed with exit code %s\n' "${guard_rc}" >&2
  exit "${guard_rc}"
fi

"${PYTHON}" scripts/render_open5m_cancel_lag_report.py \
  --output-root "${RUN_ROOT}"
"${PYTHON}" scripts/build_open5m_cancel_lag_result.py \
  --output-root "${RUN_ROOT}" \
  --business-revision "${BUSINESS_REVISION}" \
  --run-id "${RUN_ID}" \
  --guard-manifest "${RUN_ROOT}/guard_manifest.json" \
  --report "${REPORT}"
