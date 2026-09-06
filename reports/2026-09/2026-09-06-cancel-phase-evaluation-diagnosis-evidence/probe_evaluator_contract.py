import sys,json,time
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/'scripts'))
from evaluate_open5m_cancel_phase_2026h1 import evaluate_run
r=Path('/home/wangly/hdd-store/outputs/sirui/published/open5m-cancel-phase-2024-2026q2/open5m-cancel-phase-2024-2026q2-e4f11f940374-20260905T122117Z')
t=time.perf_counter()
try:
 evaluate_run(r/'panel',r/'nonexistent-diagnostic-labels',Path('/tmp/nonexistent-phase-evaluation-output'))
 result={'unexpected_success':True}
except Exception as e:
 result={'exception_type':type(e).__name__,'message':str(e),'wall_seconds':time.perf_counter()-t,'input':str(r/'panel'),'business_revision':json.loads((r/'panel/run_manifest.json').read_text())['revision']}
print(json.dumps(result))
out=Path('/home/wangly/hdd-store/outputs/sirui/diagnostics/2026-09-06-label-performance/evaluator-contract-probe.json')
out.write_text(json.dumps(result,indent=2)+'\n')
