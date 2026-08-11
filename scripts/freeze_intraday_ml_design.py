#!/usr/bin/env python3
"""Freeze the automatically selected design before Bridge/Final label access."""
from __future__ import annotations
import argparse,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.ml.runner import freeze_design
def main()->int:
 p=argparse.ArgumentParser(); p.add_argument('--freeze-payload',type=Path,required=True); p.add_argument('--review',type=Path,required=True); p.add_argument('--output-root',type=Path,required=True); a=p.parse_args()
 try: a.output_root.mkdir(parents=True,exist_ok=False); freeze_design(json.loads(a.freeze_payload.read_text(encoding='utf8')),json.loads(a.review.read_text(encoding='utf8')),a.output_root/'DESIGN_FREEZE.json'); return 0
 except Exception as e: print(str(e),file=sys.stderr); return 2
if __name__=='__main__': raise SystemExit(main())
