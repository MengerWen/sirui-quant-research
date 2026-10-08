#!/usr/bin/env bash
set -euo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
export PYTHONPYCACHEPREFIX=/tmp/wangly-gc-bf500fe2-20261008T155000Z-pycache
export SIRUI_PRECHECK_ANALYSIS_WORKERS=16 SIRUI_PRECHECK_FIT_WORKERS=16
R=/home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z
S=/home/wangly/hdd-store/scratch/sirui/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z
test "$(git branch --show-current)" = main
test "$(git rev-parse HEAD)" = 01c7e85b812f94605ccfca32a641f56ad6354008
test -z "$(git status --porcelain=v1 --untracked-files=all)"
mapfile -t DAYS < 因子/algobench/configs/open5m_calibration_dates_full_2024_2026q2_v1.txt
python scripts/build_grouped_calibration_precheck_panel.py --run-root "$R" --days "${DAYS[@]}" > "$R/performance/panel-full.log" 2>&1
python scripts/run_guarded.py --name gc-analysis-full-01c7e85b --memory-max 100G --manifest-out "$R/performance/analysis-full-guard.pointer" --log "$R/performance/analysis-full-formal.log" --lock-name heavy_task --watchdog-timeout 7200 --watchdog-check-interval 30 --watchdog-path "$R/progress.json" --watchdog-cpu-progress -- python scripts/run_grouped_calibration_precheck_analysis.py --run-root "$R" --config 因子/algobench/configs/grouped_calibration_precheck_szse_601_v1.yaml --revision 01c7e85b812f94605ccfca32a641f56ad6354008 --acceptance "$R/performance/full-analysis-acceptance.json"
cp "$(cat "$R/performance/analysis-full-guard.pointer")" "$R/performance/analysis-full-guard.json"
