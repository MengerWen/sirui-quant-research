"""有界复现正式沪市worker中的文本转换及单日时钟，原始行情不落盘。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import _bootstrap
import pandas as pd

from algobench.durable_control import durable_json
from algobench.formal_sse_clock_stream import stock_clock_part
from algobench.formal_text import normalized_text
from snapshot.day_pipeline import SharedCompute
from snapshot.resource_ledger import ResourceLedger
import run_sse_public340_factor_production as production


def observed_clock(item):
    context=dict(date=item.date,code=item.code,input_rows=item.input_rows)
    durable_json(production._WORKER_TRACE,dict(stage='clock_running',**context))
    result=stock_clock_part(item)
    durable_json(production._WORKER_TRACE,dict(stage='clock_completed',**context))
    return result


def text_loop(iterations):
    import os
    base=['b',' S ','ß','ı','ﬁ','', '中文']
    inputs={size:pd.Series([base[i%len(base)] for i in range(size)],dtype=object)
        for size in (17,4095,4096)}
    expected={(size,strip):pd.Series([(value.strip() if strip else value).upper()
        for value in series],dtype=object) for size,series in inputs.items() for strip in (False,True)}
    for index in range(iterations):
        size=(17,4095,4096)[index%3];strip=bool(index%2)
        if index%50==0:
            durable_json(production._WORKER_TRACE,dict(stage='text_running',iteration=index,size=size,strip=strip))
        actual=normalized_text(inputs[size],strip=strip)
        pd.testing.assert_series_equal(actual,expected[size,strip],check_exact=True)
    return dict(pid=os.getpid(),iterations=iterations)


def run(args):
    production.revision(args.expected_revision)
    if not 1<=args.pools<=16 or not 1<=args.iterations<=5000:
        raise ValueError('诊断轮数或文本次数超过有界预算')
    args.control.mkdir(parents=True,exist_ok=True);args.hot.mkdir(parents=True,exist_ok=True)
    seed=json.loads(args.preflight.read_bytes())
    preflight=production.load_preflight(SimpleNamespace(control=args.preflight.parent,
        expected_revision=seed['revision'],formal_production=True,
        resource_config=production.ROOT/'因子/algobench/configs/sse_public340_resources_v1.json'))
    if args.day not in preflight['dates']:raise ValueError('诊断日期不在原预检中')
    scope=production.observe_scope_resources()
    if scope['cpu_cores']!=16 or scope['memory_max_bytes']!=100*1024**3:
        raise ValueError('诊断必须使用正式16核100GiB scope')
    first=production.counter();rounds=[]
    for number in range(args.pools):
        trace=args.control/f'workers-{number:02}'
        trace.mkdir(exist_ok=True)
        ledger=ResourceLedger(str(args.hot/f'ledger-{number:02}'),16,80*1024**3)
        with ProcessPoolExecutor(max_workers=16,mp_context=multiprocessing.get_context('forkserver'),
            initializer=production.initialize_observed_worker,
            initargs=(trace,False,preflight['runtime_path'],preflight['sources'],args.hot/'clocks',ledger,
                preflight['resources']['production_pair_sharding'],
                preflight['resources']['f40_candidate_memory_mib']*1024**2,
                preflight['resources'].get('f40_cache_roots',()),1536*1024**2)) as pool:
            try:
                if args.mode=='text':
                    futures=[pool.submit(text_loop,args.iterations) for _ in range(16)]
                    records=[future.result() for future in futures]
                else:
                    shared=SharedCompute(pool,workers=16,memory_bytes=80*1024**3,resource_ledger=ledger)
                    target=SimpleNamespace(hot=args.hot/f'round-{number:02}',
                        output=args.output/f'round-{number:02}')
                    target.hot.mkdir(parents=True,exist_ok=True)
                    with patch.object(production,'stock_clock_part',observed_clock):
                        proof=production.ensure_clock(target,preflight,args.day,shared)
                    records=dict(stocks=proof['stocks'],source_sha256=proof['content_sha256'],
                        stock_sources_sha256=production.content_hash(proof['stock_sources']))
                rounds.append(dict(number=number,records=records,resources=production.observe_scope_resources()))
                durable_json(args.control/'progress.json',dict(mode=args.mode,rounds=rounds))
                print(json.dumps(dict(event='sse_clock_probe_round',mode=args.mode,number=number)),flush=True)
            except BaseException as error:
                durable_json(args.control/'first-failure.json',dict(error_type=type(error).__name__,
                    message=str(error),mode=args.mode,round=number,
                    **production.worker_failure_context(pool,trace)))
                raise
    if args.mode=='clock' and len({row['records']['source_sha256'] for row in rounds})!=1:
        raise ValueError('重复时钟的完整来源身份不一致')
    result=dict(passed=True,mode=args.mode,rounds=rounds,measurement=production.delta(first),
        preflight_revision=preflight['revision'],execution_revision=args.expected_revision,
        raw_three_tables_persisted=False)
    durable_json(args.control/'complete.json',result)
    print(json.dumps(dict(event='sse_clock_probe_complete',mode=args.mode,measurement=result['measurement'])),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--expected-revision',required=True)
    for name in ('preflight','control','hot','output'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--day',default='2026-05-06')
    p.add_argument('--mode',choices=('text','clock'),required=True)
    p.add_argument('--pools',type=int,default=2)
    p.add_argument('--iterations',type=int,default=500)
    run(p.parse_args())


if __name__=='__main__':main()
