#!/usr/bin/env bash
set -euo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
export PYTHONPYCACHEPREFIX=/tmp/wangly-gc-bf500fe2-20261008T155000Z-pycache
R=/home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/szse-601d-01c7e85b-p8-20261008T174326Z
python scripts/build_grouped_calibration_precheck_panel.py --run-root "$R" --days 2024-12-30 2025-04-02 > "$R/performance/panel-canary.log" 2>&1
for mode in parallel serial; do
if [ "$mode" = parallel ]; then export SIRUI_PRECHECK_ANALYSIS_WORKERS=16 SIRUI_PRECHECK_FIT_WORKERS=16; else export SIRUI_PRECHECK_ANALYSIS_WORKERS=1 SIRUI_PRECHECK_FIT_WORKERS=1; fi
python scripts/run_guarded.py --name "gc-canary-$mode-01c7e85b" --memory-max 100G --manifest-out "$R/performance/analysis-$mode-guard.pointer" --log "$R/performance/analysis-$mode-formal.log" --lock-name heavy_task --watchdog-timeout 7200 --watchdog-check-interval 30 --watchdog-path "$R/canary_$mode/progress.json" --watchdog-cpu-progress -- python scripts/run_grouped_calibration_precheck_analysis.py --run-root "$R" --output "$R/canary_$mode" --config 因子/algobench/configs/grouped_calibration_precheck_szse_601_v1.yaml --revision 01c7e85b812f94605ccfca32a641f56ad6354008 --canary
cp "$(cat "$R/performance/analysis-$mode-guard.pointer")" "$R/performance/analysis-$mode-guard.json"
done
python - "$R" <<'PROOF'
from pathlib import Path
import json,sys,pandas as pd,numpy as np
r=Path(sys.argv[1]); checks=[]; audits=[]
for mode in ['parallel','serial']:
 g=json.loads((r/f'performance/analysis-{mode}-guard.json').read_text());assert g['exit_code']==0 and not g['killed_by_guard'] and not g['watchdog']['triggered'] and g['scope']['events_delta']['oom']==0
for file in sorted((r/'canary_serial/tables').glob('*.parquet')):
 a=pd.read_parquet(file); b=pd.read_parquet(r/'canary_parallel/tables'/file.name)
 timing=[c for c in a if c=='seconds']
 for column in timing:
  audit=pd.DataFrame({'table':file.stem,'row':range(len(a)),'column':column,'serial':a[column],'parallel':b[column]});audits.append(audit)
 a=a.drop(columns=timing);b=b.drop(columns=timing)
 solver=file.stem in ['coefficients','coefficient_stability','prediction_fits','prediction_scores','predictions']
 pd.testing.assert_frame_equal(a,b,check_exact=not solver,atol=1e-9,rtol=0)
 checks.append({'table':file.stem,'rows':len(a),'science_equal':True,'tolerance':1e-9 if solver else 0,'separate_audit_columns':timing})
assert len(checks)==21
pd.concat(audits,ignore_index=True).to_parquet(r/'performance/final-analysis-timing-differences.parquet',index=False)
proof={'revision':'01c7e85b812f94605ccfca32a641f56ad6354008','panel_sha256':json.loads((r/'panel/manifest.json').read_text())['sha256'],'checks':checks,'status':'passed'}
(r/'performance/final-analysis-output-comparison.json').write_text(json.dumps(proof,indent=2)+'\n')
gp=r/'performance/timing_gate.json';gate=json.loads(gp.read_text());gate['canary_correctness_passed']=True;gp.write_text(json.dumps(gate,indent=2)+'\n')
print(json.dumps({'analysis_science_tables_passed':len(checks)}),flush=True)
PROOF
