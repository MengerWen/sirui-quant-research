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
CONFIG="因子/algobench/configs/l2_three_second_gate_audit_2024_2026q2_v1.yaml"

test "$(git rev-parse HEAD)" = "${BUSINESS_REVISION}"
test -z "$(git status --porcelain=v1)"
mkdir -p "${RUN_ROOT}/progress" "${SCRATCH_ROOT}"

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
  -- "${PYTHON}" -u scripts/run_l2_three_second_gate_audit.py \
    --config "${CONFIG}" \
    --output-root "${RUN_ROOT}" \
    --scratch-root "${SCRATCH_ROOT}" \
    --start 2024-01-02 \
    --end 2026-06-30 \
    --progress-path "${RUN_ROOT}/progress/completed_dates.json" \
    --execute
