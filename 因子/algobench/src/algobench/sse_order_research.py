"""Order-level research projections beside the strict native publication book.

独立研究循环仅支持 sse-native-resting-v1，不提供 v2 截止闭合。
"""
from __future__ import annotations
from dataclasses import asdict
import time
import numpy as np
import pandas as pd
from .paths import ensure_reuse_paths
from .sse_reconstruction import LogicalOrder
from .sse_original_order_rules import RuleContext, Observation, feasible_set,price_bounds,absolute_price_bounds
from .sse_truth_mask import szse_to_sse_publication

TYPES=('L','five_ioc','five_to_limit','opposite_best','own_best','all_ioc','fill_or_kill')
FEATURES=('log_qty_depth1','log_qty_depth2','log_qty_depth5','log_qty_depth10',
          'levels','log_price_tick','growth_board','seconds_0_30','seconds_30_60',
          'seconds_60_120','seconds_120_300','round_lot','log_previous_activity','previous_activity_missing')


def tick(value):
    if value is None or pd.isna(value) or float(value)<=0:return None
    native=int(round(float(value)*10000))
    if native%100:raise ValueError('stock price is off A-share tick grid')
    return native//100


def truth_price(value,kind):
    if kind=='L':return tick(value)
    # M/U quote fields do not specify a submitted limit price. Tick-compatible
    # quote fields can be retained for auditing; placeholders stay unknown.
    try:return tick(value)
    except (ValueError,OverflowError):return None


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
    from sirui_trading_window import active_monotonic
    from snapshot.events import build_event_stream
    from snapshot.sse_orderbook import SSEOrderBook
    started=active_monotonic()
    metadata=metadata or {}
    tables=[f.copy() for f in (order,trade,cancel)]
    for f in tables:
        if 'received_time' not in f:f['received_time']=f.data_time
        for name in ('code','side','ord_type'):
            if name in f:f[name]=f[name].map(lambda v:v.decode('ascii') if isinstance(v,bytes) else str(v))
    truth={}
    mask_stats={}
    if market=='XSHE':
        truth={int(r.order_id):dict(qty=int(r.qty),price=truth_price(r.price,str(r.ord_type)[:1]),kind=str(r.ord_type)[:1])
               for r in tables[0].itertuples(index=False)}
        try:
            *tables,mask_stats=szse_to_sse_publication(*tables)
        except Exception as error:
            return pd.DataFrame(),dict(market=market,date=date,code=code,status='mask_failure',
                                       error=f'{type(error).__name__}: {error}',seconds=active_monotonic()-started)
        for f in tables:f['code']='6'+str(code)[1:]
    frame=build_event_stream(*tables).rename(columns={'evtype':'etype','price_i':'price_tick'})
    frame=frame.loc[frame.ts.lt(date+' 09:35:00')].copy()
    source=[c for c in frame if c!='received_ts']
    frame=frame.sort_values('received_ts',kind='stable').drop_duplicates(source).sort_values('seq',kind='stable').reset_index(drop=True)
    board='star' if market=='XSHG' and code.startswith(('688','689')) else 'chinext' if market=='XSHE' and code.startswith('3') else 'main'
    if frame.seq.duplicated().any() or (len(frame) and not frame.ts.is_monotonic_increasing):
        rows=unavailable_orders(frame,[],market,date,code,board,metadata,truth)
        return pd.DataFrame(rows),dict(market=market,date=date,code=code,status='source_sequence_conflict',
            duplicate_sequences=int(frame.seq.duplicated().sum()),timestamp_reversals=int(frame.ts.diff().lt(pd.Timedelta(0)).sum()),
            mask=mask_stats,counterexamples=sum(r['rule_violation'] for r in rows),rule_errors=0,seconds=active_monotonic()-started)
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
        proof_qty=o.original_qty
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
        support_lower,support_upper=-1,-1
        if executed and opposite_best is not None and limit_low is not None and limit_high is not None:
            lower_k,upper_k=sorted((sign*(limit_low-opposite_best),sign*(limit_high-opposite_best)))
            lower_k=max(0,lower_k)
            entry_low,entry_high=price_bounds(context,o.side)
            endpoint=entry_high if o.side=='B' else entry_low
            if endpoint is not None:
                support_lower,support_upper=0,sign*(endpoint-opposite_best)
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
                    quantity_lower_by_type=[feasible.quantity_by_type[t][0] if t in feasible.types else -1 for t in TYPES],
                    quantity_upper_by_type=[feasible.quantity_by_type[t][1] if t in feasible.types else -1 for t in TYPES],
                    proof_price=_integer(feasible.proof_price),proof_type=feasible.proof_type or '',proof_qty=_integer(feasible.proof_qty),
                    cannot_reach_next=feasible.cannot_reach_next_level is True,lower_k=lower_k,upper_k=upper_k,
                    support_lower=support_lower,support_upper=support_upper,proof_submit_ns=-1 if o.submit_ts is None else int(o.submit_ts.value),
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
        record['source_status']='native_book_verified'
        record['v1_computable']=True
        rows.append(record)
    if failure is not None:
        unavailable=unavailable_orders(frame,rows,market,date,code,board,metadata,truth)
        rows.extend(unavailable)
        violations.extend(dict(order_id=r['order_id'],fields=['unavailable_bounds']) for r in unavailable if r['rule_violation'])
    diagnostics=dict(market=market,date=date,code=code,status='complete' if failure is None else 'native_replay_failure',
                     source_rows=len(frame),replayed_rows=position+1 if failure is None else position,
                     orders=len(rows),failure=failure,mask=mask_stats,
                     counterexamples=len(violations),counterexample_samples=violations[:10],
                     rule_errors=len(rule_errors),rule_error_samples=rule_errors[:10],seconds=active_monotonic()-started)
    return pd.DataFrame(rows),diagnostics


def unavailable_orders(frame,verified,market,date,code,board,metadata,truth):
    """Retain every observed identity after a source failure with broad bounds.

    No quote, original arrival time or absence of a residual is certified after
    the book becomes unavailable. Raw observed executions still bound a limit
    price, and published quantities give an original-quantity lower bound.
    """
    kept={r['order_id'] for r in verified};parts=[]
    for kind in ('order','cancel'):
        f=frame.loc[frame.etype.eq(kind),['order_id','side','seq','ts','qty','price_tick']].copy()
        f['kind']=kind;parts.append(f)
    t=frame.loc[frame.etype.eq('trade')]
    for side,column in (('B','bid_id'),('S','ask_id')):
        f=t[[column,'seq','ts','qty','price_tick']].rename(columns={column:'order_id'}).copy()
        f['side']=side;f['kind']='trade';parts.append(f)
    legs=pd.concat(parts,ignore_index=True).sort_values('seq',kind='stable')
    rows=[]
    for oid,part in legs.groupby('order_id',sort=False):
        oid=int(oid)
        if oid in kept:continue
        first=part.iloc[0];seconds=(pd.Timestamp(first.ts)-pd.Timestamp(date+' 09:30:00')).total_seconds()
        if not 0<=seconds<300:continue
        side=part.side.iloc[0]
        a=part.loc[part.kind.eq('order')];trades=part.loc[part.kind.eq('trade')];c=part.loc[part.kind.eq('cancel')]
        active=t.loc[(t.side.eq('B')&t.bid_id.eq(oid))|(t.side.eq('S')&t.ask_id.eq(oid))]
        executed=int(active.qty.sum());residual=int(a.qty.sum())
        total_observed=max(executed+residual,int(trades.qty.sum()+c.qty.sum()))
        qty_lower=max(total_observed,200) if side=='B' and board=='star' else ((total_observed+99)//100)*100 if side=='B' else total_observed
        absolute_lower,absolute_upper=absolute_price_bounds(market,tick(metadata.get('limit_down')),tick(metadata.get('limit_up')))
        lower,upper=absolute_lower,_integer(absolute_upper)
        if len(trades):
            if side=='B':lower=max(lower,int(trades.price_tick.max())//100)
            else:upper=min(upper,int(trades.price_tick.min())//100) if upper>=0 else int(trades.price_tick.min())//100
        residual_price=int(a.price_tick.iloc[0])//100 if len(a) else -1
        if residual_price>=0:lower=upper=residual_price
        allowed=('L','five_ioc','five_to_limit','opposite_best','own_best') if market=='XSHG' else ('L','five_ioc','all_ioc','fill_or_kill','opposite_best','own_best')
        if market=='XSHG' and board=='main' and metadata.get('is_st') is True:allowed=('L',)
        if board=='star' and qty_lower>50000:allowed=('L',)
        actual=truth.get(oid)
        worst=int(active.price_tick.max() if side=='B' else active.price_tick.min())//100 if len(active) else -1
        record=dict(market=market,date=date,code=code,board=board,channel_no=int(frame.channel_no.iloc[0]),
                    order_id=oid,first_seq=int(first.seq),birth_ns=int(pd.Timestamp(first.ts).value),side=side,seconds=float(seconds),
                    active=bool(len(active)),episode_complete=False,executed=executed,residual_qty=residual,
                    residual_price=residual_price,worst_price=worst,levels=int(active.price_tick.nunique()),
                    exhausted=False,next_price=-1,opposite_best=-1,own_best=-1,limit_lower=lower,limit_upper=upper,
                    protection_lower=absolute_lower,protection_upper=_integer(absolute_upper),
                    types=encode_types(allowed),qty_lower=qty_lower,qty_upper=100000 if board=='star' else 1000000,
                    quantity_lower_by_type=[qty_lower if t in allowed else -1 for t in TYPES],
                    quantity_upper_by_type=[((100000 if t=='L' else 50000) if board=='star' else 1000000) if t in allowed else -1 for t in TYPES],
                    proof_price=-1,proof_type='',proof_qty=-1,cannot_reach_next=False,lower_k=-1,upper_k=-1,
                    support_lower=-1,support_upper=-1,proof_submit_ns=-1,
                    v1_price=-1,v1_qty=-1,true_qty=actual['qty'] if actual else -1,
                    true_price=_integer(actual['price']) if actual else -1,true_type=actual['kind'] if actual else '',rule_violation=False,
                    opposite_prices=[],opposite_quantities=[],stock_complete=False,
                    source_status='native_book_unavailable; original_arrival_unknown',v1_computable=False)
        record.update({name:0. for name in FEATURES if name!='levels'})
        record.update(growth_board=float(board!='main'),round_lot=float(total_observed%100==0),
                      log_price_tick=float(np.log(max(residual_price,worst,1))),previous_activity_missing=1.)
        if actual:
            true_types={'L':{'L'},'U':{'own_best'},'M':set(TYPES)-{'L','own_best','five_to_limit'}}.get(actual['kind'],set())
            record['rule_violation']=not true_types.intersection(allowed) or not any(
                record['quantity_lower_by_type'][i]<=actual['qty']<=record['quantity_upper_by_type'][i]
                for i,t in enumerate(TYPES) if t in true_types and t in allowed) or (
                actual['kind']=='L' and (actual['price']<lower or (upper>=0 and actual['price']>upper)))
        rows.append(record)
    return rows
