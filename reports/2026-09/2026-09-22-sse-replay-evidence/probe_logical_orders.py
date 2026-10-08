"""用公司库内数据检验逻辑订单构造；仅输出聚合诊断，不改生产模块。"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from collections import Counter, defaultdict
from bisect import bisect_left

import numpy as np
import pandas as pd

ROOT = Path('/home/wenjie/src/sirui-quant-research')
sys.path.insert(0, str(ROOT / 'lv2_snapshot_workspace/src'))
sys.path.insert(0, str(ROOT / '因子/algobench/src'))
from snapshot.query_plan import QueryPlan
from snapshot.io import iter_table_by_code
from snapshot.events import build_event_stream
from snapshot.orderbook import OrderBook


def sql_frame(query, columns):
    result = subprocess.run(['mysql', '--login-path=l2', '--batch', '--raw', '--skip-column-names'],
                            input=query, text=True, capture_output=True, check=True, timeout=60)
    return pd.read_csv(io.StringIO(result.stdout), sep='\t', header=None, names=columns,
                       na_values=['NULL'], dtype=str) if result.stdout.strip() else pd.DataFrame(columns=columns)


def txt(v):
    return v.decode('ascii') if isinstance(v, bytes) else str(v)


def events_for(tables):
    frame = build_event_stream(tables['order'], tables['trade'], tables['cancel'])
    sides = {int(row.seq): txt(row.side) for row in tables['trade'].itertuples(index=False)}
    frame['aggressor'] = frame.seq.map(sides).fillna('N')
    frame['ts_ns'] = pd.to_datetime(frame.ts).astype('datetime64[ns]').astype('int64')
    return frame.to_dict('records')


def quote(book, side, n=2):
    prices, quantities = book.depth('S' if side == 'B' else 'B', n)
    return tuple((prices + [0]*n)[:n]), tuple((quantities + [0]*n)[:n])


def signature(book):
    values=[]
    for side in ('B','S'):
        p,q=book.depth(side,10)
        values += [(tuple((p+[0]*10)[:10])), (tuple((q+[0]*10)[:10]))]
    return tuple(values)


def replay(rows, market, snapshots=None):
    book=OrderBook(strict=True)
    ledgers={}
    counts=Counter()
    pending=None
    volume=0
    volume_targets=set() if snapshots is None else {s['volume'] for s in snapshots}
    cuts=defaultdict(list)
    checkpoints=[]
    checkpoint_times=[]
    missing_counterparty_orders=set()

    def create(oid, side, row, origin):
        prices,depth=quote(book,side)
        old=bisect_left(checkpoint_times,int(row['ts_ns'])-1_000_000_000)-1
        lag=(0,0) if old<0 else checkpoints[old][1 if side=='B' else 0]
        return dict(id=oid,side=side,origin=origin,first_seq=int(row['seq']),
                    first_ns=int(row['ts_ns']),pre_prices=prices,pre_depth=depth,
                    native_add_ns=None,native_add_qty=0,q_eff=None,price_eff=None,
                    active_qty=0,traded=0,cancelled=0,pre_add_active=0,pre_add_extreme=0,
                    active_prices=[],active_positions=[],closed_seq=None,
                    first_cancel_ns=None,last_active_ns=None,cancel_events=[],
                    channel=int(row.get('channel_no',1)),lag_price=lag[0],lag_depth=lag[1],
                    lag_ok=old>=0,order_type=str(row.get('ord_type','')))

    def close(seq):
        nonlocal pending
        if pending is not None:
            ledger=ledgers[pending]
            ledger['closed_seq']=seq
            if ledger['q_eff'] is None:
                ledger['q_eff']=ledger['pre_add_active']+ledger['cancelled']
                ledger['price_eff']=ledger['pre_add_extreme']
            pending=None

    for pos,row in enumerate(rows):
        kind=row['evtype']; oid=int(row['order_id']); qty=int(row['qty'])
        side=row['aggressor']; active=(int(row['bid_id']) if side=='B' else int(row['ask_id'])) if kind=='trade' and side in ('B','S') else None
        if pending is not None and not ((kind=='trade' and active==pending) or (kind in ('order','cancel') and oid==pending)):
            close(int(row['seq']))
        if kind=='order':
            if oid in book.orders:
                raise ValueError('duplicate native order')
            side=str(row['side'])
            ledger=ledgers.get(oid)
            if ledger is None:
                ledger=create(oid,side,row,'native_add')
                ledgers[oid]=ledger
            else:
                counts['active_then_residual_orders']+=1
                if market=='SZSE':
                    raise ValueError('SZSE trade before native order')
            ledger['native_add_ns']=int(row['ts_ns'])
            ledger['native_add_qty']=qty
            ledger['q_eff']=qty+(ledger['pre_add_active'] if market=='SSE' else 0)
            ledger['price_eff']=int(row['price_i'])
            book.apply_order(oid,side,int(row['price_i']),qty,str(row['ord_type']))
            if pending==oid:
                close(int(row['seq']))
        elif kind=='trade':
            pair=(int(row['bid_id']),int(row['ask_id']))
            if any(ref not in book.orders for ref in pair):
                missing_counterparty_orders.update(ref for ref in pair if ref in book.orders)
            if active is not None and active not in ledgers:
                ledgers[active]=create(active,side,row,'active_execution')
                pending=active
                counts['execution_born_orders']+=1
            for leg,ref in (('B',int(row['bid_id'])),('S',int(row['ask_id']))):
                state=book.orders.get(ref)
                ledger=ledgers.get(ref)
                if state is None:
                    if ref==active and ledger is not None:
                        counts['legal_unrested_active_trade_legs']+=1
                    else:
                        counts['unexplained_missing_trade_legs']+=1
                else:
                    if state.side!=leg:
                        raise ValueError('trade side mismatch')
                    if qty>state.remaining:
                        counts['over_reduction']+=1
                        raise ValueError('trade exceeds native remaining')
                    book._reduce_order(ref,qty,reason='trade')
                if ledger is not None:
                    ledger['traded']+=qty
                    if ref==active:
                        ledger['active_qty']+=qty
                        ledger['active_prices'].append((int(row['price_i']),qty))
                        ledger['active_positions'].append(pos)
                        ledger['last_active_ns']=int(row['ts_ns'])
                        if ledger['native_add_ns'] is None:
                            ledger['pre_add_active']+=qty
                            old=ledger['pre_add_extreme']; price=int(row['price_i'])
                            ledger['pre_add_extreme']=price if old==0 else (max(old,price) if leg=='B' else min(old,price))
            volume+=qty
        elif kind=='cancel':
            ledger=ledgers.get(oid)
            if oid not in book.orders:
                counts['unexplained_missing_cancel']+=1
            else:
                book.apply_cancel(oid,qty)
            if ledger is not None:
                ledger['cancelled']+=qty
                ledger['cancel_events'].append((int(row['ts_ns']),qty))
                if ledger['first_cancel_ns'] is None:
                    ledger['first_cancel_ns']=int(row['ts_ns'])
            if pending==oid:
                close(int(row['seq']))
        if volume in volume_targets:
            cuts[volume].append((int(row['ts_ns']),signature(book)))
        checkpoint_times.append(int(row['ts_ns']))
        values=[]
        for s,levels in (('B',book.bid_book),('S',book.ask_book)):
            p=book.best_price(s)
            values.append((p or 0,levels.get(p,0)))
        checkpoints.append(tuple(values))

    for oid,l in ledgers.items():
        state=book.orders.get(oid)
        remaining=state.remaining if state else 0
        if l['q_eff'] is not None:
            counts['logical_quantity_checked']+=1
            if l['q_eff']!=l['traded']+l['cancelled']+remaining:
                counts['logical_quantity_fail']+=1
        else:
            counts['right_censored_orders']+=1
        if l['origin']=='active_execution' and l['native_add_ns'] is not None:
            counts['residual_qty_total']+=l['native_add_qty']
            counts['prior_active_qty_total']+=l['pre_add_active']
            if l['native_add_ns']==l['first_ns']:
                counts['active_residual_same_timestamp']+=1
        if l['active_positions'] and l['active_positions'][-1]-l['active_positions'][0]+1!=len(l['active_positions']):
            counts['noncontiguous_active_orders']+=1

    orders=defaultdict(lambda:defaultdict(int))
    for state in book.orders.values():
        if state.resting and state.remaining:
            orders[state.side][state.price_i]+=state.remaining
    counts['final_depth_conservation_fail']=int(dict(orders['B'])!=book.bid_book or dict(orders['S'])!=book.ask_book)
    counts['native_orders_with_unrested_counterparty']=len(missing_counterparty_orders)
    counts['cancelled_native_orders_with_unrested_counterparty']=sum(bool(ledgers[i]['cancel_events']) for i in missing_counterparty_orders)
    snap_result=Counter()
    time_diffs=[]
    for s in snapshots or []:
        snap_result['snapshots']+=1
        candidates=cuts[s['volume']]
        matches=[t for t,sg in candidates if sg==s['signature'] and abs(t-s['ns'])<=3_000_000_000]
        prior=[t for t in matches if t<=s['ns']]
        snap_result['equal_volume_ten_level_match_within_3s']+=bool(matches)
        snap_result['causal_ten_level_match_within_3s']+=bool(prior)
        if matches:
            time_diffs.append(min(matches,key=lambda t:abs(t-s['ns']))-s['ns'])
    if time_diffs:
        snap_result['nearest_matching_cut_abs_max_ms']=max(abs(t) for t in time_diffs)/1e6
    return ledgers,dict(counts),dict(snap_result)


def factor_core_probe(ledgers,day):
    from algobench.cancel_phase_factors import compute_cancel_phase_bank
    from algobench.cancel_phase_registry import cancel_phase_columns
    from algobench.depth_match_factors import aggregate_depth_match
    start=pd.Timestamp(day+' 09:30:00').value
    end=pd.Timestamp(day+' 09:35:00').value
    selected=[l for l in ledgers.values() if start<=l['first_ns']<end]
    selected.sort(key=lambda l:l['first_seq'])
    phase={}
    for side in ('B','S'):
        population=[l for l in selected if l['side']==side]
        lags=[];ids=[];counter=0
        for l in population:
            valid=[t-l['first_ns'] for t,q in l['cancel_events'] if start<=t<end and 1_000_000_000<=t-l['first_ns']<10_000_000_000]
            if valid:
                lags.extend(valid);ids.extend([counter]*len(valid));counter+=1
        values=compute_cancel_phase_bank(lag_ns=np.array(lags,dtype=np.int64),
                    order_index=np.array(ids,dtype=np.int64),all_order_count=len(population))
        phase[side]=dict(all_orders=len(population),qualifying_cancel_events=len(lags),
                         finite_columns=int(np.isfinite(values).sum()),columns=len(values),
                         values=dict(zip(cancel_phase_columns(),map(float,values))))
    records=[];ambiguous=0
    for l in selected:
        p1,p2=l['pre_prices'];d1,d2=l['pre_depth'];p=l['price_eff'] or 0
        sign=1 if l['side']=='B' else -1
        resolved=l['q_eff'] is not None
        q=l['q_eff'] if resolved else max(l['active_qty'],1)
        A=int(l['active_qty']>0 or (p>0 and p1>0 and sign*(p-p1)>=0))
        if l['order_type']=='U':A=0
        if l['order_type']=='M' and d1>0:A=1
        if not resolved:A=-1
        r2=int(sign*(p-p2)>=0) if p>0 and p2>0 and d2>0 else -1
        b1=int(A==1 and r2==0) if min(A,r2)>=0 else -1
        at_best=sum(qty for price,qty in l['active_prices'] if price==p1)
        E=int(d1>0 and l['active_qty']==d1 and at_best==d1) if resolved else -1
        cancelled_all=(l['q_eff'] is not None and l['cancelled']>0 and l['q_eff']==l['traded']+l['cancelled'])
        if E==0:excess=0
        elif E==1 and cancelled_all:
            excess=int(l['cancel_events'][-1][0]-l['last_active_ns']<=100_000_000)
        elif E==1 and l['last_active_ns']+100_000_000<end:excess=0
        else:excess=-1
        uncertain_price=l['origin']=='active_execution' and l['native_add_ns'] is None and r2==0
        ambiguous+=uncertain_price
        records.append(dict(channel_no=l['channel'],seq=l['first_seq'],submit_ns=l['first_ns'],
                            side=sign,Q=q,D1=d1,D2=d2,p1=p1,p2=p2,A=A,R2=r2,B1=b1,
                            E=E,excess_cancel=excess,active_qty=l['active_qty'],
                            lag_D1=l['lag_depth'],lag_p1=l['lag_price'],lag_observable=l['lag_ok'],
                            state_reason='observed_effective_order' if resolved else 'right_censored',
                            uncertain_price=uncertain_price))
    projection=pd.DataFrame(records)
    values,diag=aggregate_depth_match(projection)
    conservative=projection.copy()
    conservative.loc[conservative.uncertain_price,['R2','B1']]=-1
    _,sensitivity=aggregate_depth_match(conservative)
    return dict(contract='effective_order_v1_research',
                cancel_phase=phase,depth_match=dict(columns=len(values),
                finite_columns=int(sum(np.isfinite(v) for v in values.values())),
                logical_denominator=diag['N'],limit_reach_assumption_orders=ambiguous,
                unknown_scores_effective=sum(v for k,v in diag.items() if k.endswith('__unknown')),
                unknown_scores_without_limit_reach_assumption=sum(v for k,v in sensitivity.items() if k.endswith('__unknown')),
                values={k:float(v) for k,v in values.items()}))


def read_snapshots(day,code):
    columns=['mdtime','totalvolumetrade','buypricequeue','buyorderqtyqueue','sellpricequeue','sellorderqtyqueue']
    suffix='SZ' if code[0] in '03' else 'SH'
    q=(f"SELECT {','.join(columns)} FROM l2.official_snapshot_history_raw "
       f"WHERE trade_date='{day}' AND nescsecurityid='{code}.{suffix}' "
       "AND mdtime>=93000000 AND mdtime<93500000 ORDER BY mdtime;")
    frame=sql_frame(q,columns)
    result=[]
    for row in frame.itertuples(index=False):
        stamp=f'{int(row.mdtime):09d}'
        ns=pd.Timestamp(day+' '+stamp[:2]+':'+stamp[2:4]+':'+stamp[4:6]+'.'+stamp[6:]).value
        def parse(value):
            vals=[int(x) for x in str(value).split('|')]
            return tuple((vals+[0]*10)[:10])
        result.append(dict(ns=ns,volume=int(row.totalvolumetrade),signature=tuple(parse(getattr(row,n)) for n in columns[2:])))
    return result


def szse_mask_test(rows,gold):
    # 隐藏连续竞价限价主动单的原始A，只留下先成交、后残量的输入。
    selected={}
    for pos,row in enumerate(rows):
        if row['evtype']!='order' or row['ord_type']!='L':
            continue
        oid=int(row['order_id']); l=gold[oid]
        if not l['active_positions'] or l['active_positions'][0]!=pos+1:
            continue
        positions=l['active_positions']
        if positions[-1]-positions[0]+1!=len(positions) or positions[-1]+1>=len(rows):
            continue
        if pd.Timestamp(row['ts']).time()<pd.Timestamp('09:30').time():
            continue
        selected[oid]=(row,positions[-1],int(row['qty'])-l['active_qty'])
    insert=defaultdict(list)
    for oid,(row,last,remaining) in selected.items():
        if remaining>0:
            residual=dict(row,qty=remaining,ts=rows[last]['ts'],ts_ns=rows[last]['ts_ns'])
            insert[last].append(residual)
    masked=[]
    for pos,row in enumerate(rows):
        if not (row['evtype']=='order' and int(row['order_id']) in selected):
            masked.append(dict(row))
        masked.extend(insert[pos])
    for pos,row in enumerate(masked):
        row['seq']=pos+1
    reconstructed,checks,_=replay(masked,'SSE')
    result=Counter(orders=len(selected))
    lags=[]
    for oid,(row,last,remaining) in selected.items():
        actual=reconstructed[oid]; expected=gold[oid]
        result['q_exact']+=actual['q_eff']==int(row['qty'])
        result['opponent_top2_exact']+=(actual['pre_prices'],actual['pre_depth'])==(expected['pre_prices'],expected['pre_depth'])
        result['trade_cancel_remaining_accounting_exact']+=(actual['traded'],actual['cancelled'])==(expected['traded'],expected['cancelled'])
        result['effective_price_equals_original_limit']+=actual['price_eff']==int(row['price_i'])
        p2=expected['pre_prices'][1]
        if p2>0:
            sign=1 if expected['side']=='B' else -1
            original_reach=sign*(int(row['price_i'])-p2)>=0
            effective_reach=sign*(actual['price_eff']-p2)>=0
            result['second_level_reach_disagrees']+=original_reach!=effective_reach
            exact=int(row['qty'])==expected['pre_depth'][0]
            result['qty_equal_D1_cases']+=exact
            result['qty_equal_D1_and_reach_disagrees']+=exact and original_reach!=effective_reach
        lags.append((actual['first_ns']-expected['first_ns'])/1e6)
    result['timestamp_lag_max_ms']=max(lags,default=0)
    result['timestamp_exact']=sum(t==0 for t in lags)
    result['masked_quantity_fail']=checks.get('logical_quantity_fail',0)
    return dict(result)


def selfcheck():
    def row(kind,seq,oid=0,side='',qty=0,price=0,bid=0,ask=0,active='N'):
        return dict(evtype=kind,seq=seq,order_id=oid,side=side,qty=qty,price_i=price,
                    bid_id=bid,ask_id=ask,aggressor=active,ts_ns=seq,ord_type='L')
    rows=[row('order',1,10,'S',600,101),row('order',2,11,'S',500,102),
          row('trade',3,qty=600,price=101,bid=20,ask=10,active='B'),
          row('order',4,20,'B',400,101),row('cancel',5,20,qty=400)]
    ledgers,counts,_=replay(rows,'SSE')
    assert ledgers[20]['q_eff']==1000
    assert ledgers[20]['pre_depth']==(600,500)
    assert counts.get('logical_quantity_fail',0)==0
    assert counts['final_depth_conservation_fail']==0
    prefix,counts,_=replay(rows[:3],'SSE')
    assert prefix[20]['q_eff'] is None and counts['right_censored_orders']==1
    assert prefix[20]['pre_depth']==ledgers[20]['pre_depth']
    cutoff=4
    after_appending,_,_=replay([r for r in rows if r['ts_ns']<cutoff],'SSE')
    assert after_appending==prefix
    print(json.dumps({'selfcheck':'passed','cases':['active_then_residual','quantity_conservation','prestate_before_first_trade','right_censored_prefix','post_cutoff_append_invariance']}),flush=True)


def main():
    selfcheck()
    started=time.perf_counter()
    for day,codes in [('2024-01-02',('600000','688981')),
                      ('2024-07-05',('600000','688981')),
                      ('2024-07-08',('600000','688981')),
                      ('2026-06-30',('000001','600000','688981'))]:
        stocks={c:{} for c in codes}
        plan=QueryPlan.create(day,codes,data_time_upper_bound=day+' 09:35:00')
        for spec in plan.specs():
            for code,frame in iter_table_by_code(spec):
                stocks[code][spec.table]=frame
        for code,tables in stocks.items():
            if len(tables)!=3:
                print(json.dumps(dict(day=day,code=code,status='missing_table')),flush=True);continue
            rows=events_for(tables)
            snapshots=read_snapshots(day,code)
            market='SZSE' if code[0] in '03' else 'SSE'
            ledger,checks,snap_result=replay(rows,market,snapshots)
            evidence=[l for l in ledger.values() if l['first_ns']>=pd.Timestamp(day+' 09:30:00').value]
            active=[l for l in evidence if l['origin']=='active_execution']
            restored=[l for l in active if l['q_eff'] is not None]
            depth_eligible=[l for l in restored if l['pre_depth'][0]>0]
            effective_depth_matches=sum(l['q_eff']==l['pre_depth'][0] for l in depth_eligible)
            exact_sweep=sum(l['active_qty']==l['pre_depth'][0] and sum(q for p,q in l['active_prices'] if p==l['pre_prices'][0])==l['pre_depth'][0] for l in depth_eligible)
            cancellation=[l for l in evidence if l['first_cancel_ns'] is not None]
            shifted_cancel=[l for l in cancellation if l['native_add_ns'] is not None and l['first_ns']!=l['native_add_ns']]
            result=dict(day=day,code=code,raw_rows=len(rows),native_orders=len(tables['order']),
                        logical_orders=len(ledger),window_logical_orders=len(evidence),
                        window_execution_born=len(active),window_execution_born_resolved=len(restored),
                        window_effective_qty_equal_D1=effective_depth_matches,
                        window_initial_sweep_equal_D1=exact_sweep,
                        window_cancel_orders=len(cancellation),window_cancel_anchor_shifted=len(shifted_cancel),
                        checks=checks,snapshots=snap_result)
            if market=='SZSE':
                result['masked_szse_validation']=szse_mask_test(rows,ledger)
            result['shared_factor_cores']=factor_core_probe(ledger,day)
            print(json.dumps(result,ensure_ascii=False),flush=True)
    print(json.dumps({'elapsed_seconds':time.perf_counter()-started,'raw_rows_written':0,'source':'company_doris_only'}),flush=True)


if __name__=='__main__':
    main()
