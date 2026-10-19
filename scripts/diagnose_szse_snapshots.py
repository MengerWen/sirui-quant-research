"""复用深市回放状态机，诊断单日快照成交对齐、档位差异和订单来源。"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
import gzip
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
from algobench.audits.server_inputs import OLD, load_raw, sha, write
from algobench.szse_replay import ReplayPlan, SZSEReplayBook
from snapshot.events import build_event_stream
from szse_quiet_snapshots import DAY, quiet_frames

TABLES, INDICES, SNAPSHOTS = {}, {}, {}
DETAIL = False
PROBE_INTERVALS = False
OFFSET_FIT = False
OPEN = pd.Timestamp(DAY + ' 09:30:00').value
END = pd.Timestamp(DAY + ' 09:35:00').value
TICK = 100


def number(value, scale=1):
    try:
        result = float(value)
        return int(round(result * scale)) if np.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def levels(row):
    result = []
    for side in ('bid', 'ask'):
        prices, quantities = [], []
        for i in range(1, 11):
            price, qty = number(row[f'{side}_price_{i}'], 10000), number(row[f'{side}_qty_{i}'])
            if price is not None and qty is not None and price > 0 and qty > 0:
                prices.append(price)
                quantities.append(qty)
        result.append((prices, quantities))
    return result


def signature(depth):
    return tuple(tuple(part) for side in depth for part in side)


def align_positions(events, snapshots):
    """三元组限定的闭区间内，取快照时间对应位置；不使用盘口选择位置。"""
    stamps = pd.to_datetime(events.ts).to_numpy(dtype='datetime64[ns]').astype(np.int64)
    snap_times = pd.to_datetime(snapshots.source_event_time).to_numpy(dtype='datetime64[ns]').astype(np.int64)
    # 与旧顺序扫描相同：出现首个严格晚于快照的事件前，提交该幅快照。
    causal = np.searchsorted(np.maximum.accumulate(stamps), snap_times, side='right') - 1
    trades = np.flatnonzero(events.etype.to_numpy() == 'trade')
    cumulative = np.cumsum(events.qty.to_numpy(np.int64)[trades], dtype=np.int64)
    prices = events.price_tick.to_numpy(np.int64)[trades]
    volume_index = {int(v): i for i, v in enumerate(cumulative)}
    output = []
    for i, row in enumerate(snapshots.to_dict('records')):
        volume, count, last = number(row['total_volume']), number(row['num_trades']), number(row['last_price'], 10000)
        j = volume_index.get(volume)
        status = 'no_volume_match'
        if j is not None:
            status = 'trade_count_mismatch' if count != j + 1 else 'last_price_mismatch' if last != int(prices[j]) else 'matched'
        lo = hi = chosen = -1
        if status == 'matched':
            lo = int(trades[j])
            hi = int(trades[j + 1] - 1) if j + 1 < len(trades) else len(events) - 1
            chosen = int(np.clip(causal[i], lo, hi))
        output.append(dict(timestamp_position=int(causal[i]), volume_position=chosen,
            interval_low=lo, interval_high=hi, status=status, snapshot_ns=int(snap_times[i]),
            volume_trade_ns=int(stamps[lo]) if lo >= 0 else None,
            position_ns=int(stamps[chosen]) if chosen >= 0 else None,
            interval_events=hi-lo+1 if lo >= 0 else 0))
    return output, stamps


def fit_snapshot_offset(positions, event_times, *, day=DAY):
    """只用偶数三秒网格上的成交区间拟合固定偏移，奇数网格留作验收。"""
    OPEN = pd.Timestamp(day + ' 09:30:00').value
    END = pd.Timestamp(day + ' 09:35:00').value
    lows, highs = [], []
    for row in positions:
        parity = ((row['snapshot_ns']-OPEN)//3_000_000_000)%2
        if parity or row['volume_position']<0:
            continue
        lo, hi = row['interval_low'], row['interval_high']
        lows.append(int(event_times[lo])-row['snapshot_ns'])
        highs.append((int(event_times[hi+1]) if hi+1<len(event_times) else END)-row['snapshot_ns'])
    if not lows:
        return dict(status='no_training_trades',training_samples=0)
    lower, upper = max(lows), min(highs)
    if lower>=upper:
        return dict(status='no_fixed_offset_intersection',training_samples=len(lows),lower_ms=lower/1e6,upper_ms=upper/1e6)
    offset = 0 if lower<=0<upper else (lower+upper)//2
    return dict(status='fitted',training_samples=len(lows),lower_ms=lower/1e6,upper_ms=upper/1e6,offset_ns=offset,offset_ms=offset/1e6)


def level_differences(actual, expected, side):
    """只对双方可见十档的共同价格覆盖区间归因，避免把第十一档误记为缺失。"""
    ap, aq = actual
    ep, eq = expected
    amap, emap = dict(zip(ap, aq)), dict(zip(ep, eq))
    reverse = side == 'B'
    all_prices = sorted(set(ap) | set(ep), reverse=reverse)
    first = next((i + 1 for i in range(max(len(ap), len(ep)))
                  if (ap[i:i+1], aq[i:i+1]) != (ep[i:i+1], eq[i:i+1])), None)
    result = []
    for price in all_prices:
        if len(ap) == 10 and ((price < ap[-1]) if reverse else (price > ap[-1])):
            continue
        if len(ep) == 10 and ((price < ep[-1]) if reverse else (price > ep[-1])):
            continue
        av, ev = amap.get(price, 0), emap.get(price, 0)
        if av == ev:
            continue
        kind = 'quantity' if price in amap and price in emap else 'replay_extra' if price in amap else 'replay_missing'
        best = ep[0] if ep else ap[0] if ap else price
        rank = ap.index(price) + 1 if price in amap else ep.index(price) + 1
        result.append(dict(side=side, first_rank=first, level_rank=rank, kind=kind,
            price_tick=price, replay_qty=av, snapshot_qty=ev, delta_qty=av-ev,
            distance_ticks=abs(price-best)/TICK))
    return result


class DiagnosticBook(SZSEReplayBook):
    """只加订单价位索引和选定检查点，交易状态转换全部交给既有实现。"""
    def __init__(self, plan, *, fix_a, fix_c, validate=False):
        super().__init__(plan, fix_a=fix_a, fix_c=fix_c, validate=validate)
        self.level_orders = defaultdict(set)

    def finish_event(self):
        published = super().finish_event()
        changed = list(published)
        if self.current.etype == 'order':
            changed.append(int(self.current.order_id))
        for oid in changed:
            state = self.orders[oid]
            if state.resting and state.remaining > 0:
                self.level_orders[(state.side, state.price_i)].add(oid)
        return published

    def checkpoint(self):
        return [self.depth(side, 10) for side in ('B', 'S')]


def audit_stock(source, snapshots, code, *, day=DAY, replay_plan=None, validate=False,
                probe_intervals=None, fit_offset=None):
    OPEN = pd.Timestamp(day + ' 09:30:00').value
    END = pd.Timestamp(day + ' 09:35:00').value
    probe_intervals = PROBE_INTERVALS if probe_intervals is None else probe_intervals
    fit_offset = OFFSET_FIT if fit_offset is None else fit_offset
    events = build_event_stream(*source).rename(columns={'evtype':'etype', 'price_i':'price_tick'})
    plan = ReplayPlan.from_tables(*source, day=day) if replay_plan is None else replay_plan
    positions, event_times = align_positions(events, snapshots) if len(snapshots) else ([], np.array([], dtype=np.int64))
    offset_fit = fit_snapshot_offset(positions,event_times,day=day) if fit_offset else {}
    if offset_fit.get('status')=='fitted':
        shifted = np.asarray([a['snapshot_ns']+offset_fit['offset_ns'] for a in positions],dtype=np.int64)
        shifted_positions = np.searchsorted(np.maximum.accumulate(event_times),shifted,side='right')-1
    quiet = {ts for ts, _ in quiet_frames(snapshots, event_times,day=day)} if len(snapshots) else set()
    expected = [levels(r) for r in snapshots.to_dict('records')]
    requests = defaultdict(list)
    probes = {}
    found = {name:{} for name in ('original','AC')}
    counts, distributions, attribution, first_differences = Counter(), defaultdict(Counter), Counter(), Counter()
    for i, alignment in enumerate(positions):
        counts['snapshots'] += 1
        is_quiet = alignment['snapshot_ns'] in quiet
        counts['quiet_snapshots'] += is_quiet
        counts['alignment_' + alignment['status']] += 1
        if is_quiet:
            counts['quiet_alignment_' + alignment['status']] += 1
        for method, key in (('timestamp', 'timestamp_position'), ('volume', 'volume_position')):
            if alignment[key] >= 0:
                requests[alignment[key]].append((method, i, is_quiet))
        if offset_fit.get('status')=='fitted' and shifted_positions[i]>=0:
            requests[int(shifted_positions[i])].append(('offset',i,is_quiet))
        if alignment['volume_position'] >= 0:
            if probe_intervals and is_quiet:
                probe = probes.setdefault(alignment['interval_low'],dict(high=alignment['interval_high'],targets=defaultdict(list)))
                probe['targets'][signature(expected[i])].append(i)
            for subset in (('all', 'quiet') if is_quiet else ('all',)):
                distributions[subset+'_position_lag_ms'][str((alignment['snapshot_ns']-alignment['position_ns'])/1e6)] += 1
                distributions[subset+'_trade_lag_ms'][str((alignment['snapshot_ns']-alignment['volume_trade_ns'])/1e6)] += 1
                distributions[subset+'_interval_events'][str(alignment['interval_events'])] += 1
    books = {'original':DiagnosticBook(plan, fix_a=False, fix_c=False,validate=validate),
             'AC':DiagnosticBook(plan, fix_a=True, fix_c=True,validate=validate)}
    trade_total = Counter()
    last_change = {}
    for row in source[1].itertuples(index=False):
        for oid in (int(row.bid_id), int(row.ask_id)):
            trade_total[oid] += int(row.qty)
            last_change[oid] = max(last_change.get(oid, 0), pd.Timestamp(row.data_time).value)
    cancelled_total = Counter()
    for row in source[2].itertuples(index=False):
        oid = int(row.order_id)
        cancelled_total[oid] += int(row.qty)
        last_change[oid] = max(last_change.get(oid, 0), pd.Timestamp(row.data_time).value)
    differences, orders, alignments = [], [], []
    active_probe = None
    for position, event in enumerate(events.itertuples(index=False)):
        if event.etype == 'order' and event.ord_type in ('U', 'M') and event.price_tick > 0 and pd.Timestamp(event.ts).value >= OPEN:
            for name, book in books.items():
                if event.ord_type == 'U':
                    own = book.best_price(event.side)
                    distributions[name+'_U_published_minus_own_ticks'][str((event.price_tick-own)/TICK) if own is not None else 'no_own_quote'] += 1
                else:
                    distributions[name+'_M_published_price_tick'][str(int(event.price_tick))] += 1
        for book in books.values():
            book.begin_event(event)
            if event.etype == 'order':
                book.apply_order(event.order_id, event.side, event.price_tick, event.qty, event.ord_type)
            elif event.etype == 'trade':
                book.apply_trade(event.bid_id, event.ask_id, event.qty)
            else:
                book.apply_cancel(event.order_id, event.qty)
            book.finish_event()
        if position in probes:
            active_probe = probes[position]
        if active_probe is not None and position > active_probe['high']:
            active_probe = None
        if position not in requests and active_probe is None:
            continue
        for name, book in books.items():
            actual = book.checkpoint()
            if active_probe is not None:
                for index in active_probe['targets'].get(signature(actual),[]):
                    snap_ns = positions[index]['snapshot_ns']
                    hold_end = int(event_times[position+1]) if position+1<len(event_times) else END
                    closest = int(np.clip(snap_ns,int(event_times[position]),max(int(event_times[position]),hold_end-1)))
                    delta = (snap_ns-closest)/1e6
                    old = found[name].get(index)
                    if old is None or abs(delta)<abs(old['nearest_hold_lag_ms']):
                        found[name][index] = dict(nearest_hold_lag_ms=delta,seq=int(event.seq),position=position)
            for method, index, is_quiet in requests.get(position,[]):
                wanted, alignment = expected[index], positions[index]
                equal = actual == wanted
                for subset in (('all', 'quiet') if is_quiet else ('all',)):
                    prefix = name+'_'+subset+'_'+method
                    counts[prefix+'_compared'] += 1
                    counts[prefix+'_equal'] += equal
                    counts[prefix+'_bid_equal'] += actual[0] == wanted[0]
                    counts[prefix+'_ask_equal'] += actual[1] == wanted[1]
                if method=='offset' and ((alignment['snapshot_ns']-OPEN)//3_000_000_000)%2:
                    for subset in (('all','quiet') if is_quiet else ('all',)):
                        prefix = name+'_'+subset+'_heldout_offset'
                        counts[prefix+'_compared'] += 1
                        counts[prefix+'_equal'] += equal
                if method != 'volume' or not is_quiet:
                    continue
                if name == 'AC' and DETAIL:
                    alignments.append(dict(code=code, snapshot_index=index, seq=int(event.seq), **alignment, equal=equal))
                if equal:
                    continue
                for side, a, e in zip(('B','S'), actual, wanted):
                    diffs = level_differences(a, e, side)
                    if diffs:
                        first_differences['|'.join(map(str,(name, side, diffs[0]['first_rank'], diffs[0]['kind'])))] += 1
                    for diff in diffs:
                        token = '|'.join(map(str, (name, side, diff['kind'], np.sign(diff['delta_qty']), diff['distance_ticks'])))
                        distributions['level_differences'][token] += 1
                        distributions[name+'_delta_qty'][str(diff['delta_qty'])] += 1
                        if DETAIL:
                            differences.append(dict(code=code, snapshot_index=index, variant=name, seq=int(event.seq), **diff))
                        for oid in sorted(book.level_orders[(side, diff['price_tick'])]):
                            state = book.orders[oid]
                            if not state.resting or state.remaining <= 0 or state.price_i != diff['price_tick']:
                                continue
                            meta = plan.orders[oid]
                            entry_ns = pd.Timestamp(meta.data_time).value
                            session = 'auction' if entry_ns < OPEN else 'continuous'
                            traded_now, nonzero = book.executed[oid] > 0, number(meta.price,10000) != 0
                            lifetime_end = last_change.get(oid, END) if trade_total[oid]+cancelled_total[oid] >= int(meta.qty) else END
                            age = max(0., (event_times[position]-entry_ns)/1e6)
                            lifetime = max(0., (lifetime_end-entry_ns)/1e6)
                            key = '|'.join(map(str,(name,diff['kind'],meta.ord_type,session,int(traded_now),int(trade_total[oid]>0),int(nonzero))))
                            attribution[key] += 1
                            bins = (0,100,500,1000,5000,10000,30000,60000,300000,900000)
                            distributions[name+'_order_age_bin_ms'][str(bins[min(np.searchsorted(bins,age,side='right'),len(bins)-1)])] += 1
                            distributions[name+'_order_lifetime_bin_ms'][str(bins[min(np.searchsorted(bins,lifetime,side='right'),len(bins)-1)])] += 1
                            if DETAIL:
                                orders.append(dict(code=code, snapshot_index=index, variant=name, side=side,
                                    price_tick=diff['price_tick'], kind=diff['kind'], order_id=oid,
                                    ord_type=meta.ord_type, entry_session=session, traded_at_snapshot=traded_now,
                                    traded_by_cutoff=trade_total[oid]>0, published_price_nonzero=nonzero,
                                    published_price_tick=number(meta.price,10000), replay_price_tick=state.price_i,
                                    remaining=state.remaining, age_ms=age, lifetime_ms=lifetime,
                                    right_censored=lifetime_end==END, delta_qty=diff['delta_qty']))
    if len(events):
        counts['event_time_regressions'] = int(np.count_nonzero(np.diff(pd.to_datetime(events.ts).to_numpy(dtype='datetime64[ns]').astype(np.int64)) < 0))
    if probe_intervals:
        eligible = sum(a['snapshot_ns'] in quiet and a['volume_position']>=0 for a in positions)
        for name in books:
            counts[name+'_quiet_feasible_compared'] = eligible
            counts[name+'_quiet_feasible_equal'] = len(found[name])
            distributions[name+'_feasible_nearest_hold_lag_ms'].update(str(r['nearest_hold_lag_ms']) for r in found[name].values())
    feasible_exceptions = [dict(variant=name,snapshot_index=i,**alignment)
        for name in books for i,alignment in enumerate(positions)
        if probe_intervals and alignment['snapshot_ns'] in quiet and alignment['volume_position']>=0 and i not in found[name]]
    unpublished = []
    if DETAIL and probe_intervals:
        for name,book in books.items():
            for oid,state in book.orders.items():
                if state.resting or state.remaining<=0:
                    continue
                meta = plan.orders[oid]
                classification = plan.classifications.get(oid)
                unpublished.append(dict(variant=name,order_id=oid,ord_type=state.ord_type,side=state.side,
                    published_price_tick=number(meta.price,10000),remaining=state.remaining,
                    initial_qty=int(meta.qty),initial_fill=int(meta.initial_quantity),
                    initial_end_seq=int(meta.initial_end_seq),
                    terminal_incomplete=bool(classification.terminal_incomplete) if classification is not None else None))
    validation = {name:book.finalize(end=pd.Timestamp(END)) for name,book in books.items()} if validate else {}
    for result in validation.values():
        result.pop('market_best_seconds', None)
    return dict(code=code, board=code[:3], source_events=len(events), counts=dict(counts),
        validation=validation,
        distributions={k:dict(v) for k,v in distributions.items()}, attribution=dict(attribution),
        first_differences=dict(first_differences), unknown_trade_references=plan.diagnostics.get('unknown_trade_references',0),
        feasible_exceptions=feasible_exceptions,
        offset_fit=offset_fit,
        unpublished_orders=unpublished,
        detail=dict(differences=differences, orders=orders, alignments=alignments))


def worker(code):
    begin, cpu = time.perf_counter(), time.process_time()
    source = [TABLES[t].iloc[INDICES[t].get(code, [])] for t in ('order','trade','cancel')]
    result = audit_stock(source, SNAPSHOTS.get(code, pd.DataFrame()), code)
    return dict(result, wall_seconds=time.perf_counter()-begin, cpu_seconds=time.process_time()-cpu)


def select_sample(codes):
    sample = []
    for chinext in (False, True):
        group = sorted((c for c in codes if c.startswith(('300','301')) == chinext),
            key=lambda c:(sum(len(INDICES[t].get(c,[])) for t in TABLES),c))
        middle = len(group)//2-2
        sample.extend(group[:5]+group[middle:middle+5]+group[-5:])
    return sample


def execute(codes, workers, directory=None):
    started = time.perf_counter()
    outputs = {}
    if directory is not None:
        for kind in ('differences','orders','alignments'):
            outputs[kind] = gzip.open(directory/(kind+'.jsonl.gz'), 'wt', encoding='utf-8', compresslevel=3)
    records = []
    try:
        with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('fork')) as pool:
            futures = {pool.submit(worker, code):code for code in codes}
            for future in as_completed(futures):
                record = future.result()
                for kind, rows in record.pop('detail').items():
                    if kind in outputs:
                        for row in rows:
                            outputs[kind].write(json.dumps(row, separators=(',',':'))+'\n')
                records.append(record)
                if len(records)%200 == 0:
                    print(json.dumps(dict(completed=len(records), stocks=len(codes), seconds=time.perf_counter()-started)), flush=True)
    finally:
        for stream in outputs.values():
            stream.close()
    records.sort(key=lambda r:r['code'])
    seconds = time.perf_counter()-started
    cpu = sum(r['cpu_seconds'] for r in records)
    science = [{k:v for k,v in r.items() if k not in ('wall_seconds','cpu_seconds')} for r in records]
    identity = hashlib.sha256(json.dumps(science, sort_keys=True).encode()).hexdigest()
    return records, dict(workers=workers,stocks=len(codes),wall_seconds=seconds,cpu_seconds=cpu,
        average_worker_cores=cpu/seconds, stocks_per_second=len(codes)/seconds,
        events_per_second=sum(r['source_events'] for r in records)/seconds, scientific_sha256=identity)


def summarize(records):
    output = {}
    for board in sorted({r['board'] for r in records}):
        subset = [r for r in records if r['board']==board]
        totals, distributions, attribution, first = Counter(), defaultdict(Counter), Counter(), Counter()
        for record in subset:
            totals.update(record['counts'])
            attribution.update(record['attribution'])
            first.update(record['first_differences'])
            for key, value in record['distributions'].items():
                distributions[key].update(value)
        output[board] = dict(stocks=len(subset),counts=dict(totals),
            distributions={k:dict(v) for k,v in distributions.items()},
            attribution=dict(attribution),first_differences=dict(first))
    return output


def reproduction_matches(records, previous):
    reference = {r['code']:r['snapshots'] for r in previous['records']}
    for row in records:
        if row['board'] not in ('000','001'):
            continue
        counts, old = row['counts'], reference[row['code']]
        total = counts.get('quiet_snapshots',0)
        if total != old.get('quiet_snapshots',0) or counts.get('AC_quiet_timestamp_equal',0) != total:
            return False
        for variant in ('original','AC'):
            if counts.get(variant+'_quiet_timestamp_equal',0) != old.get(variant+'_all_levels_equal',0):
                return False
    return True


def main():
    global SNAPSHOTS, DETAIL, PROBE_INTERVALS, OFFSET_FIT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('pilot','full','interval','offset'), required=True)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--snapshots', type=Path, required=True)
    parser.add_argument('--validation', type=Path, required=True)
    parser.add_argument('--pilot', type=Path)
    parser.add_argument('--probe-reference', type=Path)
    parser.add_argument('--select-code', action='append')
    args = parser.parse_args()
    if os.name!='posix' or os.environ.get('USER')!='wenjie':
        parser.error('只允许 wenjie 诊断')
    args.directory.mkdir(parents=True, exist_ok=True)
    previous = json.loads(gzip.decompress(args.validation.read_bytes()))
    receipt = json.loads(args.snapshots.with_name('snapshot-receipt.json').read_text())
    if sha(args.snapshots)!=receipt['sha256'] or previous['sources']!=receipt['sources']:
        raise ValueError('快照或三表来源身份不符')
    started = time.perf_counter()
    import pyarrow as pa
    pa.set_cpu_count(1)
    for table in ('order','trade','cancel'):
        manifest = OLD/'szse-input'/f'{table}-complete.json'
        if sha(manifest)!=previous['sources'][table]['sha256']:
            raise ValueError('既有三表缓存身份不符')
        TABLES[table] = load_raw(manifest.parent,table)
        INDICES[table] = TABLES[table].groupby('code',sort=False).indices
    frame = pd.read_parquet(args.snapshots)
    SNAPSHOTS = {str(c):g.reset_index(drop=True) for c,g in frame.groupby('code',sort=False)}
    del frame
    read_seconds = time.perf_counter()-started
    codes = sorted(r['code'] for r in previous['records'])
    sample = select_sample(codes)
    DETAIL = args.mode=='full' or args.mode=='interval' and bool(args.select_code)
    PROBE_INTERVALS = args.mode=='interval'
    OFFSET_FIT = args.mode=='offset'
    if PROBE_INTERVALS:
        if args.probe_reference is None:
            parser.error('区间检验需要本次全量股票日结果')
        reference_records = json.loads(gzip.decompress(args.probe_reference.read_bytes()))
        codes = [r['code'] for r in reference_records if any(
            r['counts'].get(v+'_quiet_volume_equal',0) != r['counts'].get(v+'_quiet_volume_compared',0)
            for v in ('original','AC'))]
        if args.select_code:
            if not set(args.select_code).issubset(r['code'] for r in reference_records):
                parser.error('个例必须来自本次已核验股票')
            codes = sorted(set(args.select_code))
    calibration = []
    if args.mode=='full':
        if args.pilot is None:
            parser.error('全量需要 30 股计时结果')
        pilot = json.load(args.pilot.open())
        if pilot['snapshot_sha256']!=receipt['sha256'] or pilot['sources']!=previous['sources'] or pilot['gate']!='passed':
            raise ValueError('30 股计时身份或门槛不符')
    reference = None
    for workers in ((4,8,16) if args.mode=='pilot' else (16,)):
        if args.mode=='full':
            primary = [c for c in codes if c.startswith(('000','001'))]
            first, first_performance = execute(primary, workers, directory=args.directory)
            primary_summary = summarize(first)
            write(args.directory/'mainboard-reproduction.json',dict(summary=primary_summary,performance=first_performance))
            if not reproduction_matches(first,previous):
                raise ValueError('000/001 未复现静默 100%，先查快照及比较代码差异')
            remaining = [c for c in codes if c not in set(primary)]
            rest_directory = args.directory/'remaining'
            rest_directory.mkdir(exist_ok=True)
            rest, rest_performance = execute(remaining,workers,directory=rest_directory)
            records = sorted(first+rest,key=lambda r:r['code'])
            seconds = first_performance['wall_seconds']+rest_performance['wall_seconds']
            cpu = first_performance['cpu_seconds']+rest_performance['cpu_seconds']
            science = [{k:v for k,v in r.items() if k not in ('wall_seconds','cpu_seconds')} for r in records]
            performance = dict(workers=workers,stocks=len(codes),wall_seconds=seconds,cpu_seconds=cpu,
                average_worker_cores=cpu/seconds,stocks_per_second=len(codes)/seconds,
                events_per_second=sum(r['source_events'] for r in records)/seconds,
                scientific_sha256=hashlib.sha256(json.dumps(science,sort_keys=True).encode()).hexdigest(),
                mainboard=first_performance,remaining=rest_performance)
        elif PROBE_INTERVALS:
            records, performance = execute(codes,workers,directory=args.directory if DETAIL else None)
        elif OFFSET_FIT:
            records, performance = execute(codes,workers)
        else:
            records, performance = execute(sample,workers)
        if reference is not None and reference!=performance['scientific_sha256']:
            raise ValueError('并发改变诊断结果')
        reference = performance['scientific_sha256']
        calibration.append(performance)
        print(json.dumps(performance), flush=True)
    summary = summarize(records)
    gate = reproduction_matches(records,previous)
    revision = subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    result = dict(schema='szse-chinext-snapshot-diagnosis-v1', date=DAY, mode=args.mode,
        code_revision=revision, sources=previous['sources'], snapshot_sha256=receipt['sha256'],
        gate='passed' if gate else 'mainboard_reproduction_failed', read_seconds=read_seconds,
        calibration=calibration, activity_sample=sample, stocks=len(records), summary=summary,
        event_weighted_full_cpu_seconds=performance['cpu_seconds']*sum(len(f) for f in TABLES.values())/max(1,sum(r['source_events'] for r in records)),
        wall_seconds=time.perf_counter()-started)
    write(args.directory/'summary.json',result)
    with gzip.open(args.directory/'stock-records.json.gz','wt',encoding='utf-8') as out:
        json.dump(records,out)
    if not gate:
        raise ValueError('000/001 未复现静默 100%，先查快照及比较代码差异')


if __name__=='__main__':
    main()
