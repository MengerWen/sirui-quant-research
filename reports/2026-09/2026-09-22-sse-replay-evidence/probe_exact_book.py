"""公司库存逐笔与原始快照的事件切点、全簿总量和队列核验；仅输出聚合证据。"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import time

import pandas as pd

ROOT = Path('/home/wenjie/src/sirui-quant-research')
sys.path.insert(0, str(ROOT / 'lv2_snapshot_workspace/src'))
from snapshot.query_plan import QueryPlan
from snapshot.io import iter_table_by_code
from snapshot.events import build_event_stream
from snapshot.orderbook import OrderBook


def text_value(value):
    return value.decode('ascii') if isinstance(value, bytes) else str(value)


def sql_frame(query, columns):
    result = subprocess.run(['mysql', '--login-path=l2', '-N', '--batch', '--raw'],
                            input=query, text=True, capture_output=True, check=True, timeout=60)
    return pd.read_csv(io.StringIO(result.stdout), sep='\t', header=None, names=columns,
                       dtype=str, na_values=['NULL'])


def snapshots_for(day, code):
    columns = ['mdtime', 'numtrades', 'totalvolumetrade', 'totalvaluetrade',
               'totalbuyqty', 'totalsellqty', 'buypricequeue', 'buyorderqtyqueue',
               'sellpricequeue', 'sellorderqtyqueue']
    suffix = 'SZ' if code[0] in '03' else 'SH'
    query = (f"SELECT {','.join(columns)} FROM l2.official_snapshot_history_raw "
             f"WHERE trade_date='{day}' AND nescsecurityid='{code}.{suffix}' "
             "AND mdtime>=93000000 AND mdtime<93500000 ORDER BY mdtime;")
    result = []
    for row in sql_frame(query, columns).itertuples(index=False):
        stamp = f'{int(row.mdtime):09d}'
        ns = pd.Timestamp(day+' '+stamp[:2]+':'+stamp[2:4]+':'+stamp[4:6]+'.'+stamp[6:]).value
        levels = []
        for name in columns[6:]:
            values = [int(x) for x in str(getattr(row, name)).split('|')]
            levels.append(tuple((values+[0]*10)[:10]))
        result.append(dict(ns=ns, trades=int(row.numtrades), volume=int(row.totalvolumetrade),
                           amount=int(row.totalvaluetrade), buy=int(row.totalbuyqty),
                           sell=int(row.totalsellqty), levels=tuple(levels)))
    return result


def level_signature(book):
    parts = []
    for side in ('B', 'S'):
        prices, quantities = book.depth(side, 10)
        parts.extend((tuple((prices+[0]*10)[:10]), tuple((quantities+[0]*10)[:10])))
    return tuple(parts)


def order_hash(oid, state):
    if state is None or not state.resting or not state.remaining:
        return 0
    payload = f'{oid}|{state.side}|{state.price_i}|{state.remaining}'.encode('ascii')
    return int.from_bytes(hashlib.blake2b(payload, digest_size=16).digest(), 'big')


def level_hash(side, price, quantity):
    if not quantity:
        return 0
    return int.from_bytes(hashlib.blake2b(f'{side}|{price}|{quantity}'.encode('ascii'), digest_size=16).digest(), 'big')


def inspect_stock(day, code, tables):
    events = build_event_stream(tables['order'], tables['trade'], tables['cancel'])
    sides = {(int(r.channel_no), int(r.seq)):text_value(r.side)
             for r in tables['trade'].itertuples(index=False)}
    events['ns'] = pd.to_datetime(events.ts).astype('datetime64[ns]').astype('int64')
    rows = events.to_dict('records')
    snaps = snapshots_for(day, code)
    targets = {s['trades'] for s in snaps}
    book = OrderBook(strict=True)
    checks = Counter()
    queues = defaultdict(deque)
    totals = {'B':0, 'S':0}
    count = volume = amount = digest = depth_digest = 0
    cuts = defaultdict(list)
    first_ns = pd.Timestamp(day+' 09:30:00').value
    end_ns = pd.Timestamp(day+' 09:35:00').value
    snapshot_times = [s['ns'] for s in snaps]
    state_at_time = {}
    cursor = 0
    current_signature = level_signature(book)
    native_counts = Counter()
    for pos, row in enumerate(rows):
        ns = int(row['ns'])
        while cursor < len(snaps) and snapshot_times[cursor] < ns:
            state_at_time[cursor] = (count, volume, amount, totals['B'], totals['S'], current_signature)
            cursor += 1
        if pos and ns < int(rows[pos-1]['ns']):
            checks['timestamp_regressions'] += 1
        kind = row['evtype']
        qty = int(row['qty'])
        oid = int(row['order_id'])
        active_side = sides.get((int(row['channel_no']),int(row['seq'])), 'N')
        active_id = (int(row['bid_id']) if active_side=='B' else int(row['ask_id'])) if active_side in ('B','S') else None
        if kind == 'order':
            if oid in book.orders:
                raise AssertionError('duplicate order id within stock-day')
            side = str(row['side'])
            price = int(row['price_i'])
            if str(row['ord_type'])=='U':
                price = book.best_price(side) or 0
            levels = book.bid_book if side=='B' else book.ask_book
            old_quantity = levels.get(price, 0)
            book.apply_order(oid, side, int(row['price_i']), qty, str(row['ord_type']))
            state = book.orders[oid]
            digest ^= order_hash(oid, state)
            if state.resting:
                depth_digest ^= level_hash(state.side,state.price_i,old_quantity)
                depth_digest ^= level_hash(state.side,state.price_i,levels.get(state.price_i,0))
                totals[state.side] += qty
                queues[(state.side,state.price_i)].append(oid)
            native_counts[str(row['ord_type'])] += 1
        else:
            refs = [('B',int(row['bid_id'])),('S',int(row['ask_id']))] if kind=='trade' else [('',oid)]
            for leg, ref in refs:
                state = book.orders.get(ref)
                if state is None:
                    if kind=='trade' and ref==active_id:
                        checks['identified_unrested_active_legs'] += 1
                        continue
                    checks['unexplained_missing_refs'] += 1
                    continue
                if kind=='trade' and leg != state.side:
                    raise AssertionError('trade side mismatch')
                if qty > state.remaining:
                    raise AssertionError('over-reduction')
                if kind=='trade' and ns>=first_ns and active_side in ('B','S') and ref!=active_id:
                    checks['passive_trade_legs_checked'] += 1
                    checks['passive_price_mismatch'] += int(state.price_i != int(row['price_i']))
                    checks['passive_best_price_mismatch'] += int(book.best_price(state.side) != int(row['price_i']))
                    queue = queues[(state.side,state.price_i)]
                    while queue and not book.orders[queue[0]].remaining:
                        queue.popleft()
                    checks['passive_fifo_mismatch'] += int(not queue or queue[0] != ref)
                digest ^= order_hash(ref, state)
                if state.resting:
                    levels = book.bid_book if state.side=='B' else book.ask_book
                    depth_digest ^= level_hash(state.side,state.price_i,levels.get(state.price_i,0))
                    totals[state.side] -= qty
                book._reduce_order(ref, qty, reason=kind)
                if state.resting:
                    depth_digest ^= level_hash(state.side,state.price_i,levels.get(state.price_i,0))
                digest ^= order_hash(ref, state)
            if kind=='trade':
                count += 1
                volume += qty
                amount += qty*int(row['price_i'])
        current_signature = level_signature(book)
        if count in targets:
            next_ns = int(rows[pos+1]['ns']) if pos+1<len(rows) else end_ns
            cuts[count].append(dict(ns=ns,next_ns=next_ns,volume=volume,amount=amount,
                                    buy=totals['B'],sell=totals['S'],levels=current_signature,
                                    digest=digest,depth_digest=depth_digest))
    while cursor < len(snaps):
        state_at_time[cursor] = (count,volume,amount,totals['B'],totals['S'],current_signature)
        cursor += 1
    result = Counter(snapshots=len(snaps))
    offsets = []
    lower_bounds = []
    upper_bounds = []
    multiplicities = []
    book_multiplicities = []
    for index,snapshot in enumerate(snaps):
        exact_time = state_at_time[index]
        result['label_time_top10_exact'] += exact_time[5]==snapshot['levels']
        result['label_time_trade_count_exact'] += exact_time[0]==snapshot['trades']
        result['label_time_full_fingerprint_exact'] += exact_time==(snapshot['trades'],snapshot['volume'],snapshot['amount'],snapshot['buy'],snapshot['sell'],snapshot['levels'])
        near = [c for c in cuts[snapshot['trades']] if abs(c['ns']-snapshot['ns'])<=3_000_000_000]
        trade = [c for c in near if (c['volume'],c['amount'])==(snapshot['volume'],snapshot['amount'])]
        ten = [c for c in trade if c['levels']==snapshot['levels']]
        full = [c for c in ten if (c['buy'],c['sell'])==(snapshot['buy'],snapshot['sell'])]
        result['trade_count_volume_amount_match'] += bool(trade)
        result['with_top10_match'] += bool(ten)
        result['with_full_depth_totals_match'] += bool(full)
        multiplicities.append(len(full))
        book_multiplicities.append(len({c['digest'] for c in full}))
        result['unique_matching_event_cut'] += len(full)==1
        result['unique_matching_order_state'] += len({c['digest'] for c in full})==1
        result['unique_matching_full_depth_state'] += len({c['depth_digest'] for c in full})==1
        if full:
            closest = min(full,key=lambda c:abs(c['ns']-snapshot['ns']))
            offsets.append((closest['ns']-snapshot['ns'])/1e6)
            lower_bounds.append(min(c['ns']-snapshot['ns'] for c in full)/1e6)
            upper_bounds.append(max(c['next_ns']-snapshot['ns'] for c in full)/1e6)
    result['matching_event_cuts_max'] = max(multiplicities,default=0)
    result['matching_order_states_max'] = max(book_multiplicities,default=0)
    if offsets:
        series = pd.Series(offsets)
        result['nearest_cut_offset_ms_min'] = float(series.min())
        result['nearest_cut_offset_ms_median'] = float(series.median())
        result['nearest_cut_offset_ms_max'] = float(series.max())
        result['constant_offset_interval_lower_ms'] = max(lower_bounds)
        result['constant_offset_interval_upper_exclusive_ms'] = min(upper_bounds)
        result['constant_offset_feasible'] = max(lower_bounds)<min(upper_bounds)
    checks['full_depth_total_accounting_fail'] = int(tuple(totals[s] for s in ('B','S')) != book.totals())
    final_depth_digest = 0
    for side,levels in (('B',book.bid_book),('S',book.ask_book)):
        for price,quantity in levels.items():
            final_depth_digest ^= level_hash(side,price,quantity)
    checks['incremental_depth_hash_fail'] = int(final_depth_digest != depth_digest)
    checks['duplicate_channel_seq'] = int(events.duplicated(['channel_no','seq']).sum())
    return dict(day=day,code=code,event_rows=len(events),channels=int(events.channel_no.nunique()),
                native_order_types=dict(native_counts),checks=dict(checks),snapshots=dict(result))


def main():
    started=time.perf_counter()
    for day,codes in [('2024-01-02',('600000','688981')),
                      ('2024-07-05',('600000','688981')),
                      ('2024-07-08',('600000','688981')),
                      ('2026-06-30',('000001','600000','688981'))]:
        stocks={code:{} for code in codes}
        plan=QueryPlan.create(day,codes,data_time_upper_bound=day+' 09:35:00')
        for spec in plan.specs():
            for code,frame in iter_table_by_code(spec):
                stocks[code][spec.table]=frame
        for code,tables in stocks.items():
            print(json.dumps(inspect_stock(day,code,tables),ensure_ascii=False),flush=True)
    print(json.dumps(dict(elapsed_seconds=time.perf_counter()-started,raw_rows_written=0,
                          source='company_stored_l2_only')),flush=True)


if __name__=='__main__':
    main()
