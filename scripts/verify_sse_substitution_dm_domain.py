"""复核原始 DM 与公开经济订单域的差异，保留原始原生向量。"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
import json
import multiprocessing
import os
from pathlib import Path
import time

import numpy as np

import run_sse_visible_substitution_acceptance as run
from audit_sse_substitution_dm_case import audit_case
from algobench.audits.server_inputs import write, sha

DM12=('dm01','dm02','dm05','dm06','dm07','dm08','dm11','dm12')


def same(a,b):
    x,y=np.asarray(a,float),np.asarray(b,float)
    return bool(np.all((x.view(np.uint64)==y.view(np.uint64)) | (np.isnan(x)&np.isnan(y))))


def worker(code):
    started,cpu=time.perf_counter(),time.process_time()
    result=audit_case(code)
    result.update(cpu_seconds=time.process_time()-cpu,wall_seconds=time.perf_counter()-started)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receipt',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if os.environ.get('USER')!='wenjie':parser.error('只能在wenjie运行')
    started=time.perf_counter()
    receipt=run.read_acceptance_receipt(args.receipt)
    identity=run.common.prepare()
    if run.scientific_source_identity()!=receipt['identity']['scientific_source_sha256']:
        raise ValueError('科学源版本变化，不能复用主引擎向量')
    run.common.ENGINE.config=replace(run.common.ENGINE.config,replay_options=run.source.REPLAY)
    records={r['code']:r for r in receipt['records'] if r['status']=='completed'}
    codes=[c for c,r in records.items() if r['depth']['native']['N']!=r['depth']['visible']['N'] or any(r['class12'].values())]
    columns=receipt['identity']['columns']
    rows=[]
    with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('fork')) as pool:
        for future in as_completed({pool.submit(worker,c):c for c in codes}):
            case=future.result()
            record=records[case['code']]
            dm=[c for c in case['native'] if c[:4] in DM12]
            for variant in ('px','act'):
                if not same([case['public'][c] for c in dm],[record['values'][variant][columns.index(c)] for c in dm]):
                    raise ValueError('独立公开DM重算与主回执不一致: '+case['code'])
            if not same([case['native'][c] for c in dm],[record['values']['native'][columns.index(c)] for c in dm]):
                raise ValueError('独立原生DM重算与主回执不一致: '+case['code'])
            case['domain_aligned_class12_passed']=same([case['matched_native'][c] for c in dm],[case['public'][c] for c in dm])
            case['original_class12_changed']=record['class12']
            case['specification']='2026-10-20-sse-factor-logic-tiers-v2.md:264 同一Z/R、Qv、t0经济参考；dm08公开经济邻接域'
            examples=case.pop('removed_examples')
            case.pop('removed_order_ids')
            case['removed_sample_categories']=dict(Counter(
                'type='+r['source_type']+';initial='+str(r['classification']['initial_quantity'])+
                ';remainder='+str(r['classification']['published_remainder']) for r in examples))
            case['removed_sample_count']=len(examples)
            rows.append(case)
            print(json.dumps(dict(code=case['code'],removed=case['removed_orders'],passed=case['domain_aligned_class12_passed'])),flush=True)
    missing=[c for c,r in records.items() if any(r['class12'].values()) and c not in {r['code'] for r in rows}]
    passed=not missing and all(r['domain_aligned_class12_passed'] for r in rows)
    write(args.output,dict(identity=identity,receipt_sha256=sha(args.receipt),scientific_source_sha256=run.scientific_source_identity(),
        records=sorted(rows,key=lambda r:r['code']),available=len(records),audited=len(rows),passed=passed,
        source_reference='native_raw_unchanged',economic_reference='native_projection_restricted_to_public_economic_orders',
        wall_seconds=time.perf_counter()-started,worker_cpu_seconds=sum(r['cpu_seconds'] for r in rows),new_queries=0))
    if not passed:raise ValueError('统一订单域后仍有未解释DM差异')


if __name__=='__main__':main()
