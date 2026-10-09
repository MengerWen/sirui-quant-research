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
python scripts/run_guarded.py --name gc-remaining-01c7e85b --memory-max 100G --manifest-out "$R/performance/remaining-guard.pointer" --log "$R/performance/remaining-formal.log" --lock-name heavy_task --watchdog-timeout 7200 --watchdog-check-interval 30 --watchdog-path "$R/progress.json" --watchdog-cpu-progress -- python scripts/run_grouped_calibration_precheck_l2.py --run-root "$R" --scratch-root "$S" --reference-root "$SIRUI_OUTPUT_ROOT/algobench" --revision 01c7e85b812f94605ccfca32a641f56ad6354008 --phase remaining --parser-threads 8
cp "$(cat "$R/performance/remaining-guard.pointer")" "$R/guard_manifest.json"
