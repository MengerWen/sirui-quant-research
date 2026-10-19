"""核对可见口径自动撤单相对进场的年龄；只读首日认证缓存。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import multiprocessing
import os
from pathlib import Path
import time

import pandas as pd

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import OLD, load_raw, sha, write
from algobench.visible_order_flow import szse_initial_processing

TABLES, INDICES = {}, {}
DAY = '2026-06-30'


def age_summary(order, trade, cancel):
    summary = szse_initial_processing(order, trade, cancel, day=DAY).rename(columns={'data_time':'born'})
    first = cancel.sort_values('seq', kind='stable').drop_duplicates('order_id')
    merged = first.merge(summary[['order_id','ord_type','qty','initial_quantity','initial_levels',
        'initial_end_seq','initial_end_time','initial_block_contiguous','born']],
        on='order_id', suffixes=('_cancel','_order'), validate='one_to_one')
    adjacent = merged.seq.eq(merged.initial_end_seq+1) & merged.initial_block_contiguous
    adjacent &= pd.to_datetime(merged.data_time).eq(merged.initial_end_time)
    full = merged.qty_cancel.eq(merged.qty_order-merged.initial_quantity)
    selected = merged.loc[adjacent & full & merged.ord_type.eq('M') & merged.initial_levels.ge(2)]
    age = (pd.to_datetime(selected.data_time)-pd.to_datetime(selected.born)).astype('timedelta64[ns]').astype('int64')
    if age.lt(0).any():
        raise ValueError('negative automatic cancellation age')
    return dict(R_a=len(age), zero_age=int(age.eq(0).sum()), positive_below_1s=int(age.gt(0).mul(age.lt(1_000_000_000)).sum()),
        age_at_least_1s=int(age.ge(1_000_000_000).sum()),
        minimum_ns=int(age.min()) if len(age) else None, maximum_ns=int(age.max()) if len(age) else None)


def worker(code):
    begin, cpu = time.perf_counter(), time.process_time()
    parts = [TABLES[t].iloc[INDICES[t].get(code, [])] for t in ('order','trade','cancel')]
    result = age_summary(*parts)
    return dict(code=code, **result, cpu_seconds=time.process_time()-cpu, wall_seconds=time.perf_counter()-begin)


def main():
    global TABLES, INDICES
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if os.environ.get('USER') != 'wenjie':
        parser.error('execution requires wenjie')
    begin = time.perf_counter()
    sources = {}
    for table in ('order','trade','cancel'):
        path = OLD / 'szse-input' / f'{table}-complete.json'
        sources[table] = dict(path=str(path), sha256=sha(path))
        TABLES[table] = load_raw(path.parent, table)
        INDICES[table] = TABLES[table].groupby('code', sort=False).indices
    codes = sorted(code for code in INDICES['order'] if str(code).startswith(('00','30')) and code != '302132')
    read_seconds = time.perf_counter()-begin
    start = time.perf_counter()
    with ProcessPoolExecutor(max_workers=16, mp_context=multiprocessing.get_context('fork')) as pool:
        records = list(pool.map(worker, codes, chunksize=1))
    seconds = time.perf_counter()-start
    active = [r for r in records if r['R_a']]
    result = dict(schema='visible-cancel-age-audit-v1', date=DAY, sources=sources, stocks=len(codes), new_queries=0,
        totals={k:sum(r[k] for r in records) for k in ('R_a','zero_age','positive_below_1s','age_at_least_1s')},
        R_a_stocks=active, Z_age_zero_proof='initial_quantity=0 implies initial_end_time=birth; Z requires C time equal initial_end_time',
        script_sha256=sha(__file__), module_sha256=sha(szse_initial_processing.__code__.co_filename),
        read_seconds=read_seconds, compute_seconds=seconds, compute_cpu_seconds=sum(r['cpu_seconds'] for r in records),
        wall_seconds=time.perf_counter()-begin)
    write(args.output, result)
    print({k:result[k] for k in ('stocks','totals','read_seconds','compute_seconds')}, flush=True)


if __name__ == '__main__':
    main()
