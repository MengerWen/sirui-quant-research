#!/usr/bin/env python3
"""Evaluate verified full-history depth-match and label manifests."""
import argparse
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
import pandas as pd
from algobench.depth_match_evaluation import evaluate_frames
from algobench.depth_match_run import exact_checkout,validate_run,read_json,atomic_json,file_hash


def load_inputs(root):
    root=Path(root);panel=validate_run(root/'panel');labels=read_json(root/'labels/label_inventory.json')
    if labels['status']!='complete' or labels['panel_manifest_hash']!=file_hash(root/'panel/run_manifest.json'):
        raise ValueError('label provenance differs')
    if [e['date'] for e in labels['days']]!=panel['dates']:raise ValueError('label dates differ')
    frames=[]
    for relative,h in labels['files'].items():
        path=(root/relative).resolve()
        if not path.is_relative_to(root.resolve()) or file_hash(path)!=h:raise ValueError('label input hash differs')
    for entry in labels['days']:
        if labels['files'].get(entry['target_path'])!=entry['target_hash']:raise ValueError('label inventory mismatch')
        frames.append(pd.read_parquet(root/entry['target_path']))
    factors=pd.concat([pd.read_parquet(root/'panel/days'/d/'factors.parquet') for d in panel['dates']],ignore_index=True)
    diagnostics=pd.concat([pd.read_parquet(root/'panel/days'/d/'diagnostics.parquet') for d in panel['dates']],ignore_index=True)
    return factors,pd.concat(frames,ignore_index=True),diagnostics


def write_evaluation(root,results,revision,input_hashes,elapsed):
    root=Path(root);output=root/'evaluation'
    if output.exists():raise FileExistsError(output)
    output.mkdir(parents=True)
    files={}
    for name,value in results.items():
        if isinstance(value,pd.DataFrame):
            for suffix in ('.parquet','.csv'):
                path=output/(name+suffix)
                if suffix=='.parquet':value.to_parquet(path,index=False)
                else:value.to_csv(path,index=False)
                files[path.relative_to(root).as_posix()]=file_hash(path)
        else:
            if name=='independent_ic_audit':value={**value,'input_hashes':input_hashes}
            path=output/(name+'.json');atomic_json(path,value)
            files[path.relative_to(root).as_posix()]=file_hash(path)
    if not results['independent_ic_audit']['passed']:raise ValueError('independent IC audit failed')
    manifest=dict(status='complete',revision=revision,input_hashes=input_hashes,files=files,wall_seconds=elapsed,
        period_aliases={'2026':'2026H1'},observational_screening=True,multiple_comparisons_adjusted=False)
    atomic_json(output/'evaluation_manifest.json',manifest)
    return manifest


def evaluate(args):
    exact_checkout(args.expected_revision)
    root=args.run_root;panel=validate_run(root/'panel',args.expected_revision)
    if panel['benchmark']:raise ValueError('full-history approval required for evaluation')
    started=time.perf_counter();p,l,d=load_inputs(root)
    results=evaluate_frames(p,l,d)
    if results['independent_ic_audit']['attempts']!=14424:raise ValueError('expected 14,424 factor-day audit attempts')
    hashes={str(path.relative_to(root)):file_hash(path) for path in [root/'panel/run_manifest.json',root/'labels/label_inventory.json']}
    return write_evaluation(root,results,args.expected_revision,hashes,time.perf_counter()-started)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-root',type=Path,required=True)
    p.add_argument('--expected-revision',required=True);evaluate(p.parse_args())
