"""固定样本的全天底层认证；源行与逐事件状态仅驻留公司服务器内存。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict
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
from algobench.audits.server_inputs import ROOT, write, load_raw, sha
from snapshot.events import build_event_stream
from snapshot.io import DataTimeInterval, process_peak_rss_bytes
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
from snapshot.snapshot import _native_snapshot_book, apply_native_snapshot_event, build_snapshots, snapshot_source_intervals
from snapshot.sessions import is_continuous_time, phase_for_time
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.event_prestate import build_event_prestate
from algobench import event_prestate_accel
from algobench.szse_replay import ReplayPlan
from diagnose_szse_snapshots import align_positions, levels, signature, number
from szse_quiet_snapshots import COLUMNS, read_snapshots

DAYS = ('2024-07-08', '2025-06-30', '2026-06-30')
CODES = ('000001', '002131', '300487', '300750')
EXCEPTIONS = (('2024-07-08', '002237'), ('2026-06-30', '302132'))
PARTS = ('09:15:00', '09:30:00', '10:30:00', '13:00:00', '14:00:00', '15:05:00')
TABLES = ('order', 'trade', 'cancel')
INPUTS = {}


def raw_ledger(source):
    """直接从三表按 ID 求和；不使用回放分类、计划或状态更新代码。"""
    orders, trades, cancels = source
    quantities = orders.set_index('order_id').qty
    fills = pd.concat([trades.set_index(name).qty for name in ('bid_id', 'ask_id')]).groupby(level=0).sum()
    removed = cancels.groupby('order_id').qty.sum()
    unknown = set(fills.index) | set(removed.index)
    unknown.difference_update(quantities.index)
    live = quantities - fills.reindex(quantities.index, fill_value=0) - removed.reindex(quantities.index, fill_value=0)
    return dict(orders=len(orders), duplicate_order_ids=int(quantities.index.duplicated().sum()),
        unknown_references=len(unknown), negative_remaining_orders=int(live.lt(0).sum()),
        submitted_quantity=int(quantities.sum()), executed_legs_quantity=int(fills.sum()),
        cancelled_quantity=int(removed.sum()), remaining_quantity=int(live.sum())), live


def offset_fit(positions, stamps, *, start, end):
    """成交三元组约束时间区间；偶数 3 秒格训练，奇数格留出。"""
    selected = [(i, row) for i, row in enumerate(positions)
        if start <= row['snapshot_ns'] < end and row['volume_position'] >= 0]
    training = [(i, row) for i, row in selected if ((row['snapshot_ns']-start)//3_000_000_000)%2 == 0]
    heldout = [(i, row) for i, row in selected if ((row['snapshot_ns']-start)//3_000_000_000)%2 == 1]
    if not training:
        return dict(status='no_training_triples', training=0, heldout=len(heldout)), []
    lower = max(int(stamps[row['interval_low']])-row['snapshot_ns'] for _, row in training)
    upper = min((int(stamps[row['interval_high']+1]) if row['interval_high']+1 < len(stamps) else end)
        -row['snapshot_ns'] for _, row in training)
    if lower >= upper:
        return dict(status='no_fixed_offset', training=len(training), heldout=len(heldout),
            lower_ms=lower/1e6, upper_ms=upper/1e6), []
    delta = 0 if lower <= 0 < upper else (lower+upper)//2
    return dict(status='fitted', training=len(training), heldout=len(heldout),
        offset_ms=delta/1e6, lower_ms=lower/1e6, upper_ms=upper/1e6), [
        (i, row['snapshot_ns']+delta) for i, row in heldout]


def certify_stock(key, *, prefix_only=False):
    begin, cpu = time.perf_counter(), time.process_time()
    day, code = key
    source, snapshots = INPUTS[key]
    output = dict(date=day, code=code, role='known-exception' if key in EXCEPTIONS else 'fixed-sample')
    ledger, remaining = raw_ledger(source)
    output['raw_ledger'] = ledger
    events = build_event_stream(*source)
    output['source'] = dict(rows={name:len(frame) for name, frame in zip(TABLES, source)},
        canonical_sha256=hashlib.sha256(pd.util.hash_pandas_object(events, index=False).to_numpy(np.uint64).tobytes()).hexdigest(),
        snapshot_rows=len(snapshots))
    if not len(events):
        output['status'] = 'no_source_events'
        return output
    if prefix_only:
        events = events.loc[events.ts < pd.Timestamp(day+' 09:35:00')].reset_index(drop=True)
    output['processed_events'] = len(events)
    try:
        if prefix_only:
            normalized = events.rename(columns={'evtype':'etype', 'price_i':'price_tick'})
            normalized['event_pos'] = np.arange(len(normalized), dtype=np.int64)
            plan = ReplayPlan.from_events(normalized)
            from algobench.szse_replay import SZSEReplayBook
            from algobench.replay_options import ReplayOptions, validate_replay_plan
            validate_replay_plan(ReplayOptions.corrected(), plan)
            book = SZSEReplayBook(plan, validate=True)
        else:
            book, normalized = _native_snapshot_book(events, date=day)
        output['plan_diagnostics'] = book.plan.diagnostics
        stamps = pd.to_datetime(normalized.ts).to_numpy(dtype='datetime64[ns]').astype(np.int64)
        if np.any(np.diff(stamps) < 0):
            raise ValueError('source timestamp regresses in native sequence')
        positions, _ = align_positions(normalized, snapshots) if len(snapshots) and not prefix_only else ([], stamps)
        output['snapshot_alignment'] = dict(Counter(row['status'] for row in positions))
        output['snapshot_phase_counts'] = dict(Counter(phase_for_time(pd.Timestamp(row['snapshot_ns'])) for row in positions))
        expected = [signature(levels(row)) for row in snapshots.to_dict('records')] if positions else []
        checks, fits = [], {}
        for name, start, end in (('AM', '09:30:00', '11:30:00'), ('PM', '13:00:00', '14:57:00')):
            fits[name], chosen = offset_fit(positions, stamps,
                start=pd.Timestamp(day+' '+start).value, end=pd.Timestamp(day+' '+end).value)
            checks.extend(chosen)
        output['clock_fits'] = fits
        requests, probes = defaultdict(list), {}
        for index, stamp in checks:
            pos = int(np.searchsorted(stamps, stamp, side='right')-1)
            if pos >= 0:
                requests[pos].append(index)
        for index, row in enumerate(positions):
            if row['volume_position'] < 0 or not is_continuous_time(pd.Timestamp(row['snapshot_ns'])):
                continue
            # 区间兼容只证明存在可行切点；结果单列，不能代替留出时间认证。
            lo = row['interval_low']
            probe = probes.setdefault(lo, dict(high=row['interval_high'], wanted=defaultdict(list)))
            probe['wanted'][expected[index]].append(index)
        anchors = pd.to_datetime([day+' '+clock for clock in
            ('09:15:00','09:25:00','09:30:00','10:30:00','11:30:00','12:00:00','13:00:00','14:30:00','14:57:00','15:00:00')])
        if not prefix_only:
            anchors = anchors.union(pd.DatetimeIndex([events.ts.iloc[-1]]))
        else:
            anchors = pd.DatetimeIndex([events.ts.iloc[-1]])
        anchor_positions = defaultdict(list)
        for anchor in anchors:
            anchor_positions[int(np.searchsorted(stamps, anchor.value, side='right')-1)].append(anchor)
        captured = {anchor: ([],[],[],[]) for anchor in anchor_positions.get(-1, [])}
        compatible, held_equal = set(), 0
        active = None
        for pos, event in enumerate(normalized.itertuples(index=False)):
            apply_native_snapshot_event(book, event)
            if pos in probes:
                active = probes[pos]
            if active is not None and pos > active['high']:
                active = None
            if active is not None or pos in requests:
                actual = signature([book.depth(side, 10) for side in ('B','S')])
                if active is not None:
                    compatible.update(active['wanted'].get(actual, []))
                held_equal += sum(actual == expected[i] for i in requests.get(pos, []))
            if pos in anchor_positions:
                bp,bq = book.depth('B'); ap,aq = book.depth('S')
                for anchor in anchor_positions[pos]:
                    captured[anchor] = (bp,bq,ap,aq)
        output['strict_invariants'] = book.finalize(end=pd.Timestamp(day+' 15:05:00'))
        output['strict_invariants'].pop('market_best_seconds', None)
        differences = [oid for oid, qty in remaining.items()
            if int(qty) != (book.orders[int(oid)].remaining if int(oid) in book.orders else 0)] if not prefix_only else []
        output['independent_ledger_state_differences'] = len(differences)
        output['external_ten_levels'] = dict(heldout_compared=sum(map(len, requests.values())),
            heldout_equal=held_equal, interval_compatible=len(compatible),
            interval_compared=sum(row['volume_position'] >= 0 and is_continuous_time(pd.Timestamp(row['snapshot_ns'])) for row in positions),
            interval_scope='continuous-only; auction quotations use a different representation')
        if len(snapshots) and not prefix_only:
            last = snapshots.iloc[int(pd.to_datetime(snapshots.source_event_time).argmax())]
            trades = source[1].sort_values('seq',kind='stable')
            actual = (int(trades.qty.sum()),len(trades),int(round(float(trades.price.iloc[-1])*10000)) if len(trades) else 0)
            quoted = (number(last.total_volume),number(last.num_trades),number(last.last_price,10000))
            output['terminal_trade_statistics'] = dict(equal=actual == quoted,
                volume_equal=actual[0] == quoted[0], count_equal=actual[1] == quoted[1], last_price_equal=actual[2] == quoted[2])
        if not prefix_only:
            public = build_snapshots(events, code=code, date=day, grid_ms=3000, top_n=10, sample_times=anchors)
            mismatch = 0
            for row in public.itertuples(index=False):
                mismatch += (row.bid_px,row.bid_sz,row.ask_px,row.ask_sz) != captured[row.dt]
            output['public_full_day'] = dict(anchors=len(anchors), different_full_books=mismatch,
                phases=sorted(set(public.phase)), source_contract=public.attrs['snapshot_replay_contract'])
            prefix = events.loc[events.ts < pd.Timestamp(day+' 09:35:00')].reset_index(drop=True)
            native = prefix.rename(columns={'evtype':'etype', 'price_i':'price_tick'})
            native['event_pos'] = np.arange(len(native), dtype=np.int64)
            try:
                windows = split_event_windows(canonicalize_event_block(native))
                slow = build_event_prestate(windows, accelerated=False)
                fast = build_event_prestate(windows, accelerated=True)
                if not fast.attrs.get('szse_replay_accelerated') or event_prestate_accel.njit is None:
                    raise ValueError('real certification requires the actual Numba kernel')
                pd.testing.assert_frame_equal(slow, fast, check_exact=True)
                pd.testing.assert_frame_equal(slow.attrs['szse_post_state_frame'].frame,
                    fast.attrs['szse_post_state_frame'].frame, check_exact=True)
                output['numeric_open5m'] = dict(status='exact', rows=len(fast), columns=len(fast.columns), post_rows=len(fast.attrs['szse_post_state_frame'].frame))
            except (ValueError, AssertionError) as exc:
                output['numeric_open5m'] = dict(status='rejected', error=str(exc)[:1200])
        good = not any(ledger[name] for name in ('duplicate_order_ids','unknown_references','negative_remaining_orders'))
        good &= not differences and not book.counts and not output['strict_invariants']['conservation_violations']
        good &= output.get('terminal_trade_statistics',{}).get('equal',True)
        output['status'] = 'invariants_passed' if good else 'invariant_failure'
    except (ValueError, KeyError, AssertionError) as exc:
        output['status'] = 'rejected'
        output['error'] = str(exc)[:2000]
    output.update(wall_seconds=time.perf_counter()-begin, cpu_seconds=time.process_time()-cpu,
        peak_rss_bytes=process_peak_rss_bytes())
    return output


def run_pool(keys, workers, *, prefix_only=False):
    started = time.perf_counter()
    records = []
    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('fork')) as pool:
        futures = [pool.submit(certify_stock, key, prefix_only=prefix_only) for key in keys]
        for future in as_completed(futures):
            result = future.result()
            records.append(result)
            print(json.dumps(dict(event='certified', date=result['date'], code=result['code'],
                status=result['status'], prefix_only=prefix_only, completed=len(records), total=len(keys))), flush=True)
    wall = time.perf_counter()-started
    cpu = sum(row.get('cpu_seconds', 0.) for row in records)
    count = sum(row.get('processed_events',0) for row in records if row['status'] == 'invariants_passed')
    return dict(workers=workers, wall_seconds=wall, cpu_seconds=cpu, average_active_cores=cpu/wall,
        input_rows_per_second=count/wall, records=sorted(records, key=lambda r:(r['date'],r['code'])))


def certify_quote_consumer(key):
    """只认证报价和时间网格；不调用生命周期、聚类或因子评分。"""
    from algobench.bars import build_l1_series, sample_bars
    from lowlat.book_replay import replay_best_quotes
    begin,cpu = time.perf_counter(),time.process_time()
    day,code = key
    source,_ = INPUTS[key]
    events = build_event_stream(*source)
    result = dict(date=day,code=code,source_events=len(events),
        source_sha256=hashlib.sha256(pd.util.hash_pandas_object(events,index=False).to_numpy(np.uint64).tobytes()).hexdigest())
    try:
        normalized = events.rename(columns={'evtype':'etype','price_i':'price_tick'})
        normalized['event_pos'] = np.arange(len(normalized),dtype=np.int64)
        reference = build_event_prestate(split_event_windows(canonicalize_event_block(normalized)))
        if event_prestate_accel.njit is None or not reference.attrs.get('szse_replay_accelerated'):
            raise ValueError('consumer certification requires actual Numba replay')
        post = reference.attrs['szse_post_state_frame'].frame.drop_duplicates('seq').set_index('seq')
        pre = reference.drop_duplicates('seq').set_index('seq')
        l1 = build_l1_series(events)
        low = replay_best_quotes(events).set_index('seq')
        selected = l1.set_index('seq').loc[post.index]
        for name,target in (('bid','best_bid_tick_pre'),('ask','best_ask_tick_pre'),
            ('bidqty','best_bid_qty_pre'),('askqty','best_ask_qty_pre')):
            if not np.array_equal(selected[name].to_numpy(np.int64),post[target].fillna(0).clip(lower=0).to_numpy(np.int64)):
                raise ValueError('L1 differs from numeric post-state: '+name)
        for side in ('bid','ask'):
            for phase,expected in (('before',pre),('after',post)):
                actual = low.loc[expected.index,'best_'+side+'_'+phase].to_numpy(np.int64)
                wanted = expected['best_'+side+'_tick_pre'].fillna(0).clip(lower=0).to_numpy(np.int64)
                if not np.array_equal(actual,wanted):
                    raise ValueError('lowlat differs from numeric '+phase+' state')
        bars = sample_bars(events,seconds=1)
        ordered = l1.sort_values(['ts','event_pos'],kind='stable')
        positions = np.searchsorted(pd.to_datetime(ordered.ts).astype('int64').to_numpy(),
            pd.to_datetime(bars.bucket_ts).astype('int64').to_numpy(),side='right')-1
        selected = positions >= 0
        for source_name,bar_name in (('bid','bid_1s'),('ask','ask_1s'),('bidqty','bidqty_1s'),('askqty','askqty_1s')):
            if not np.array_equal(bars.loc[selected,bar_name].to_numpy(np.int64),
                ordered.iloc[positions[selected]][source_name].to_numpy(np.int64)):
                raise ValueError('second grid violates causal asof: '+bar_name)
        result.update(status='exact',numeric_rows=len(reference),checked_event_states=len(post),checked_bars=len(bars))
    except (ValueError,AssertionError) as exc:
        result.update(status='rejected',error=str(exc)[:1200])
    result.update(wall_seconds=time.perf_counter()-begin,cpu_seconds=time.process_time()-cpu)
    return result


def certify_existing_consumers(root,output):
    day = '2026-06-30'
    codes = (*CODES,'302132')
    manifests = {}
    for table in TABLES:
        path = root/(table+'-complete.json')
        manifest = json.loads(path.read_text())
        if manifest['date'] != day or manifest['market'] != 'XSHE':
            raise ValueError('existing cache source identity differs')
        manifests[table] = dict(manifest_sha256=sha(path),files=len(manifest['files']),fields=manifest['fields'])
    frames = {table:load_raw(root,table,codes=codes) for table in TABLES}
    for frame in frames.values():
        stamps = pd.to_datetime(frame.data_time)
        if stamps.isna().any() or not stamps.dt.normalize().eq(pd.Timestamp(day)).all() or stamps.ge(pd.Timestamp(day+' 09:35:00')).any():
            raise ValueError('existing cache exceeds the fixed evidence cutoff')
    for code in codes:
        INPUTS[(day,code)] = (tuple(frames[table].loc[frames[table].code.astype(str).eq(code)].copy() for table in TABLES),pd.DataFrame())
    started = time.perf_counter()
    with ProcessPoolExecutor(max_workers=4,mp_context=multiprocessing.get_context('fork')) as pool:
        records = list(pool.map(certify_quote_consumer,[(day,code) for code in codes]))
    result = dict(source_commit=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
        source_root=str(root),manifests=manifests,new_queries=0,raw_persistence=False,factor_recomputation=False,
        wall_seconds=time.perf_counter()-started,workers=4,records=records)
    write(output/'consumer-certificate.json',result)
    print(json.dumps(result),flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--days', nargs='+', choices=DAYS, default=list(DAYS))
    parser.add_argument('--consumer-cache',type=Path)
    args = parser.parse_args()
    if os.name != 'posix' or 'guard-native-replay-' not in Path('/proc/self/cgroup').read_text():
        raise SystemExit('company-server guard is required')
    args.output.mkdir(parents=True, exist_ok=True)
    if args.consumer_cache is not None:
        certify_existing_consumers(args.consumer_cache,args.output)
        return
    started = time.perf_counter()
    query_metrics = []
    result = dict(source_commit=subprocess.check_output(['git','rev-parse','HEAD'], cwd=ROOT, text=True).strip(),
        raw_persistence=False, factor_recomputation=False, query_limit=300, query_byte_limit=4<<30,
        intervals=PARTS, source_fields=dict(snapshot=list(COLUMNS)+['total_volume','num_trades','last_price']),
        query_metrics=query_metrics, days=args.days)
    write(args.output/'manifest.json', result)
    for day in args.days:
        codes = list(CODES)+[code for d,code in EXCEPTIONS if d == day]
        frames = {code:{table:[] for table in TABLES} for code in codes}
        for interval_item in snapshot_source_intervals(day):
            low,high = interval_item.start_inclusive.split(' ')[1], interval_item.end_exclusive.split(' ')[1]
            if sum(m.get('query_count',1) for m in query_metrics)+len(codes)*3+len(codes) > 300:
                raise RuntimeError('certification query count budget exhausted')
            if sum(m.get('bytes_read',0) for m in query_metrics)+(len(codes)*3+len(codes))*(64<<20) > 4<<30:
                raise RuntimeError('certification query byte reservation exhausted')
            interval = (interval_item,)
            plan = QueryPlan.for_research(day, codes, tables=TABLES,
                data_time_intervals_by_table={name:interval for name in TABLES})
            for raw in iter_raw_day_by_code(plan, arrow_threads=4,
                    telemetry_sink=lambda m: query_metrics.append(asdict(m))):
                for table in TABLES:
                    frames[raw.code][table].append(getattr(raw,table))
            print(json.dumps(dict(event='source_interval', day=day, low=low, high=high,
                returned_bytes=sum(m.get('bytes_read',0) for m in query_metrics))), flush=True)
            write(args.output/'manifest.json', result)
        quotes, metrics = read_snapshots(codes, day=day,
            columns=tuple(COLUMNS)+('total_volume','num_trades','last_price'),
            intervals=(DataTimeInterval(day+' 09:15:00', day+' 15:05:00'),))
        query_metrics.extend(metrics)
        for code in codes:
            INPUTS[(day,code)] = (tuple(pd.concat(frames[code][table],ignore_index=True) for table in TABLES), quotes.get(code,pd.DataFrame()))
        resident = sum(sum(int(frame.memory_usage(index=True,deep=True).sum()) for frame in source)+
            int(quote.memory_usage(index=True,deep=True).sum()) for source,quote in INPUTS.values())
        result['resident_input_bytes'] = resident
        if resident > 16<<30:
            raise RuntimeError('input RAM reservation exhausted')
        write(args.output/'manifest.json', result)
    keys = sorted(INPUTS)
    result['full_day'] = run_pool(keys,4)
    write(args.output/'certificate.json', result)
    result['benchmarks'] = []
    for workers in (4,8,16):
        result['benchmarks'].append(run_pool(keys,workers,prefix_only=True))
        write(args.output/'certificate.json', result)
    result['end_to_end_seconds'] = time.perf_counter()-started
    result['completed'] = True
    write(args.output/'certificate.json', result)
    print(json.dumps(dict(event='complete', seconds=result['end_to_end_seconds'])),flush=True)


if __name__ == '__main__':
    main()
