"""Audit the approved TPLUSONE price-scale inputs before minute extraction."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import hashlib
import json
import multiprocessing as mp
from pathlib import Path
import subprocess
import time

import run_factor_candidates_batch2 as batch2
import factor_candidates_round14_support as support
import factor_candidates_tplusone as math1
from algobench.formal.preregister import load_preregister_document
from sirui_trading_window import BEIJING
import numpy as np
import pandas as pd

base = batch2.base
PRE = base.REPO/'PLAN/factor_preregister_candidates_batch2_round14_v1.yaml'
_GROUPS = None


def registry():
    p = load_preregister_document(PRE)
    for r in p['records']:
        blob = subprocess.check_output(['git','show','HEAD:'+r['source_family']['path']],cwd=base.REPO)
        if hashlib.sha256(blob).hexdigest() != r['source_family']['sha256']:
            raise ValueError('frozen TPLUSONE family differs')
    if len(p['records']) != 5: raise ValueError('only five TPLUSONE columns are admitted')
    return p


def audit_chunk(codes):
    cpu = time.process_time()
    columns = ['date','code','market','pool','close','prev_close','previous_close','factor','previous_factor','k',
               'factor_changed','factor_stable','normal_price_equal','action_candidate','audit_known','action_mismatch']
    parts = [math1.audit_stock(_GROUPS[c]) for c in codes]
    return pd.concat([f.loc[f.pool & f.date.ge('2024-01-02'),columns] for f in parts],ignore_index=True),time.process_time()-cpu


def audit(args):
    global _GROUPS
    support.require(args,'tplusone-input-audit')
    registry()
    start, wall = datetime.now(BEIJING).isoformat(),time.perf_counter()
    path = batch2.RAW/'inputs/manifest.json'
    if base._sha256_file(path) != 'ce23363e5c81c91199224cc16feebacb5229064925168197ccb27dacbe654e4a':
        raise ValueError('signed 1a input manifest differs')
    raw,days = base.load_inputs(argparse.Namespace(root=batch2.RAW))
    grid = batch2.attach_market(base.lifecycle_grid(raw,days))
    columns = ['date','code','market','pool','close','prev_close','ex_cum_factor','circulation_a']
    _GROUPS = {c:g[columns].copy() for c,g in grid.groupby('code',sort=False)}
    codes = sorted(_GROUPS)
    chunks = [list(a) for a in np.array_split(codes,60) if len(a)]
    with ProcessPoolExecutor(max_workers=15,mp_context=mp.get_context('fork')) as executor:
        result = list(executor.map(audit_chunk,chunks))
    f = pd.concat([r[0] for r in result],ignore_index=True).sort_values(['date','code']).reset_index(drop=True)
    _GROUPS = None
    if len(f) != 3517578 or f.date.nunique() != 683: raise ValueError('formal pool differs')
    known = f.audit_known
    normal = f.factor_stable & known
    action = f.action_candidate
    comparable = action & known
    failures = f.action_mismatch & comparable
    fraction = int(failures.sum())/int(action.sum()) if action.any() else 0.
    mismatch = f.loc[failures | (normal & ~f.normal_price_equal) | (action & ~known)].reset_index(drop=True)
    record = base.write_frame(mismatch,args.root/'audit'/('input-exceptions-'+args.attempt+'.parquet'))
    partitions = []
    for (year,market),g in f.groupby([f.date.str[:4],f.market],sort=True):
        n = g.factor_stable & g.audit_known
        partitions.append(dict(year=year,market=market,pool_rows=len(g),non_action_known=int(n.sum()),
            non_action_equal=int((n&g.normal_price_equal).sum()),action_candidates=int(g.action_candidate.sum()),
            action_mismatch=int(g.action_mismatch.sum()),k_not_one=int((g.k.notna()&g.k.ne(1)).sum())))
    proof = dict(status='blocked_price_scale_disagreement' if fraction > .01 else 'passed',
        revision=args.revision,start=start,end=datetime.now(BEIJING).isoformat(),account='wangly',
        preregister_sha256=base._sha256_file(PRE),rows=len(f),days=683,
        non_action_known=int(normal.sum()),non_action_equal=int((normal&f.normal_price_equal).sum()),
        non_action_equal_fraction=float((normal&f.normal_price_equal).sum()/normal.sum()) if normal.any() else None,
        action_candidates=int(action.sum()),action_comparable=int(comparable.sum()),action_unknown=int((action&~known).sum()),
        action_mismatches=int(failures.sum()),action_mismatch_fraction=fraction,threshold=.01,
        k_not_one=int((f.k.notna()&f.k.ne(1)).sum()),unknown_price=int(f.k.isna().sum()),
        factor_anchor_unknown=int((~known&f.k.notna()).sum()),
        action_identification='union of signed factor change and effective prev_close differing from prior close; unknown anchors listed separately',
        comparison='ROUND_HALF_UP to integer cents of prior close * prior factor / current factor versus effective prev_close; no additional tolerance',
        by_year_market=partitions,exception_file=record,wall_seconds=time.perf_counter()-wall,
        worker_cpu_seconds=sum(r[1] for r in result),minute_extraction_started=False,
        signed_inputs=[dict(path=str(path),sha256=base._sha256_file(path)),
                       *json.loads(path.read_text())['files']])
    support.immutable_json(args.root/'audit/input-checks.json',proof)
    print(json.dumps({k:v for k,v in proof.items() if k not in ('signed_inputs','by_year_market')}),flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('stage',choices=['preflight','audit'])
    p.add_argument('--root',type=Path,required=True);p.add_argument('--hot',type=Path,required=True)
    p.add_argument('--revision',required=True);p.add_argument('--attempt',default='r01')
    args = p.parse_args()
    if args.stage == 'preflight':
        registry();support.preflight(args,'tplusone-input-audit')
    else: audit(args)


if __name__ == '__main__': main()
