#!/usr/bin/env python3
"""Seal all frozen pipeline predictions without opening Final labels."""
from __future__ import annotations
import argparse,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.ml.runner import seal_prediction_files
def main()->int:
 p=argparse.ArgumentParser(); p.add_argument('--freeze',type=Path,required=True); p.add_argument('--prediction',action='append',default=[],help='pipeline_id=path'); p.add_argument('--output-root',type=Path,required=True); a=p.parse_args()
 try:
  a.output_root.mkdir(parents=True,exist_ok=False); files={k:Path(v) for k,v in (item.split('=',1) for item in a.prediction)}; seal_prediction_files(json.loads(a.freeze.read_text(encoding='utf8')),files,a.output_root/'SEALED_PREDICTION_MANIFEST.json'); return 0
 except Exception as e: print(str(e),file=sys.stderr); return 2
if __name__=='__main__': raise SystemExit(main())
