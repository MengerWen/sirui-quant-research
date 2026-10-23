"""复用已验收的 act 样本，补齐修正后公开 S 对 v5 的全市场归约。"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
import traceback

import run_sse_adapter_closure_market as m

a,c,np,pd,ROOT=m.a,m.c,m.np,m.pd,m.ROOT


def worker(code):
    start,cpu=a.active_monotonic(),time.process_time()
    try:
        raw,events,plan,facts,baselines=a.source.stock_inputs(code)
        value=a.substitute_public_input(events,a.build_formal_event_replay(
            a.split_event_windows(a.canonicalize_event_block(events,window_spec=a.common.WINDOW)),
            mode='fused',replay_options=a.source.REPLAY,replay_plan=plan),facts,variant='act')
        from algobench.depth_match_panel import project_depth_match_events
        depth=project_depth_match_events(events,replay_plan=plan)
        vector,timing=a.engine_values(value,baselines,native_depth=depth,facts=facts)
        row=dict(code=code,status='completed',vector=vector,timing=timing)
    except Exception as error:
        a.require_cache_integrity(error)
        row=dict(code=code,status='error',error=str(error),traceback=traceback.format_exc())
    a.reclaim_worker_memory()
    row.update(wall_seconds=a.active_monotonic()-start,cpu_seconds=time.process_time()-cpu)
    return row


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--budget',type=float,required=True)
    args=parser.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie': parser.error('只能在 wenjie 执行')
    start=a.active_monotonic()
    codes,identity=a.initialize_szse()
    market=a.read_receipt(ROOT/'market.json.gz')
    changed=subprocess.check_output(['git','diff','--name-only',market['revision'],'HEAD'],text=True).splitlines()
    allowed={'scripts/run_sse_adapter_closure_act_reference.py','scripts/finalize_sse_adapter_closure.py',
        'PLAN/2026-10-23-sse-adapter-closure.md'}
    if any(path not in allowed and not path.startswith('reports/') for path in changed):
        raise ValueError('样本复用要求评分与输入实现保持相同版本')
    reference=c.references()['v5']
    if tuple(reference['columns'])!=a.common.COLUMNS: raise ValueError('v5 columns differ')
    values,records={},[]
    for row in market['records']:
        if row.get('status')!='completed' or row.get('v5_changed_columns',{}).get('act')!=[]: continue
        vector=np.array([reference['vectors'][(row['code'],'act')][col] for col in a.common.COLUMNS],float)
        digest=a.digest(vector)
        if row['hashes']['act_S']!=digest: raise ValueError('已证明相等的样本哈希不符')
        values[row['code']]=vector
        records.append(dict(code=row['code'],status='completed',sha256=digest,changed_columns=[],
            execution_revision=market['revision'],reused_from='market.json.gz'))
    reused=len(records)
    def consume(row):
        if 'vector' in row:
            vector=row.pop('vector');values[row['code']]=vector
            old=np.array([reference['vectors'][(row['code'],'act')][col] for col in a.common.COLUMNS],float)
            row.update(sha256=a.digest(vector),execution_revision=a.revision(),
                changed_columns=[col for col,ok in zip(a.common.COLUMNS,c.exact(old,vector)) if not ok])
        records.append(row)
    ranked=a.source.population(set(codes)).set_index('code').N
    rest=sorted(set(codes)-set(values),key=lambda code:(-int(ranked[code]),code))
    before=a.scope_sample()
    try:
        _,timing=a.pool_run(worker,rest,budget=max(1,args.budget-(a.active_monotonic()-start)),consume=consume)
    except TimeoutError:
        after=a.scope_sample()
        wall=after['wall']-before['wall'];cpu=after['cpu_seconds']-before['cpu_seconds']
        timing=dict(status='budget_incomplete',wall_seconds=wall,cpu_seconds=cpu,
            average_effective_cores=cpu/wall,completed_tasks=len(records)-reused,
            memory_peak_bytes=after['memory_peak_bytes'])
    complete=sorted(values)
    old=np.array([[reference['vectors'][(code,'act')][col] for col in a.common.COLUMNS] for code in complete],float)
    current=np.array([values[code] for code in complete],float)
    errors=m.error_table(old,current,a.common.COLUMNS)
    errors.insert(0,'variant','act')
    errors.to_csv(ROOT/'public-v5-act-full-changes.csv',index=False)
    a.save_receipt(ROOT/'act-v5-full.json.gz',dict(revision=a.revision(),identity=identity,
        expected_stocks=len(codes),completed_stocks=len(complete),reused_market_stocks=reused,
        records=records,timing=timing,full_vectors_persisted=False,
        reused_execution_revision=market['revision'],code_difference_paths=changed,
        reference={k:v for k,v in reference.items() if k!='vectors'}))
    print(json.dumps(dict(completed=len(complete),reused=reused,
        affected_stocks=sum(bool(row.get('changed_columns')) for row in records),
        changed_columns=int(errors.changed.gt(0).sum()))),flush=True)


if __name__=='__main__':main()
