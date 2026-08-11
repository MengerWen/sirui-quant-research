#!/usr/bin/env python3
"""Build the final study result only from a declared study manifest."""
from __future__ import annotations
import argparse,json,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]; sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.ml.artifacts import atomic_write_json,sha256_file
def main()->int:
 p=argparse.ArgumentParser(); p.add_argument('--study-manifest',type=Path,required=True); p.add_argument('--output-root',type=Path,required=True); a=p.parse_args()
 try:
  manifest=json.loads(a.study_manifest.read_text(encoding='utf8')); a.output_root.mkdir(parents=True,exist_ok=False); result={'schema_version':'intraday_ml_study_result_v1','status':'complete' if manifest['runs'] and all(r['status']=='complete' for r in manifest['runs']) else 'incomplete','study_id':manifest['study_id'],'study_manifest_path':str(a.study_manifest.resolve()),'study_manifest_sha256':sha256_file(a.study_manifest),'runs':manifest['runs']}; atomic_write_json(a.output_root/'ML_STUDY_RESULT.json',result); return 0
 except Exception as e: print(str(e),file=sys.stderr); return 2
if __name__=='__main__': raise SystemExit(main())
