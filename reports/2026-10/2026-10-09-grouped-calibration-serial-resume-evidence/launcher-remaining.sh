#!/usr/bin/env bash
set -euo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
export SIRUI_COMPUTE_WORKERS=16
export SIRUI_COMPUTE_QUEUE_DEPTH=32
export SIRUI_EXTRACT_WORKERS=2
export SIRUI_PARSER_THREADS_PER_STREAM=8
export SIRUI_MATERIALIZED_DAY_LIMIT=2
export SIRUI_CPU_QUOTA=16
export PYTHONPYCACHEPREFIX=/tmp/wangly-gc-bf500fe2-20261008T155000Z-pycache
export SIRUI_PRECHECK_ANALYSIS_WORKERS=16
export SIRUI_PRECHECK_FIT_WORKERS=16
export SIRUI_CALIBRATION_HOT_ROOT=/tmp/wangly-gc-serial-resume-20261009T022624Z-hot
test "$(git rev-parse HEAD)" = 53bb0b4099eeeb38d901a65918e597dd504047df
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain=v1 --untracked-files=all)"
python scripts/run_guarded.py --name gc-remaining-01c7e85b-serial-resume-20261009T022624Z --memory-max 100G --manifest-out /home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z/performance/serial-resume-20261009T022624Z-remaining-guard.pointer --log /home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z/performance/remaining-formal.log --lock-name heavy_task --watchdog-timeout 7200 --watchdog-check-interval 30 --watchdog-path /home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z/progress.json --watchdog-cpu-progress -- python scripts/run_grouped_calibration_precheck_l2.py --run-root /home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z --scratch-root /home/wangly/hdd-store/scratch/sirui/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z --reference-root /home/wangly/hdd-store/outputs/sirui/algobench --revision 01c7e85b812f94605ccfca32a641f56ad6354008 --checkout-revision 53bb0b4099eeeb38d901a65918e597dd504047df --resume --phase remaining --parser-threads 8
cp "$(cat /home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z/performance/serial-resume-20261009T022624Z-remaining-guard.pointer)" /home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z/performance/serial-resume-20261009T022624Z-remaining-guard.json
