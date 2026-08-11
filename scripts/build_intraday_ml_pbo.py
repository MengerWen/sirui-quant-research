#!/usr/bin/env python3
"""Build PBO from an aligned Development Outer-OOF matrix."""
from __future__ import annotations
import argparse,json,sys
from pathlib import Path
import numpy as np
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.ml.artifacts import atomic_write_json
from algobench.ml.pbo import compute_pbo,cpcv_status
def main()->int:
 p=argparse.ArgumentParser(); p.add_argument('--matrix',type=Path,required=True); p.add_argument('--pipeline-order',type=Path,required=True); p.add_argument('--output-root',type=Path,required=True); a=p.parse_args()
 try: a.output_root.mkdir(parents=True,exist_ok=False); result={'pbo':compute_pbo(np.load(a.matrix),json.loads(a.pipeline_order.read_text(encoding='utf8'))),'cpcv':cpcv_status()}; atomic_write_json(a.output_root/'PBO_RESULT.json',result); return 0
 except Exception as e: print(str(e),file=sys.stderr); return 2
if __name__=='__main__': raise SystemExit(main())
