#!/usr/bin/env python3
"""Validate the complete depth-match panel and any required full-history stages."""
import argparse
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.depth_match_run import validate_run,read_json,file_hash


def validate(root,revision):
    root=Path(root); panel=validate_run(root/'panel',revision)
    if not panel['benchmark']:
        for name in ('labels/label_inventory.json','evaluation/evaluation_manifest.json','report/REPORT_AUDIT.json','notebooks/NOTEBOOK_INDEX.json'):
            m=read_json(root/name)
            if m.get('status')!='complete': raise ValueError(f'incomplete {name}')
            if m.get('revision')!=revision: raise ValueError(f'revision differs: {name}')
            for relative,h in m.get('files',{}).items():
                path=(root/relative).resolve()
                if not path.is_relative_to(root.resolve()) or file_hash(path)!=h:
                    raise ValueError(f'artifact hash differs: {relative}')
        audit=read_json(root/'evaluation/independent_ic_audit.json')
        if audit['attempts']!=14424 or not audit['passed']: raise ValueError('independent IC audit failed')
        notebooks=read_json(root/'notebooks/NOTEBOOK_INDEX.json')
        if len(notebooks['notebooks'])!=24: raise ValueError('notebook count differs')
    return dict(status='complete',panel_complete=True,full_history=not panel['benchmark'])


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-root',type=Path,required=True)
    p.add_argument('--expected-revision',required=True);a=p.parse_args()
    print(validate(a.run_root,a.expected_revision))
