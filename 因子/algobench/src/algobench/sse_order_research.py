"""Order-level research projections beside the strict native publication book."""
from __future__ import annotations
from dataclasses import asdict
import time
import numpy as np
import pandas as pd
from .paths import ensure_reuse_paths
from .sse_reconstruction import LogicalOrder
from .sse_original_order_rules import RuleContext, Observation, feasible_set
from .sse_truth_mask import szse_to_sse_publication

TYPES=('L','five_ioc','five_to_limit','opposite_best','own_best','all_ioc','fill_or_kill')
FEATURES=('log_qty_depth1','log_qty_depth2','log_qty_depth5','log_qty_depth10',
          'levels','log_price_tick','growth_board','seconds_0_30','seconds_30_60',
          'seconds_60_120','seconds_120_300','round_lot','log_previous_activity','previous_activity_missing')


def tick(value):
    if value is None or pd.isna(value) or float(value)<=0:return None
    scaled=float(value)*100
    if abs(scaled-round(scaled))>1e-5:raise ValueError('stock price is off A-share tick grid')
    return int(round(scaled))


def encode_types(types):
    return sum(1<<TYPES.index(t) for t in types)


def decode_types(mask):
    return tuple(t for i,t in enumerate(TYPES) if int(mask)&(1<<i))


def _quotes(book,side,n=10):
    prices,qty=book.depth(side,n)
    if any(p%100 for p in prices):raise ValueError('native stock prices off tick grid')
    return tuple(p//100 for p in prices),tuple(qty)


def _integer(value,default=-1):
    return default if value is None else int(value)


def project_stock_day(order,trade,cancel,*,market,date,code,metadata=None,checkpoint=None):
    """Mask SZSE without consulting truth labels when reconstructing attributes.

    The same projection uses native SSE publications directly. A strict replay
    failure is returned with its position; no missing resting order is invented.
    """
    ensure_reuse_paths()
    from snapshot.events import build_event_stream
    from snapshot.sse_orderbook import SSEOrderBook
    started=time.perf_counter()
    metadata=metadata or {}
    tables=[f.copy() for f in (order,trade,cancel)]
    for f in tables:
        if 'received_time' not in f:f['received_time']=f.data_time
        for name in ('code','side','ord_type'):
            if name in f:f[name]=f[name].map(lambda v:v.decode('ascii') if isinstance(v,bytes) else str(v))
    truth={}
    mask_stats={}
    if market=='XSHE':
        truth={int(r.order_id):dict(qty=int(r.qty),price=tick(r.price),kind=str(r.ord_type)[:1])
               for r in tables[0].itertuples(index=False)}
        try:
            *tables,mask_stats=szse_to_sse_publication(*tables)
        except Exception as error:
            return pd.DataFrame(),dict(market=market,date=date,code=code,status='mask_failure',
                                       error=f'{type(error).__name__}: {error}',seconds=time.perf_counter()-started)
        for f in tables:f['code']='6'+str(code)[1:]
    frame=build_event_stream(*tables).rename(columns={'evtype':'etype','price_i':'price_tick'})
    frame=frame.loc[frame.ts.lt(date+' 09:35:00')].copy()
    source=[c for c in frame if c!='received_ts']
    frame=frame.sort_values('received_ts',kind='stable').drop_duplicates(source).sort_values('seq',kind='stable').reset_index(drop=True)
    if frame.seq.duplicated().any() or (len(frame) and not frame.ts.is_monotonic_increasing):
        return pd.DataFrame(),dict(market=market,date=date,code=code,status='source_sequence_conflict',seconds=time.perf_counter()-started)
    book=SSEOrderBook()
    logical,arrival,after={}, {}, {}
    latest=None
    failure=None
    position=-1
    for position,row in enumerate(frame.itertuples(index=False)):
        birth=int(row.order_id) if row.etype=='order' else (
            int(row.bid_id if row.side=='B' else row.ask_id) if row.etype=='trade' and row.side in ('B','S') else None)
        is_birth=birth is not None and birth not in book.observed_orders
        if is_birth:
            pre_bid,pre_ask=_quotes(book,'B'),_quotes(book,'S')
            arrival[birth]=(pre_bid,pre_ask,latest)
        try:
            book.apply_source_event(row)
        except Exception as error:
            failure=dict(position=position,seq=int(row.seq),time=str(row.ts),kind=row.etype,
                         error=f'{type(error).__name__}: {error}')
            break
        if is_birth:
            observed=book.observed_orders[birth]
            logical[birth]=LogicalOrder(birth,observed.side,int(row.seq),pd.Timestamp(row.ts),position,
                                        (pre_bid[0][:2],pre_bid[1][:2]),(pre_ask[0][:2],pre_ask[1][:2]))
        if row.etype=='order':
            o=logical[int(row.order_id)]
            o.native_add_seq,o.native_add_ts=int(row.seq),pd.Timestamp(row.ts)
            o.native_add_qty,o.resting_price=int(row.qty),int(row.price_tick)
        elif row.etype=='trade':
            active=birth if birth is not None and book.pending_aggressor==birth else None
            for oid in (int(row.bid_id),int(row.ask_id)):
                target=logical[oid].initial_trades if oid==active else logical[oid].passive_trades
                target.append((int(row.seq),pd.Timestamp(row.ts),int(row.qty),int(row.price_tick)))
            latest=int(row.price_tick)//100
            if active is not None:
                next_price=book.best_price('S' if row.side=='B' else 'B')
                after[active]=None if next_price is None else int(next_price)//100
        elif row.etype=='cancel':
            logical[int(row.order_id)].cancels.append((int(row.seq),pd.Timestamp(row.ts),int(row.qty)))
        if checkpoint is not None:checkpoint(row,book)
    if failure is None:book.assert_conservation()
    board='star' if market=='XSHG' and code.startswith(('688','689')) else 'chinext' if market=='XSHE' and code.startswith('3') else 'main'
    previous_activity=metadata.get('previous_activity')
    rows,violations,rule_errors=[],[],[]
    for oid,o in logical.items():
        observed=book.observed_orders[oid]
        o.episode_closed_seq=observed.initial_episode_end_seq
        o.execution_exhausted_level=observed.last_execution_exhausted_level
        # An interrupted replay cannot close its currently active episode.
        complete=o.episode_closed_seq is not None or not o.initial_trades
        birth_time=o.submit_ts if o.submit_ts is not None else o.first_ts
        seconds=(birth_time-pd.Timestamp(date+' 09:30:00')).total_seconds()
        if not 0<=seconds<300:continue
        bid,ask,prior_trade=arrival[oid]
        own,opposite=(bid,ask) if o.side=='B' else (ask,bid)
        own_best=own[0][0] if own[0] else None
        opposite_best=opposite[0][0] if opposite[0] else None
        executed=sum(t[2] for t in o.initial_trades)
        prices=tuple(t[3]//100 for t in o.initial_trades)
        proof_qty=o.original_qty if complete else None
        proof_price=None if o.original_price is None else o.original_price//100
        context=RuleContext(date,market,board,True,opposite_best,own_best,prior_trade,
                            tick(metadata.get('prev_close')),tick(metadata.get('limit_down')),tick(metadata.get('limit_up')),
                            bool(metadata.get('is_st',False)) if metadata.get('is_st') is not None else False)
        observation=Observation(o.side,executed,prices,o.native_add_qty,
                                None if o.resting_price is None else o.resting_price//100,
                                o.execution_exhausted_level,complete,proof_price,o.original_type,proof_qty)
        try:
            feasible=feasible_set(observation,context,after.get(oid))
        except ValueError as error:
            rule_errors.append(dict(order_id=oid,error=str(error),context=asdict(context),observation=asdict(observation)))
            continue
        actual=truth.get(oid)
        violation=[]
        if actual:
            true_types={'L':{'L'},'U':{'own_best'},'M':set(TYPES)-{'L','own_best','five_to_limit'}}.get(actual['kind'],set())
            if not true_types.intersection(feasible.types):violation.append('type')
            if actual['kind']=='L' and ((feasible.limit_lower is not None and actual['price']<feasible.limit_lower) or
                                         (feasible.limit_upper is not None and actual['price']>feasible.limit_upper)):
                violation.append('limit_price')
            if not any(lo<=actual['qty']<=hi for t,(lo,hi) in feasible.quantity_by_type.items() if t in true_types):
                violation.append('quantity')
            if violation:violations.append(dict(order_id=oid,fields=violation,true=actual,feasible=asdict(feasible),context=asdict(context)))
        observed_qty=executed+o.native_add_qty
        v1_price=observation.residual_price if o.native_add_seq is not None else (max(prices) if o.side=='B' else min(prices))
        worst=(max(prices) if o.side=='B' else min(prices)) if prices else -1
        sign=1 if o.side=='B' else -1
        limit_low,limit_high=feasible.limit_lower,feasible.limit_upper
        lower_k,upper_k=-1,-1
        if executed and opposite_best is not None and limit_low is not None and limit_high is not None:
            lower_k,upper_k=sorted((sign*(limit_low-opposite_best),sign*(limit_high-opposite_best)))
            lower_k=max(0,lower_k)
        record=dict(market=market,date=date,code=code,board=board,channel_no=int(frame.channel_no.iloc[0]),
                    order_id=oid,first_seq=o.first_seq,birth_ns=int(birth_time.value),side=o.side,seconds=float(seconds),
                    active=bool(executed),episode_complete=complete,executed=executed,residual_qty=o.native_add_qty,
                    residual_price=_integer(observation.residual_price),worst_price=worst,levels=len(set(prices)),
                    exhausted=o.execution_exhausted_level is True,next_price=_integer(after.get(oid)),
                    opposite_best=_integer(opposite_best),own_best=_integer(own_best),
                    limit_lower=_integer(limit_low),limit_upper=_integer(limit_high),
                    protection_lower=_integer(feasible.protection_lower),protection_upper=_integer(feasible.protection_upper),
                    types=encode_types(feasible.types),qty_lower=min(v[0] for v in feasible.quantity_by_type.values()),
                    qty_upper=max(v[1] for v in feasible.quantity_by_type.values()),
                    proof_price=_integer(feasible.proof_price),proof_type=feasible.proof_type or '',proof_qty=_integer(feasible.proof_qty),
                    cannot_reach_next=feasible.cannot_reach_next_level is True,lower_k=lower_k,upper_k=upper_k,
                    v1_price=v1_price,v1_qty=o.original_qty if o.original_qty is not None else observed_qty,
                    true_qty=actual['qty'] if actual else -1,true_price=_integer(actual['price']) if actual else -1,
                    true_type=actual['kind'] if actual else '',rule_violation=bool(violation),
                    opposite_prices=list(opposite[0]),opposite_quantities=list(opposite[1]))
        depths=np.cumsum(opposite[1])
        for level in (1,2,5,10):
            depth=int(depths[min(level,len(depths))-1]) if len(depths) else 0
            record[f'log_qty_depth{level}']=float(np.log1p(observed_qty/max(depth,1)))
        record.update(log_price_tick=float(np.log(max(opposite_best or v1_price,1))),growth_board=float(board!='main'),
                      seconds_0_30=float(seconds<30),seconds_30_60=float(30<=seconds<60),
                      seconds_60_120=float(60<=seconds<120),seconds_120_300=float(seconds>=120),
                      round_lot=float(observed_qty%100==0),
                      log_previous_activity=float(np.log1p(max(previous_activity or 0,0))),
                      previous_activity_missing=float(previous_activity is None))
        record['stock_complete']=failure is None
        rows.append(record)
    diagnostics=dict(market=market,date=date,code=code,status='complete' if failure is None else 'native_replay_failure',
                     source_rows=len(frame),replayed_rows=position+1 if failure is None else position,
                     orders=len(rows),failure=failure,mask=mask_stats,
                     counterexamples=len(violations),counterexample_samples=violations[:10],
                     rule_errors=len(rule_errors),rule_error_samples=rule_errors[:10],seconds=time.perf_counter()-started)
    return pd.DataFrame(rows),diagnostics
