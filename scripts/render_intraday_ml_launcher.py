#!/usr/bin/env python3
"""Render an auditable guarded launcher from a fixed stage allowlist."""
from __future__ import annotations
import argparse,shlex,sys
from pathlib import Path
STAGES={
'source_preflight':('scripts/build_intraday_ml_dataset.py',['--mode','preflight'],600),'dataset_build':('scripts/build_intraday_ml_dataset.py',['--mode','build'],1800),'protocol_core':('scripts/run_intraday_ml_development.py',['--batch','protocol_core'],900),'raw_linear':('scripts/run_intraday_ml_development.py',['--batch','raw_linear'],3600),'structural_predictive':('scripts/run_intraday_ml_development.py',['--batch','structural_predictive'],3600),'nonlinear':('scripts/run_intraday_ml_development.py',['--batch','nonlinear'],7200),'advanced_sparse':('scripts/run_intraday_ml_development.py',['--batch','advanced_sparse'],7200),'autoencoder':('scripts/run_intraday_ml_development.py',['--batch','autoencoder'],7200),'structural_diagnosis':('scripts/run_intraday_ml_development.py',['--batch','structural_diagnosis'],7200),'combinations_portfolios':('scripts/run_intraday_ml_development.py',['--batch','combinations_portfolios'],3600),'attribution':('scripts/run_intraday_ml_development.py',['--batch','attribution'],7200),'pbo':('scripts/build_intraday_ml_pbo.py',[],1800),'freeze':('scripts/freeze_intraday_ml_design.py',[],600),'final_prediction':('scripts/generate_intraday_ml_final_predictions.py',[],7200),'final_evaluation':('scripts/evaluate_intraday_ml_final_test.py',[],1800),'result_build':('scripts/build_intraday_ml_result.py',[],600),'validate':('scripts/validate_intraday_ml_outputs.py',[],600)}
def main()->int:
 p=argparse.ArgumentParser(); p.add_argument('--stage',choices=STAGES,required=True); p.add_argument('--expected-revision',required=True); p.add_argument('--study-root',type=Path,required=True); p.add_argument('--run-root',type=Path,required=True); p.add_argument('--config',type=Path,required=True); p.add_argument('--output',type=Path,required=True); a=p.parse_args(); script,argv,timeout=STAGES[a.stage]; q=shlex.quote
 text=f'''#!/usr/bin/env bash
set -euo pipefail
cd /home/wenjie/src/sirui-quant-research
EXPECTED_REVISION={q(a.expected_revision)}
STUDY_ROOT={q(str(a.study_root))}
RUN_ROOT={q(str(a.run_root))}
OUTPUT_ROOT="$RUN_ROOT/output"
RUN_SCRATCH_ROOT="/home/wenjie/hdd-store/scratch/sirui/open5m-ml/$(basename "$STUDY_ROOT")/$(basename "$RUN_ROOT")"
ML_PYTHON="$STUDY_ROOT/runtime/venv/bin/python"
test "$(git rev-parse HEAD)" = "$EXPECTED_REVISION"
test -z "$(git status --porcelain=v1)"
exec "$ML_PYTHON" scripts/run_guarded.py --name "$(basename "$RUN_ROOT")" --memory-max 100G --manifest-out "$RUN_ROOT/guard_manifest.json" --log "$RUN_ROOT/formal.log" --lock-name heavy_task --watchdog-timeout {timeout} --watchdog-check-interval 30 --watchdog-path "$RUN_ROOT/progress/{a.stage}.json" --watchdog-cpu-progress -- "$ML_PYTHON" {q(script)} {' '.join(q(x) for x in argv)} --config {q(str(a.config))} --output-root "$OUTPUT_ROOT" --scratch-root "$RUN_SCRATCH_ROOT"
'''; a.output.parent.mkdir(parents=True,exist_ok=True); a.output.write_text(text,encoding='utf8',newline='\n'); return 0
if __name__=='__main__': raise SystemExit(main())
