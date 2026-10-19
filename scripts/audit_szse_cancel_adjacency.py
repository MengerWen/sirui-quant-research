"""只读已认证的2026-06-30缓存，验证多价位M和L的撤单相邻判据。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
import os
from pathlib import Path
import time

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import OLD, load_raw, sha, write
from algobench.visible_order_flow import szse_cancel_adjacency

TABLES = {}
INDICES = {}
DAY = '2026-06-30'


def worker(code):
    start = time.perf_counter()
    cpu = time.process_time()
    parts = [TABLES[t].iloc[INDICES[t].get(code, [])] for t in ('order', 'trade', 'cancel')]
    record = szse_cancel_adjacency(*parts, day=DAY)
    return dict(record, wall_seconds=time.perf_counter() - start, cpu_seconds=time.process_time() - cpu)


def main():
    global TABLES, INDICES
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workers', type=int, choices=(4, 8, 16), default=16)
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('execution requires wenjie')
    import pyarrow as pa
    pa.set_cpu_count(1)
    begin = time.perf_counter()
    sources = {}
    for table in ('order', 'trade', 'cancel'):
        path = OLD / 'szse-input' / f'{table}-complete.json'
        sources[table] = dict(manifest=str(path), sha256=sha(path))
        TABLES[table] = load_raw(path.parent, table)
        INDICES[table] = TABLES[table].groupby('code', sort=False).indices
    read_seconds = time.perf_counter() - begin
    codes = sorted(c for c in set().union(*(set(g) for g in INDICES.values())) if str(c).startswith(('00', '30')))
    compute_start = time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context('fork')) as pool:
        records = list(pool.map(worker, codes, chunksize=4))
    result = dict(schema='szse-initial-cancel-adjacency-validation-v1', date=DAY, new_queries=0,
        sources=sources, workers=args.workers, stock_days=len(records), read_seconds=read_seconds,
        compute_seconds=time.perf_counter() - compute_start,
        compute_cpu_seconds=sum(r['cpu_seconds'] for r in records), records=records,
        script_sha256=sha(__file__), module_sha256=sha(Path(szse_cancel_adjacency.__code__.co_filename)))
    totals = {}
    for group in ('multi_level_M', 'L'):
        fields = ('messages', 'orders', 'native_adjacent', 'same_timestamp', 'adjacent_same_initial_block', 'full_remainder')
        value = {k: sum(r[group][k] for r in records) for k in fields}
        value['native_gap_bins'] = {k: sum(r[group]['native_gap_bins'][k] for r in records)
            for k in ('negative_or_zero', '1', '2', '3_to_10', '11_to_100', 'over_100')}
        value['adjacent_fraction'] = value['adjacent_same_initial_block'] / value['messages'] if value['messages'] else None
        totals[group] = value
    result['totals'] = totals
    result['wall_seconds'] = time.perf_counter() - begin
    write(args.output, result)
    print(json.dumps(dict(stock_days=len(records), totals=totals, read_seconds=read_seconds,
                         compute_seconds=result['compute_seconds'])), flush=True)


if __name__ == '__main__':
    main()
