#!/usr/bin/env python3
"""Run one frozen Development batch without restricted-label capability."""
from __future__ import annotations
import argparse, json, sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.ml.artifacts import atomic_write_json
from algobench.ml.contracts import ContractError, load_contract_bundle, logical_hash
from algobench.ml.runner import DEVELOPMENT_BATCHES

def main()->int:
 p=argparse.ArgumentParser(); p.add_argument('--batch',choices=DEVELOPMENT_BATCHES,required=True); p.add_argument('--config',type=Path,required=True); p.add_argument('--output-root',type=Path,required=True); p.add_argument('--scratch-root',type=Path,required=True); p.add_argument('--fixture-result',type=Path); a=p.parse_args()
 try:
  bundle=load_contract_bundle(a.config.parent); a.output_root.mkdir(parents=True,exist_ok=False); a.scratch_root.mkdir(parents=True,exist_ok=True)
  payload=json.loads(a.fixture_result.read_text(encoding='utf8')) if a.fixture_result else {'status':'implementation_canary','candidates':[],'development_oof':[]}
  result={'schema_version':'intraday_ml_development_result_v1','stage':'development','batch':a.batch,'config_hash':logical_hash(bundle[a.config.stem]),'restricted_label_roles_opened':[],'payload':payload}
  atomic_write_json(a.output_root/'DEVELOPMENT_RESULT.json',result); return 0
 except (ContractError,OSError,ValueError) as e: print(str(e),file=sys.stderr); return 2
if __name__=='__main__': raise SystemExit(main())
