"""只读认证深市单日缓存，核验初始撮合块的原生序号及时间合同。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import time

import numpy as np
import pandas as pd

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import OLD, load_raw, sha
from algobench.audits.visible_factors import save_receipt
from algobench.visible_order_flow import szse_initial_processing

DAY = '2026-06-30'
TABLES, INDICES = {}, {}
SAMPLE_CODES = frozenset()


def initial_block_audit(order, trade, cancel, *, day=DAY, sample_limit=0):
    """序号使用int64；未知订单引用单列，不将其填入已核验分母。"""
    initial = szse_initial_processing(order, trade, cancel, day=day)
    positions = pd.Index(initial.order_id)
    bid, ask = positions.get_indexer(trade.bid_id), positions.get_indexer(trade.ask_id)
    times = pd.to_datetime(trade.data_time)
    continuous = times.ge(day + ' 09:30:00') & times.lt(day + ' 09:35:00')
    known = (bid >= 0) & (ask >= 0)
    selected = np.flatnonzero(known & continuous.to_numpy())
    source_seq = initial.seq.to_numpy(np.int64)
    active_position = np.where(source_seq[bid[selected]] > source_seq[ask[selected]],
                               bid[selected], ask[selected])
    executions = pd.DataFrame(dict(order_id=initial.order_id.to_numpy(np.int64)[active_position],
        seq=trade.seq.to_numpy(np.int64)[selected], data_time=times.to_numpy()[selected]))
    groups, violations, samples = [], [], []
    if len(executions):
        stats = executions.groupby('order_id', sort=False).agg(
            first_trade_seq=('seq', 'min'), last_trade_seq=('seq', 'max'),
            trade_count=('seq', 'size'), min_trade_time=('data_time', 'min'),
            max_trade_time=('data_time', 'max'))
        active = initial.set_index('order_id').join(stats, how='inner')
        active['first_adjacent'] = active.first_trade_seq.eq(active.seq + 1)
        active['internally_adjacent'] = active.last_trade_seq.sub(active.first_trade_seq).add(1).eq(active.trade_count)
        arrival = pd.to_datetime(active.data_time)
        active['same_time'] = active.min_trade_time.eq(arrival) & active.max_trade_time.eq(arrival)
        active['valid_block'] = active.first_adjacent & active.internally_adjacent & active.same_time
        active['sweep'] = np.where(active.initial_levels.gt(1), 'multiple', 'single')
        for (kind, sweep), group in active.groupby(['ord_type', 'sweep'], sort=True):
            groups.append(dict(ord_type=kind, sweep=sweep, active_orders=len(group),
                trade_messages=int(group.trade_count.sum()),
                first_adjacent=int(group.first_adjacent.sum()),
                internally_adjacent=int(group.internally_adjacent.sum()),
                same_time=int(group.same_time.sum()), valid_blocks=int(group.valid_block.sum()),
                invalid_blocks=int((~group.valid_block).sum())))
        invalid = active.loc[~active.valid_block].sort_values('seq')
        fields = ['seq', 'ord_type', 'initial_levels', 'first_trade_seq', 'last_trade_seq',
                  'trade_count', 'first_adjacent', 'internally_adjacent', 'same_time']
        violations = invalid[fields].reset_index().to_dict('records')
        for oid in invalid.index[:sample_limit]:
            related = trade.bid_id.eq(oid) | trade.ask_id.eq(oid)
            # 单例仅保留委托及首尾各两笔成交，避免大扫单展开无界行。
            matched = trade.loc[related].sort_values('seq')
            rows = pd.concat([matched.head(2), matched.tail(2)]).drop_duplicates('seq')
            samples.append(dict(order_id=int(oid), order=order.loc[order.order_id.eq(oid)].to_dict('records'),
                trades=rows.to_dict('records'), omitted_trade_rows=max(0, len(matched)-len(rows)),
                cancels=cancel.loc[cancel.order_id.eq(oid)].head(2).to_dict('records')))
    unknown = trade.loc[continuous & ~known]
    return dict(code=str(initial.code.iloc[0]), source_orders=len(initial),
        source_trade_rows=len(trade), source_cancel_rows=len(cancel),
        continuous_trade_rows=int(continuous.sum()), unknown_trade_references=len(unknown),
        time_min=min(str(pd.to_datetime(f.data_time).min()) for f in (order, trade, cancel) if len(f)),
        time_max=max(str(pd.to_datetime(f.data_time).max()) for f in (order, trade, cancel) if len(f)),
        groups=groups, violations=violations, raw_samples=samples)


def worker(code):
    start, cpu = time.perf_counter(), time.process_time()
    parts = [TABLES[t].iloc[INDICES[t].get(code, [])] for t in ('order', 'trade', 'cancel')]
    result = initial_block_audit(*parts, sample_limit=50 if code in SAMPLE_CODES else 0)
    return dict(result, wall_seconds=time.perf_counter()-start, cpu_seconds=time.process_time()-cpu)


def execute(codes, workers):
    start = time.perf_counter()
    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('fork')) as pool:
        records = list(pool.map(worker, codes, chunksize=1))
    seconds = time.perf_counter()-start
    cpu = sum(r['cpu_seconds'] for r in records)
    identity = hashlib.sha256(json.dumps([{k:v for k,v in r.items()
        if k not in ('wall_seconds', 'cpu_seconds')} for r in records], sort_keys=True,
        default=str).encode()).hexdigest()
    return records, dict(workers=workers, stocks=len(codes), wall_seconds=seconds,
        cpu_seconds=cpu, average_worker_cores=cpu/seconds, throughput=len(codes)/seconds,
        identity_sha256=identity)


def select_activity_sample(codes, count=30):
    activity = sorted(codes, key=lambda c: (sum(len(INDICES[t].get(c, [])) for t in TABLES), c))
    if len(activity) <= count:
        return activity
    width = count//3
    middle = len(activity)//2-width//2
    return activity[:width] + activity[middle:middle+width] + activity[-width:]


def clean(value):
    if isinstance(value, dict):
        return {str(k):clean(v) for k,v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if isinstance(value, (pd.Timestamp, np.datetime64)):
        return str(value)
    if hasattr(value, 'item'):
        return value.item()
    return value


def main():
    global SAMPLE_CODES
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--mode', choices=('pilot', 'full'), required=True)
    parser.add_argument('--pilot', type=Path)
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('requires wenjie and its certified existing cache')
    if args.mode == 'full' and not args.pilot:
        parser.error('full run requires the reviewed 30-stock speed gate')
    import pyarrow as pa
    pa.set_cpu_count(1)
    start = time.perf_counter()
    sources = {}
    for table in ('order', 'trade', 'cancel'):
        manifest = OLD/'szse-input'/f'{table}-complete.json'
        sources[table] = dict(path=str(manifest), sha256=sha(manifest))
        TABLES[table] = load_raw(manifest.parent, table)
        INDICES[table] = TABLES[table].groupby('code', sort=False).indices
    read_seconds = time.perf_counter()-start
    codes = sorted(c for c in set().union(*(set(v) for v in INDICES.values()))
                   if str(c).startswith(('00', '30')))
    sample = select_activity_sample(codes)
    SAMPLE_CODES = frozenset(codes)
    calibration = []
    if args.mode == 'pilot':
        reference = None
        for workers in (4, 8, 16):
            records, performance = execute(sample, workers)
            if reference is not None and reference != performance['identity_sha256']:
                raise ValueError('parallelism changed scientific output')
            reference = performance['identity_sha256']
            calibration.append(performance)
            print(json.dumps(dict(calibration=performance)), flush=True)
        selected_codes = sample
    else:
        import gzip
        pilot = json.loads(gzip.decompress(args.pilot.read_bytes()))
        if pilot['date'] != DAY or pilot['sources'] != sources or pilot['mode'] != 'pilot':
            raise ValueError('pilot input identity differs')
        records, performance = execute(codes, 16)
        selected_codes = codes
    combined = {}
    for record in records:
        for group in record['groups']:
            key = (group['ord_type'], group['sweep'])
            target = combined.setdefault(key, dict(ord_type=key[0], sweep=key[1],
                **{k:0 for k in group if k not in ('ord_type', 'sweep')}))
            for k in group:
                if k not in ('ord_type', 'sweep'):
                    target[k] += group[k]
    groups = list(combined.values())
    active = sum(g['active_orders'] for g in groups)
    invalid = sum(g['invalid_blocks'] for g in groups)
    raw_samples = [dict(code=r['code'], **sample) for r in records for sample in r.pop('raw_samples')][:50]
    violations = [dict(code=r['code'], **v) for r in records for v in r.pop('violations')]
    result = dict(schema='szse-initial-block-rule-audit-v1', date=DAY, mode=args.mode,
        code_revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        sources=sources, stocks=len(selected_codes), available_stocks=len(codes),
        activity_sample=sample, groups=groups, active_orders=active, invalid_blocks=invalid,
        invalid_share=invalid/active if active else None,
        stop_threshold=.001, gate='stop_redesign' if invalid > active*.001 else 'passed',
        unknown_trade_references=sum(r['unknown_trade_references'] for r in records),
        read_seconds=read_seconds, calibration=calibration, performance=performance,
        extrapolated_full_compute_seconds=performance['wall_seconds']*len(codes)/len(selected_codes),
        new_queries=0, persisted_detail_rows=0, records=records,
        violations=violations, raw_samples=raw_samples, wall_seconds=time.perf_counter()-start)
    save_receipt(args.output, clean(result))
    print(json.dumps({k:result[k] for k in ('stocks', 'active_orders', 'invalid_blocks',
        'invalid_share', 'gate', 'unknown_trade_references', 'groups', 'read_seconds',
        'performance', 'extrapolated_full_compute_seconds')}, default=str), flush=True)


if __name__ == '__main__':
    main()
