"""核对深市单日可见口径分类与守恒；不计算因子、不查询、不保存逐笔行。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import time

import numpy as np

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import OLD, load_raw, sha
from algobench.visible_order_flow import szse_visible_tables

TABLES = {}
INDICES = {}
DAY = '2026-06-30'


def worker(code):
    begin, cpu = time.perf_counter(), time.process_time()
    try:
        parts = [TABLES[t].iloc[INDICES[t].get(code, [])] for t in ('order', 'trade', 'cancel')]
        result = szse_visible_tables(*parts, day=DAY, anomalies='automatic')
        if not result.trade.equals(parts[1]):
            raise ValueError('trade table changed')
        value = dict(code=code, status='complete', diagnostics=result.diagnostics,
            ambiguous=int(result.classifications.ambiguous.sum()),
            unclassified=int(result.classifications.uncertain.sum()),
            classification_sha256=hashlib.sha256(result.classifications.to_json(orient='split').encode()).hexdigest())
    except Exception as error:
        value = dict(code=code, status='unavailable', error_type=type(error).__name__, error=str(error))
    return dict(value, wall_seconds=time.perf_counter() - begin, cpu_seconds=time.process_time() - cpu)


def execute(codes, workers):
    begin = time.perf_counter()
    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('fork')) as pool:
        records = list(pool.map(worker, codes, chunksize=1))
    return records, time.perf_counter() - begin


def main():
    global TABLES, INDICES
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--codes', nargs='+')
    parser.add_argument('--calibrate', action='store_true')
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('execution requires wenjie')
    if args.output.suffix != '.gz':
        parser.error('bounded derived output must be gzip JSON')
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
    available = sorted(c for c in set().union(*(set(g) for g in INDICES.values())) if str(c).startswith(('00', '30')))
    codes = sorted(set(args.codes)) if args.codes else available
    if set(codes) - set(available):
        raise ValueError('requested code absent from certified cache')
    calibration = []
    if args.calibrate:
        selected = [codes[i] for i in np.linspace(0, len(codes) - 1, min(64, len(codes)), dtype=int)]
        reference = None
        for workers in (4, 8, 16):
            records, seconds = execute(selected, workers)
            identities = [{k: v for k, v in r.items() if k not in ('cpu_seconds', 'wall_seconds')} for r in records]
            identity = hashlib.sha256(json.dumps(identities, sort_keys=True).encode()).hexdigest()
            if reference is not None and reference != identity:
                raise ValueError('concurrency changes classification or conservation evidence')
            reference = identity
            cpu = sum(r['cpu_seconds'] for r in records)
            calibration.append(dict(workers=workers, stocks=len(selected), wall_seconds=seconds,
                cpu_seconds=cpu, average_worker_cores=cpu / seconds, throughput=len(selected) / seconds,
                identity_sha256=identity))
            print(json.dumps(dict(calibration=calibration[-1])), flush=True)
    records, seconds = execute(codes, 16)
    complete = [r for r in records if r['status'] == 'complete']
    labels = sorted(set().union(*(set(r['diagnostics']['counts']) for r in complete)))
    fields = ('original_orders', 'visible_orders', 'original_quantity', 'visible_quantity', 'removed_quantity',
              'original_cancel_quantity', 'visible_cancel_quantity', 'removed_cancel_quantity',
              'original_cancel_messages', 'visible_cancel_messages', 'terminal_incomplete',
              'unknown_price_orders', 'unknown_type_orders', 'trade_quantity', 'source_live_quantity',
              'cutoff_unpublished_quantity')
    result = dict(schema='szse-visible-order-contract-audit-v1', date=DAY, new_queries=0,
        scenario='b automatic; unclassified orders retain labels and use automatic sensitivity branch',
        sources=sources, script_sha256=sha(__file__),
        module_sha256=sha(Path(szse_visible_tables.__code__.co_filename)),
        stock_days=len(codes), complete_stock_days=len(complete),
        failures=[r for r in records if r['status'] != 'complete'],
        counts={label: sum(r['diagnostics']['counts'].get(label, 0) for r in complete) for label in labels},
        cancel_order_counts_open5m={label: sum(r['diagnostics']['cancel_order_counts_open5m'].get(label, 0)
            for r in complete) for label in labels},
        totals={field: sum(r['diagnostics'][field] for r in complete) for field in fields},
        ambiguous=sum(r['ambiguous'] for r in complete), unclassified=sum(r['unclassified'] for r in complete),
        read_seconds=read_seconds, compute_seconds=seconds, compute_cpu_seconds=sum(r['cpu_seconds'] for r in records),
        calibration=calibration, records=records, wall_seconds=time.perf_counter() - begin)
    raw = json.dumps(result, sort_keys=True, allow_nan=False).encode()
    compressed = gzip.compress(raw, mtime=0)
    if len(compressed) > 5 * (1 << 20):
        raise ValueError('derived receipt exceeds 5 MiB budget')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(compressed)
    if gzip.decompress(args.output.read_bytes()) != raw:
        raise ValueError('derived receipt readback differs')
    print(json.dumps({k: result[k] for k in ('stock_days', 'complete_stock_days', 'counts', 'cancel_order_counts_open5m', 'totals',
        'ambiguous', 'unclassified', 'failures', 'read_seconds', 'compute_seconds')}), flush=True)


if __name__ == '__main__':
    main()
