"""Vectorized initial matching timestamp and native channel adjacency audit."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
import os
from pathlib import Path
import runpy
import resource
import subprocess
import time

for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'ARROW_NUM_THREADS'):
    os.environ[name] = '1'
os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import numpy as np
import pandas as pd
from algobench.audits.server_inputs import sha, write
from snapshot.events import build_event_stream
from sirui_trading_window import active_monotonic
from audit_sse_native_certification_inputs import DATES, CacheIntegrityError
from certify_sse_native_replay_r2 import stage_day, remove_day

REPO = Path(__file__).resolve().parents[1]
ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-r3-20261022')
HOT = Path('/tmp/wenjie-sse-native-certification-r3-20261022')
KNOWN = {('2024-10-08', '688615'), ('2026-06-01', '600421'),
         ('2026-06-01', '600599'), ('2026-06-01', '600696')}
SCAN_COLUMNS = dict(order=('seq', 'channel_no', 'code', 'order_id', 'data_time'),
    trade=('seq', 'channel_no', 'code', 'bid_id', 'ask_id', 'side', 'data_time'),
    cancel=('seq', 'channel_no', 'code', 'order_id', 'data_time'))
_SCAN_EVENTS = None
_SCAN_DAY = None


def compact_tables(frames, day):
    """Project native identities already certified by r2 on the same file hashes."""
    parts = []
    for kind, source in zip(('order', 'trade', 'cancel'), frames):
        frame = source[list(SCAN_COLUMNS[kind])].copy()
        frame = frame.drop_duplicates().reset_index(drop=True)
        if frame.duplicated(['channel_no', 'seq']).any():
            raise ValueError('conflicting projected native identities')
        frame['ts'] = pd.to_datetime(frame.pop('data_time'), format='mixed')
        frame = frame.loc[frame.ts.lt(day + ' 09:35:00')]
        frame['etype'] = kind
        frame['code'] = frame.code.astype('string').str.slice(0, 6)
        for field in ('order_id', 'bid_id', 'ask_id'):
            if field not in frame:
                frame[field] = 0
        if 'side' not in frame:
            frame['side'] = ''
        parts.append(frame)
    events = pd.concat(parts, ignore_index=True)
    if events.duplicated(['channel_no', 'seq']).any():
        raise ValueError('cross-table native sequence conflict')
    return events.sort_values(['channel_no', 'seq'], kind='stable').reset_index(drop=True)


def canonical_tables(frames, day):
    frames = [f.copy() for f in frames]
    for frame in frames:
        for field in ('data_time', 'received_time'):
            if field in frame:
                frame[field] = pd.to_datetime(frame[field], format='mixed')
    events = build_event_stream(*frames).rename(columns={'evtype': 'etype', 'price_i': 'price_tick'})
    events = events.loc[events.ts.lt(day + ' 09:35:00')].copy()
    columns = [c for c in events if c != 'received_ts']
    if 'received_ts' in events:
        events = events.sort_values('received_ts', kind='stable')
    events = events.drop_duplicates(columns).sort_values(['channel_no', 'seq'], kind='stable').reset_index(drop=True)
    events['code'] = events.code.str.split('.').str[0]
    return events


def scan(events, day):
    events = events.copy()
    if 'channel_pos' not in events:
        events['channel_pos'] = events.groupby('channel_no', sort=False).cumcount()
        events['stock_pos'] = events.groupby(['channel_no', 'code'], sort=False).cumcount()
    clock = events.ts.dt.hour * 3600 + events.ts.dt.minute * 60 + events.ts.dt.second
    mask = events.etype.eq('trade') & events.side.isin(('B', 'S')) & clock.ge(34200) & clock.lt(34500)
    trades = events.loc[mask].copy()
    trades['active'] = np.where(trades.side.eq('B'), trades.bid_id, trades.ask_id)
    groups = trades.groupby(['channel_no', 'code', 'active'], sort=False)
    segments = groups.agg(trades=('seq', 'size'), first_seq=('seq', 'min'), last_seq=('seq', 'max'),
        first_ts=('ts', 'min'), last_ts=('ts', 'max'), first_channel_pos=('channel_pos', 'min'),
        last_channel_pos=('channel_pos', 'max'), first_stock_pos=('stock_pos', 'min'),
        last_stock_pos=('stock_pos', 'max')).reset_index()
    adds = events.loc[events.etype.eq('order'), ['channel_no', 'code', 'order_id', 'seq', 'ts', 'channel_pos']]
    if adds.duplicated(['channel_no', 'code', 'order_id']).any():
        raise ValueError('conflicting native adds in scan')
    adds = adds.rename(columns=dict(order_id='active', seq='add_seq', ts='add_ts', channel_pos='add_channel_pos'))
    segments = segments.merge(adds, on=['channel_no', 'code', 'active'], how='left', validate='one_to_one')
    segments['has_add'] = segments.add_seq.notna()
    segments['span_ns'] = (pd.concat([segments.last_ts, segments.add_ts], axis=1).max(axis=1) -
                           pd.concat([segments.first_ts, segments.add_ts], axis=1).min(axis=1)).astype('timedelta64[ns]').astype('int64')
    segments['known'] = segments.code.isin([code for date, code in KNOWN if date == day])
    segments['channel_intervening'] = segments.last_channel_pos - segments.first_channel_pos + 1 - segments.trades
    segments['same_stock_intervening'] = segments.last_stock_pos - segments.first_stock_pos + 1 - segments.trades
    segments['other_stock_intervening'] = segments.channel_intervening - segments.same_stock_intervening
    residual = segments.loc[segments.has_add]
    counts = dict(canonical_events=len(events), matching_segments=len(segments), residual_segments=len(residual),
        timestamp_exceptions=int(segments.span_ns.ne(0).sum()),
        timestamp_exceptions_outside_known=int((segments.span_ns.ne(0) & ~segments.known).sum()),
        residual_not_next_cached_channel_message=int(residual.add_channel_pos.ne(residual.last_channel_pos + 1).sum()),
        residual_sequence_not_plus_one=int(residual.add_seq.ne(residual.last_seq + 1).sum()),
        trade_segments_channel_interleaved=int(segments.channel_intervening.ne(0).sum()),
        trade_segments_same_stock_interleaved=int(segments.same_stock_intervening.ne(0).sum()),
        trade_segments_other_stock_interleaved=int(segments.other_stock_intervening.ne(0).sum()))
    exceptions = segments.loc[segments.span_ns.ne(0) | (segments.has_add &
        (segments.add_channel_pos.ne(segments.last_channel_pos + 1) | segments.add_seq.ne(segments.last_seq + 1)))]
    return dict(date=day, counts=counts,
        span_ns_distribution={str(int(k)): int(v) for k, v in segments.span_ns.value_counts().sort_index().items()},
        exception_samples=json.loads(exceptions.head(50).to_json(orient='records', date_format='iso', date_unit='ns')),
        sample_limit=50, channel_universe='all messages present in hash-verified registered three-table cache')


def scan_partition(positions):
    return scan(_SCAN_EVENTS.iloc[positions], _SCAN_DAY)


def main(args):
    global _SCAN_EVENTS, _SCAN_DAY
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        raise RuntimeError('r3 calculation requires wenjie')
    audit_path = REPO / 'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'
    if sha(audit_path) != '1504ea32f14444066c7c06ad3af1079c5877fb19b24fd0b3fc95af0cc982ee6a':
        raise CacheIntegrityError('input audit identity differs')
    audit = json.loads(audit_path.read_text())
    HOT.mkdir(exist_ok=True)
    all_rows = []
    for day in args.dates:
        target = args.root / 'matching' / f'{day}.json'
        if target.exists():
            prior = json.loads(target.read_text())
            if prior.get('scanner_sha256') != sha(__file__):
                raise ValueError('scanner receipt identity differs')
            all_rows.append(prior)
            continue
        start, cpu = active_monotonic(), time.process_time()
        children = resource.getrusage(resource.RUSAGE_CHILDREN)
        paths = stage_day(day, audit, HOT)
        frames = [pd.concat([pd.read_parquet(p, columns=list(SCAN_COLUMNS[t])) for p in paths[t]], ignore_index=True)
                  for t in ('order', 'trade', 'cancel')]
        events = compact_tables(frames, day)
        del frames
        events['channel_pos'] = events.groupby('channel_no', sort=False).cumcount()
        events['stock_pos'] = events.groupby(['channel_no', 'code'], sort=False).cumcount()
        buckets = pd.factorize(events.code, sort=True)[0] % 16
        _SCAN_EVENTS, _SCAN_DAY = events, day
        with ProcessPoolExecutor(max_workers=16, mp_context=multiprocessing.get_context('fork')) as pool:
            results = list(pool.map(scan_partition, [np.flatnonzero(buckets == i) for i in range(16)]))
        result = dict(date=day, counts=dict(sum((Counter(r['counts']) for r in results), Counter())),
            span_ns_distribution=dict(sum((Counter(r['span_ns_distribution']) for r in results), Counter())),
            exception_samples=sorted([r for p in results for r in p['exception_samples']],
                key=lambda r: (r['code'], r['active']))[:50], sample_limit=50, workers=16,
            channel_universe='all messages present in hash-verified registered three-table cache')
        child_end = resource.getrusage(resource.RUSAGE_CHILDREN)
        result.update(wall_seconds=active_monotonic() - start,
            cpu_seconds=time.process_time() - cpu + child_end.ru_utime + child_end.ru_stime - children.ru_utime - children.ru_stime,
            scanner_sha256=sha(__file__), revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip())
        _SCAN_EVENTS = None
        del events
        write(target, result)
        all_rows.append(result)
        remove_day(HOT / day, paths, args.root / 'matching')
        print(json.dumps(result), flush=True)
    counts = sum((Counter(r['counts']) for r in all_rows), Counter())
    write(args.root / 'matching-summary.json', dict(days=all_rows, counts=dict(counts),
        prediction_A=counts['timestamp_exceptions_outside_known'] == 0,
        selected_closure_contract=('sse-cutoff-same-timestamp-matching-v1' if counts['timestamp_exceptions_outside_known'] == 0
                                   else 'sse-cutoff-nonexhausting-execution-v1')))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--dates', nargs='+', choices=DATES, default=DATES)
    main(parser.parse_args())
