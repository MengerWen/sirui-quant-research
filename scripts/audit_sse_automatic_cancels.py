"""只读既有缓存，核对沪市无新增委托上下文的撤单；不认定未知撤单原因。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
import io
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
from algobench.audits.server_inputs import OLD, load_raw, sha, write

SOURCE = Path('/home/wenjie/hdd-store/outputs/sirui/sse-original-v2-20261013')
HOT = Path('/tmp/wenjie-sse-original-v2-20261013')
TABLES = {}
INDICES = {}
KEY = ['channel_no', 'code', 'order_id']


def audit_stock(order, trade, cancel, day):
    """不把相同时间戳当作相同初始撮合，不从未知原量推导确定撤余。"""
    frames = [f.copy() for f in (order, trade, cancel)]
    cutoff = pd.Timestamp(day + ' 09:35:00')
    for f in frames:
        f['data_time'] = pd.to_datetime(f.data_time)
        if f.data_time.ge(cutoff).any():
            raise ValueError('source includes the exclusive cutoff or later events')
    order, trade, cancel = frames
    channels = set().union(*(set(f.channel_no) for f in frames))
    codes = set().union(*(set(f.code.astype(str)) for f in frames))
    if len(channels) > 1 or len(codes) != 1:
        raise ValueError('stock audit requires one security and at most one channel')
    if order.order_id.duplicated().any():
        raise ValueError('duplicate A identity')
    all_seq = pd.concat([f.seq for f in frames], ignore_index=True)
    if all_seq.duplicated().any():
        raise ValueError('duplicate source event sequence')
    adds = order[['order_id', 'seq', 'data_time', 'qty']].rename(columns={
        'seq': 'add_seq', 'data_time': 'add_time', 'qty': 'published_qty'})
    legs = pd.concat([trade[['seq', 'data_time', 'qty', c]].rename(columns={c: 'order_id'})
                      for c in ('bid_id', 'ask_id')], ignore_index=True)
    legs = legs.loc[legs.order_id.gt(0)]
    traded = pd.Index(legs.order_id.unique())
    c = cancel.merge(adds, on='order_id', how='left', validate='many_to_one')
    only_c = ~c.order_id.isin(traded) & c.add_seq.isna()
    no_prior_a = c.add_seq.isna() | c.add_seq.ge(c.seq)
    # Join last strictly prior trade by native event sequence, not timestamp.
    if len(legs) and len(c):
        prior = pd.merge_asof(c.sort_values('seq'), legs.sort_values('seq').rename(
            columns={'seq': 'trade_seq', 'data_time': 'trade_time', 'qty': 'trade_qty'}),
            left_on='seq', right_on='trade_seq', by='order_id', direction='backward',
            allow_exact_matches=False)
        same = prior.trade_time.eq(prior.data_time)
        absent = prior.add_seq.isna() | prior.add_seq.ge(prior.seq)
        candidates = prior.loc[same & absent].copy()
    else:
        candidates = c.iloc[:0].copy()
    eligible = cancel.data_time.ge(day + ' 09:30:00')
    result = dict(code=next(iter(codes)), channel_no=int(next(iter(channels))),
        rows={t: len(f) for t, f in zip(('order', 'trade', 'cancel'), frames)},
        cancel_only_orders=int(c.loc[only_c, 'order_id'].nunique()),
        cancel_only_messages=int(only_c.sum()),
        cancel_without_prior_a_messages=int(no_prior_a.sum()),
        cancel_without_any_a_messages=int(c.add_seq.isna().sum()),
        same_timestamp_prior_trade_without_prior_a=len(candidates),
        open5m_cancel_messages=int(eligible.sum()),
        candidate_original_quantity_known=0,
        candidate_remainder_equality_unknown=len(candidates))
    if len(candidates):
        ordered = np.sort(all_seq.to_numpy())
        positions = np.searchsorted(ordered, candidates.seq.to_numpy())
        previous = np.where(positions > 0, ordered[np.maximum(positions - 1, 0)], -1)
        result['candidate_immediate_previous_stock_event_is_trade'] = int(
            (previous == candidates.trade_seq.to_numpy()).sum())
        result['candidate_native_sequence_adjacent'] = int(
            (candidates.seq.to_numpy() - candidates.trade_seq.to_numpy() == 1).sum())
    else:
        result['candidate_immediate_previous_stock_event_is_trade'] = 0
        result['candidate_native_sequence_adjacent'] = 0
    return result


def stock_worker(payload):
    day, code = payload
    begin = time.perf_counter()
    cpu = time.process_time()
    frames = [TABLES[t].iloc[INDICES[t].get(code, [])] for t in ('order', 'trade', 'cancel')]
    value = audit_stock(*frames, day)
    return dict(value, wall_seconds=time.perf_counter() - begin,
                cpu_seconds=time.process_time() - cpu)


def registered_frame(source, expected, cache):
    """POSIX不可读时从已授权对象入口读入内存，不生成重复的大文件。"""
    for candidate in (cache, source):
        try:
            if candidate.stat().st_size == expected['bytes'] and sha(candidate) == expected['sha256']:
                return pd.read_parquet(candidate), dict(path=str(candidate), method='verified_file')
        except (FileNotFoundError, PermissionError):
            pass
    relative = source.relative_to('/home/wenjie/hdd-store')
    raw = subprocess.run(['mc', 'cat', 'quota/wenjie/' + relative.as_posix()],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=120).stdout
    if len(raw) != expected['bytes'] or hashlib.sha256(raw).hexdigest() != expected['sha256']:
        raise ValueError('registered evidence bytes differ')
    return pd.read_parquet(io.BytesIO(raw)), dict(path=str(source), method='verified_object_memory')


def all_security_cancel_only(day, root=SOURCE):
    """复核原604身份的全证券范围；不查询、不导出订单身份明细。"""
    registry = {f['path']: f for f in json.loads((root / 'storage.json').read_text())['files']}
    source = root / 'order-ids' / day / 'first-appearance.parquet'
    expected = registry[str(source)]
    baseline, source_receipt = registered_frame(source, expected, HOT / 'order-ids' / day / source.name)
    audit_source = Path(__file__).resolve().parents[1] / 'reports/2026-10/2026-10-14-sse-original-order-number-evidence/cancel-completed.json'
    record = next(r for r in json.loads(audit_source.read_text())['days'] if r['date'] == day)
    parts, page_receipts = [], []
    for number, item in enumerate(record['cancel_pages']):
        if registry[item['path']]['sha256'] != item['sha256']:
            raise ValueError('registered cancel source identity differs')
        cache = HOT / 'cancel-ids' / day / 'raw' / f'cancel-page-{number:04}.parquet'
        frame, receipt = registered_frame(Path(item['path']), item, cache)
        parts.append(frame)
        page_receipts.append(dict(receipt, sha256=item['sha256']))
    cancel = pd.concat(parts, ignore_index=True)
    baseline['code'] = baseline.code.astype(str).str.split('.').str[0]
    cancel['code'] = cancel.code.astype(str).str.split('.').str[0]
    known = pd.MultiIndex.from_frame(baseline[KEY])
    missing = cancel.loc[~pd.MultiIndex.from_frame(cancel[KEY]).isin(known)].copy()
    first = missing.sort_values('seq', kind='stable').drop_duplicates(KEY)
    first['prefix'] = first.code.str[:3]
    first['time_band'] = pd.to_datetime(first.data_time).dt.floor('30s').dt.strftime('%H:%M:%S')
    stock = first.code.str[:3].isin(('600', '601', '603', '605', '688', '689'))
    identity = hashlib.sha256(first[KEY + ['seq']].to_csv(index=False).encode()).hexdigest()
    return dict(baseline_source=source_receipt, baseline_sha256=expected['sha256'],
        cancel_sources=page_receipts, baseline_identities=len(baseline), cancel_only_identities=len(first),
        cancel_only_messages=len(missing), stock_cancel_only_identities=int(stock.sum()),
        other_security_cancel_only_identities=int((~stock).sum()), identity_sha256=identity,
        by_prefix=first.groupby('prefix').size().to_dict(),
        by_channel=first.groupby('channel_no').size().to_dict(),
        by_time_band=first.groupby('time_band').size().to_dict(),
        by_security=first.groupby('code').size().to_dict(),
        evidence_scope='400000–999999 before 09:35; A/T references from registered first appearances')


def main():
    global TABLES, INDICES
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--workers', type=int, choices=(4, 8, 16), default=16)
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('company cache execution requires wenjie')
    import pyarrow as pa
    pa.set_cpu_count(1)
    started = time.perf_counter()
    catalog = json.loads((SOURCE / 'inputs.json').read_text())
    result = dict(schema='sse-automatic-cancel-publication-audit-v1', days=[], new_queries=0,
                  workers=args.workers, script_sha256=sha(__file__))
    for day in ('2024-01-02', '2026-06-30'):
        entry = next(r for r in catalog['days'] if r['market'] == 'XSHG' and r['date'] == day)
        all_security = all_security_cancel_only(day)
        print(json.dumps(dict(date=day, all_security_cancel_only=all_security['cancel_only_identities'],
                              stock_cancel_only=all_security['stock_cancel_only_identities'])), flush=True)
        begin = time.perf_counter()
        root = Path(entry['root'])
        manifests = {}
        for table in ('order', 'trade', 'cancel'):
            path = root / (table + '-complete.json')
            if sha(path) != entry['manifests'][table]:
                raise ValueError('catalog manifest identity differs')
            manifest = json.loads(path.read_text())
            manifests[table] = dict(path=str(path), sha256=sha(path), pages=len(manifest['files']),
                rows=sum(f['rows'] for f in manifest['files']))
            TABLES[table] = load_raw(root, table)
            INDICES[table] = TABLES[table].groupby('code', sort=False).indices
        read_seconds = time.perf_counter() - begin
        codes = sorted(set().union(*(g.keys() for g in INDICES.values())))
        begin = time.perf_counter()
        with ProcessPoolExecutor(max_workers=args.workers, mp_context=multiprocessing.get_context('fork')) as pool:
            records = list(pool.map(stock_worker, ((day, c) for c in codes), chunksize=4))
        compute_seconds = time.perf_counter() - begin
        fields = ('cancel_only_orders', 'cancel_only_messages', 'cancel_without_prior_a_messages',
                  'cancel_without_any_a_messages', 'same_timestamp_prior_trade_without_prior_a',
                  'candidate_original_quantity_known', 'candidate_remainder_equality_unknown',
                  'candidate_immediate_previous_stock_event_is_trade', 'candidate_native_sequence_adjacent')
        record = dict(date=day, stock_days=len(records), sources=manifests,
            totals={k: sum(r[k] for r in records) for k in fields},
            exceptions=[r for r in records if r['cancel_without_prior_a_messages']],
            read_seconds=read_seconds, compute_seconds=compute_seconds,
            compute_cpu_seconds=sum(r['cpu_seconds'] for r in records),
            all_security=all_security)
        result['days'].append(record)
        write(args.output, result)
        print(json.dumps({k: record[k] for k in ('date', 'stock_days', 'totals', 'read_seconds', 'compute_seconds')}), flush=True)
        TABLES, INDICES = {}, {}
    result['wall_seconds'] = time.perf_counter() - started
    write(args.output, result)


if __name__ == '__main__':
    main()
