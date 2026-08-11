#!/usr/bin/env python3
"""Evaluate sealed Final predictions after automatic capability review."""
from __future__ import annotations
import argparse,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.ml.artifacts import atomic_write_json
from algobench.ml.runner import evaluate_final_test
def main()->int:
 p=argparse.ArgumentParser(); p.add_argument('--freeze',type=Path,required=True); p.add_argument('--sealed-predictions',type=Path,required=True); p.add_argument('--access-review',type=Path,required=True); p.add_argument('--daily-rankic',type=Path,required=True); p.add_argument('--output-root',type=Path,required=True); a=p.parse_args()
 try:
  a.output_root.mkdir(parents=True,exist_ok=False); load=lambda path:json.loads(path.read_text(encoding='utf8')); result=evaluate_final_test(load(a.freeze),load(a.sealed_predictions),load(a.access_review),load(a.daily_rankic),a.output_root/'final_access_log.jsonl'); atomic_write_json(a.output_root/'FINAL_EVALUATION.json',result); return 0
 except Exception as e: print(str(e),file=sys.stderr); return 2
if __name__=='__main__': raise SystemExit(main())
