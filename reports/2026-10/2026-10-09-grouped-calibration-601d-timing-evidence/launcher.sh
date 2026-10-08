#!/usr/bin/env bash
set -euo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
export PYTHONPYCACHEPREFIX=/tmp/wangly-gc-bf500fe2-20261008T155000Z-pycache
export SIRUI_PRECHECK_ANALYSIS_WORKERS=16
export SIRUI_PRECHECK_FIT_WORKERS=16
R=/home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z
S=/home/wangly/hdd-store/scratch/sirui/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z
for phase in normal extreme; do
/usr/bin/time -f '%e %U %S %M' -o "$R/performance/$phase-guard-time.txt" python scripts/run_guarded.py --name "gc-$phase-01c7e85b" --memory-max 100G --manifest-out "$R/performance/$phase-guard.pointer" --log "$R/performance/$phase-formal.log" --lock-name heavy_task --watchdog-timeout 7200 --watchdog-check-interval 30 --watchdog-path "$R/progress.json" --watchdog-cpu-progress -- python scripts/run_grouped_calibration_precheck_l2.py --run-root "$R" --scratch-root "$S" --reference-root "$SIRUI_OUTPUT_ROOT/algobench" --revision 01c7e85b812f94605ccfca32a641f56ad6354008 --phase "$phase" --parser-threads 8
cp "$(cat "$R/performance/$phase-guard.pointer")" "$R/performance/$phase-guard.json"
python - "$R" "$phase" <<'GATE'
from pathlib import Path
import json,sys
r=Path(sys.argv[1]);phase=sys.argv[2];g=json.loads((r/'performance'/f'{phase}-guard.json').read_text());u=g['resource_usage'];assert g['exit_code']==0 and not g['killed_by_guard'] and not g['watchdog']['triggered'];assert g['scope']['events_delta']['oom']==0
p=json.loads((r/'performance/l2_stage.json').read_text());gp=r/'performance/timing_gate.json';gate=json.loads(gp.read_text()) if gp.exists() else {'revision':p['revision'],'runtime':p['runtime']}
assert u['wall_seconds']<=(50 if phase=='normal' else 90)
if phase=='extreme':assert u['memory_peak_bytes']<=80*2**30
gate.update({phase+'_passed':True,phase+'_guard_wall_seconds':u['wall_seconds'],phase+'_peak_bytes':u['memory_peak_bytes']})
if phase=='extreme':
 m=json.loads((r/'run_manifest.json').read_text());project=gate['normal_guard_wall_seconds']*600+u['wall_seconds'];gate.update(l2_extrapolation_seconds=project,l2_extrapolation_passed=project<=m['timing_budget_defaults']['l2_seconds'])
gp.write_text(json.dumps(gate,indent=2)+chr(10));print(json.dumps({'phase':phase,'wall':u['wall_seconds'],'peak_GiB':u['memory_peak_bytes']/2**30}),flush=True)
GATE
done
cp "$R/performance/normal-guard.json" "$R/guard_manifest.json"
cp "$R/performance/normal-formal.log" "$R/formal.log"
