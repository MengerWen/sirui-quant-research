#!/usr/bin/env python3
"""Fail-closed validator for manifest-declared ML study outputs."""
from __future__ import annotations
import argparse,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.ml.artifacts import sha256_file,verify_declared_artifact
def main()->int:
 p=argparse.ArgumentParser(); p.add_argument('--study-manifest',type=Path,required=True); p.add_argument('--result',type=Path,required=True); a=p.parse_args()
 try:
  m=json.loads(a.study_manifest.read_text(encoding='utf8')); r=json.loads(a.result.read_text(encoding='utf8')); assert r['study_id']==m['study_id'] and r['study_manifest_sha256']==sha256_file(a.study_manifest); [verify_declared_artifact(x) for run in m['runs'] for x in run['artifacts']]; print(json.dumps({'status':'pass','runs':len(m['runs'])})); return 0
 except Exception as e: print(str(e),file=sys.stderr); return 2
if __name__=='__main__': raise SystemExit(main())
