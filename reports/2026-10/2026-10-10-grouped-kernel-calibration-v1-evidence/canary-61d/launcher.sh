#!/usr/bin/env bash
set -euo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
r=/home/wangly/hdd-store/outputs/sirui/published/grouped-kernel-calibration/szse-v1-5e1b5cf9-20261009T160920Z/canary-61d
export SIRUI_TASK_SCRATCH="$SIRUI_SCRATCH_ROOT/grouped-kernel-calibration/szse-v1-5e1b5cf9-20261009T160920Z/canary-61d"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONUNBUFFERED=1
test "$(git rev-parse HEAD)" = 5e1b5cf9f0587597522adfb58eb07a9ff5f0e220
test -z "$(git status --porcelain=v1 --untracked-files=all)"
mapfile -t calendar < 因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt
dates=()
for ((i=0; i<${#calendar[@]}; i+=10)); do dates+=("${calendar[i]}"); done
test "${#dates[@]}" = 61
python scripts/run_guarded.py --name kernel-v1-61d-20261009T160920Z --memory-max 100G --manifest-out "$r/guard_manifest.json" --log "$r/formal.log" --lock-name heavy_task --watchdog-timeout 7200 --watchdog-check-interval 30 --watchdog-path "$r/progress.json" --watchdog-cpu-progress -- python scripts/run_grouped_kernel_calibration.py --config 因子/algobench/configs/grouped_kernel_calibration_szse_v1.yaml --precheck-run-root /home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z --output-root "$r" --expected-revision 5e1b5cf9f0587597522adfb58eb07a9ff5f0e220 --progress-path "$r/progress.json" --dates "${dates[@]}"
