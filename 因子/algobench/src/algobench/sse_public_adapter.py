"""原生沪市 v2 的公开订单事实与 v5 因子输入。"""
from __future__ import annotations

from contextlib import nullcontext
import numpy as np
import pandas as pd
from .formal_datetime import to_datetime
import time

from .sse_reconstruction import SSEReconstruction


FACT_COLUMNS = ('order_id', 'side', 'quantity', 'has_add', 'initial_quantity',
    'display_price', 'execution_price', 'first_time', 'initial_end_seq',
    'last_initial_time', 'removed_cancel_seq', 'complete')


def public_order_facts(replay: SSEReconstruction,*,include_source_endpoints=False) -> pd.DataFrame:
    """按深市 public_order_facts 的 schema 投影 r2/r3 已认证的 W5 字段。"""
    if replay.replay_version != 'sse-native-resting-v2':
        raise ValueError('SSE public v5 requires sse-native-resting-v2')
    if replay._numeric_order_projection is not None:
        return _numeric_public_order_facts(replay,include_source_endpoints=include_source_endpoints)
    # Earlier continuous-session trades still provide prices for context orders.
    start = replay.day + pd.Timedelta(hours=9, minutes=30)
    rows = []
    for oid, order in replay.orders.items():
        if order.observed_qty <= 0:
            continue
        fills = [t for t in order.initial_trades if t[1] >= start]
        price = (float((max if order.side == 'B' else min)(t[3] for t in fills))
                 if fills else np.nan)
        first = pd.Timestamp(fills[0][1] if fills else order.first_ts)
        rows.append(dict(order_id=oid, side=order.side, quantity=int(order.observed_qty),
            has_add=order.native_add_seq is not None,
            initial_quantity=sum(t[2] for t in order.initial_trades),
            display_price=float(order.resting_price) if order.native_add_seq is not None else np.nan,
            execution_price=price, first_time=first, initial_end_seq=order.episode_closed_seq,
            last_initial_time=pd.Timestamp(fills[-1][1]) if fills else first,
            removed_cancel_seq=None, complete=order.episode_closed_seq is not None,
            first_native_seq=order.first_seq,first_native_ts=order.first_ts,native_add_seq=order.native_add_seq,
            last_initial_seq=order.initial_trades[-1][0] if order.initial_trades else None,
            initial_deepest_price=(price if len(fills)==len(order.initial_trades) else
                float((max if order.side=='B' else min)(t[3] for t in order.initial_trades)))
                if order.initial_trades else np.nan))
    extra=('first_native_seq','first_native_ts','native_add_seq','last_initial_seq','initial_deepest_price')
    frame=pd.DataFrame(rows,columns=(*FACT_COLUMNS,*extra) if include_source_endpoints else FACT_COLUMNS)
    if include_source_endpoints:
        for name in ('first_native_seq','native_add_seq','last_initial_seq'):
            frame[name]=pd.array([row[name] for row in rows],dtype='Int64')
    return frame.set_index('order_id',drop=False)


def _numeric_public_order_facts(replay,*,include_source_endpoints):
    from .event_prestate_accel import SSE_ORDER_PROJECTION_COLUMNS
    ids,sides,values=replay._numeric_order_projection
    data={name:values[:,i] for i,name in enumerate(SSE_ORDER_PROJECTION_COLUMNS)}
    first,add=data['first_pos'],data['add_pos']
    has_add=add>=0
    sequence=replay.events.seq.to_numpy(np.int64)
    prices=replay.events.price_tick.to_numpy(np.int64)
    timestamps=replay.events.ts.to_numpy('datetime64[ns]')
    first_time=timestamps[np.where(data['first_window_initial_pos']>=0,data['first_window_initial_pos'],first)]
    ends=data['episode_end_seq']
    if np.any(ends<0):
        ends=ends.astype(float)
        ends[ends<0]=np.nan
    def optional_sequence(positions):
        return pd.arrays.IntegerArray(sequence[np.maximum(positions,0)].copy(),positions<0)
    extra=('first_native_seq','first_native_ts','native_add_seq','last_initial_seq','initial_deepest_price')
    frame=pd.DataFrame(dict(order_id=ids,side=np.where(sides==1,'B','S'),quantity=data['observed_qty'],
        has_add=has_add,initial_quantity=data['initial_qty'],
        display_price=np.where(has_add,prices[np.maximum(add,0)],np.nan),
        execution_price=np.where(data['first_window_initial_pos']>=0,data['window_extreme'],np.nan),
        first_time=first_time,initial_end_seq=ends,
        last_initial_time=np.where(data['last_window_initial_pos']>=0,
            timestamps[np.maximum(data['last_window_initial_pos'],0)],first_time),
        removed_cancel_seq=[None]*len(ids),complete=data['episode_end_seq']>=0,
        first_native_seq=pd.array(sequence[first],dtype='Int64'),first_native_ts=timestamps[first],
        native_add_seq=optional_sequence(add),last_initial_seq=optional_sequence(data['last_initial_pos']),
        initial_deepest_price=np.where(data['initial_qty']>0,data['initial_extreme'],np.nan)),
        columns=(*FACT_COLUMNS,*extra) if include_source_endpoints else FACT_COLUMNS)
    return frame.set_index('order_id',drop=False)


def _certified_source_block(replay,window_spec):
    """Reuse normalization proven by the SSE source replay and checked value domains."""
    from .event_windows import CanonicalEventBlock,_window_position_arrays
    from lowlat.events import normalize_code,classify_phase,_normalize_vendor_side_columns
    source=replay.events
    integers=('channel_no','seq','qty','price_tick','order_id','bid_id','ask_id')
    if source.empty or any(source[name].dtype!=np.dtype('int64') for name in integers):return None
    if not pd.api.types.is_datetime64_any_dtype(source.ts.dtype):return None
    if any(source[name].dtype!=object for name in ('code','side','ord_type')):return None
    codes=source.code.unique()
    if len(codes)!=1 or type(codes[0]) is not str or normalize_code(codes[0])!=codes[0]:return None
    for name in ('side','ord_type'):
        if any(type(value) is not str or value!=value.upper() or name=='ord_type' and len(value)>1
                for value in source[name].unique()):return None
    if not source.etype.isin(('order','trade','cancel')).all():return None
    sequence=source.seq.to_numpy(copy=False)
    if np.any(sequence<=0) or np.any(sequence[1:]<=sequence[:-1]):return None
    if not source.channel_no.eq(replay.channel_no).all():return None
    frame=source.copy(deep=False).reset_index(drop=True)
    frame['etype']=frame.etype.astype(str)
    _normalize_vendor_side_columns(frame)
    if 'phase' not in frame:frame['phase']=classify_phase(frame.ts)
    frame['event_pos']=np.arange(len(frame),dtype=np.int64)
    context,evidence,future=_window_position_arrays(frame,timestamp_column='ts',window_spec=window_spec)
    frame['formal_view']='future_forbidden'
    frame.loc[context,'formal_view']='context'
    frame.loc[evidence,'formal_view']='evidence'
    return CanonicalEventBlock(frame,context,evidence,future,window_spec)


def _sequence_positions(axis,keys):
    """在已验证的递增整数轴内对齐；重复键保持原查询顺序。"""
    keys=np.asarray(keys,dtype=np.int64)
    positions=np.searchsorted(axis,keys)
    valid=positions<len(axis)
    valid[valid]&=axis[positions[valid]]==keys[valid]
    if not valid.all():
        raise ValueError('public sequence endpoint is absent from its certified integer axis')
    return positions


def build_public_input(events, *, window_spec, channel_index, variant='px', top_n=5,
                       reconstruction=None, phase=None, accelerated=True, kernel_projection=False,
                       calibration_projection=False,reuse_certified_source=True,post_quote_projection=False):
    """复用原生盘口前后态；逻辑入场仅供公共整数账本和因子层消费。"""
    from types import SimpleNamespace
    from .event_windows import canonicalize_event_block, split_event_windows,attach_numeric_events
    from .event_prestate import build_event_prestate, _PostStateFrame
    from .formal_lifecycle import FormalLifecycleReplay, _LIFECYCLE_PRESTATE_COLUMNS
    from .formal_lifecycle_accel import capture_replayed_pair_children, clean_lifecycle, inferred_optional_int64
    from .replay_options import ReplayOptions, NATIVE_SSE_CUTOFF_REPLAY
    from .sse_phase import reconstruct_eligible, PhaseStatus, SSEDayExcluded
    from .sse_visible_input import substitute_public_input, summarize_public_input
    from .sse_channel_sequence import EQUITY_CLOCK

    if sum((kernel_projection,calibration_projection,post_quote_projection))>1:
        raise ValueError("SSE input projections must be selected independently")
    phases = {}
    def begin():
        return time.perf_counter(), time.process_time()
    def finish(name, start):
        end = time.perf_counter()
        phases[name] = dict(wall_seconds=end-start[0], cpu_seconds=time.process_time()-start[1],
            started_monotonic=start[0], ended_monotonic=end)
    start = begin()
    if phase is not None and phase.excluded:
        raise SSEDayExcluded('停牌（阶段码）')
    replay = reconstruction or reconstruct_eligible(events, window_spec=window_spec,
        status=phase if phase is not None else PhaseStatus(), capture_book_state=False,accelerated=accelerated,
        materialize_orders=not (kernel_projection or calibration_projection),
        capture_prestate_order_slots=kernel_projection or calibration_projection)
    finish('reconstruction', start)
    if channel_index.clock != EQUITY_CLOCK:
        raise ValueError('SSE public input requires Q_equity')
    if (channel_index.day != str(replay.day.date()) or channel_index.channel_no != replay.channel_no
            or channel_index.completeness['cutoff_exclusive'] != str(replay.cutoff)):
        raise ValueError('SSE public clock date/channel/cutoff differs')
    start = begin()
    facts = public_order_facts(replay,include_source_endpoints=True)
    finish('facts', start)
    start = begin()
    block=_certified_source_block(replay,window_spec) if reuse_certified_source else None
    reused_source=block is not None
    block = attach_numeric_events(block if reused_source else canonicalize_event_block(replay.events, window_spec=window_spec))
    columns = None
    if kernel_projection:
        from .event_prestate import EVENT_IDENTITY_COLUMNS, PAIR_CANDIDATE_PRESTATE_COLUMNS
        columns = tuple(dict.fromkeys((*EVENT_IDENTITY_COLUMNS, *PAIR_CANDIDATE_PRESTATE_COLUMNS,
            'qty_ahead_pre', 'pre_state_complete_pre', 'ref_complete_pre')))
    if calibration_projection:
        from .formal_real_data_calibration import STRUCTURAL_EVENT_PRESTATE_COLUMNS
        columns = tuple(dict.fromkeys((*STRUCTURAL_EVENT_PRESTATE_COLUMNS,
            'pre_state_complete_pre','ref_complete_pre')))
    pre = None
    emitted_legs=None
    quote_columns=('ts','event_pos','best_bid_tick_pre','best_ask_tick_pre',
        'best_bid_qty_pre','best_ask_qty_pre')
    post_columns = None
    if calibration_projection:
        from .formal_real_data_calibration import STRUCTURAL_EVENT_PRESTATE_LEGS
        emitted_legs=STRUCTURAL_EVENT_PRESTATE_LEGS
        post_columns=(*quote_columns,'seq','event_leg')
    if post_quote_projection:
        post_columns=(*quote_columns,'seq','event_leg','action_order_id',
            'bid_depth_topn_pre','ask_depth_topn_pre','microprice_tick_pre')
    order_slots = replay._prestate_order_slots if reconstruction is None else None
    if accelerated:
        from .event_prestate_accel import build_certified_sse_prestate
        pre = build_certified_sse_prestate(block, replay, top_n=top_n,
            projected_columns=columns, capture_post=not kernel_projection,emitted_event_legs=emitted_legs,
            post_projected_columns=post_columns, order_slots=order_slots)
    numeric_prestate = pre is not None
    if pre is None:
        pre = build_event_prestate(split_event_windows(block), top_n=top_n,
            replay_options=ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY, True), capture_post=not kernel_projection,
            projected_columns=columns,emitted_event_legs=emitted_legs)
    holder = pre.attrs.get('szse_post_state_frame')
    native_post = None
    if not kernel_projection:
        native_post = holder.frame if holder is not None else pre.copy()
    if calibration_projection and not numeric_prestate:
        native_post=native_post.loc[native_post.event_leg.isin(emitted_legs)].reset_index(drop=True)
        pre=pre.reset_index(drop=True)
        for side,reduce in (('bid',np.min),('ask',np.max)):
            books=native_post[side+'_prices_topn_pre']
            native_post[side+'_topn_count_pre']=np.fromiter((len(book) for book in books),dtype=np.int64,count=len(books))
            native_post[side+'_topn_boundary_pre']=[float(reduce(book)) if len(book) else np.nan for book in books]
        native_post=native_post.loc[:,[name for name in columns if name in native_post]]
    if post_columns is not None:
        native_post=native_post.loc[:,list(post_columns)]
    finish('prestate', start)
    phases['prestate']['certified_source_reused']=reused_source
    phases['prestate']['certified_order_slots_reused']=numeric_prestate and order_slots is not None
    start = begin()
    component_start=begin()
    construction_components={}
    def component(name):
        nonlocal component_start
        current=begin()
        construction_components[name]=dict(wall_seconds=current[0]-component_start[0],
            cpu_seconds=current[1]-component_start[1])
        component_start=current
    native = block.frame
    native_sequences = native.seq.to_numpy(np.int64)
    sequence = channel_index.map_sequence(native_sequences)
    mapped = native.copy()
    mapped['seq'] = sequence
    residual_ids = set()
    # 后态容器只替换公共盘口列，与 build_event_prestate 自身的后态持有一致。
    book_columns = ('best_bid_tick_pre', 'best_ask_tick_pre', 'best_bid_qty_pre', 'best_ask_qty_pre',
        'bid_prices_topn_pre', 'bid_qty_topn_pre', 'ask_prices_topn_pre', 'ask_qty_topn_pre',
        'bid_depth_topn_pre', 'ask_depth_topn_pre', 'bid_depth_total_pre', 'ask_depth_total_pre',
        'spread_ticks_pre', 'book_imbalance_pre', 'microprice_tick_pre', 'pre_state_complete_pre',
        'bid_topn_count_pre','ask_topn_count_pre','bid_topn_boundary_pre','ask_topn_boundary_pre')
    projected_post = native_post
    residual_post_sequences = {}
    initial = facts.loc[facts.initial_quantity.gt(0)]
    first_sequences = initial.first_native_seq.to_numpy(np.int64)
    source_positions=np.searchsorted(native_sequences,first_sequences)
    if (np.any(source_positions>=len(native_sequences)) or
            not np.array_equal(native_sequences[source_positions],first_sequences)):
        raise ValueError('logical births require their original native source row')
    births = native.iloc[source_positions].reset_index(drop=True)
    births['seq'] = sequence[source_positions]-1
    births['etype'], births['ord_type'] = 'order', 'L'
    births['order_id'] = initial.order_id.to_numpy(np.int64)
    births['bid_id'], births['ask_id'] = 0, 0
    births['side'] = initial.side.to_numpy()
    births['qty'] = initial.quantity.to_numpy(np.int64)
    births['price_tick'] = np.where(initial.has_add,initial.display_price,initial.initial_deepest_price).astype(np.int64)
    births['ts'] = to_datetime(initial.first_native_ts.to_numpy())
    if calibration_projection:
        trade_positions=np.flatnonzero(pre.event_leg.isin(('trade_bid','trade_ask')).to_numpy())
        pre_sequences=pre.seq.to_numpy(np.int64)[trade_positions]
        locations=np.searchsorted(pre_sequences,first_sequences)
        valid=locations<len(pre_sequences)
        valid[valid]&=pre_sequences[locations[valid]]==first_sequences[valid]
        birth_pre=pre.iloc[trade_positions[locations[valid]]].copy(deep=False)
        birth_pre.index=pd.RangeIndex(len(birth_pre))
    else:
        pre_lookup=pre.loc[pre.event_leg.isin(('trade_bid','trade_ask'))].set_index(['seq','action_order_id'])
        keys=pd.MultiIndex.from_arrays([first_sequences,births.order_id.to_numpy(np.int64)],
            names=pre_lookup.index.names)
        locations=pre_lookup.index.get_indexer(keys)
        valid=locations>=0
        birth_pre=pre_lookup.iloc[locations[valid]].reset_index()
    entries = births.loc[valid]
    for name in ('seq', 'etype', 'ord_type', 'price_tick', 'qty', 'ts'):
        birth_pre[name] = entries[name].to_numpy()
    birth_pre['event_leg'] = 'order'
    birth_pre['action_order_id'] = entries.order_id.to_numpy(np.int64)
    birth_pre['action_side'] = entries.side.to_numpy()
    birth_pre['trade_price_tick'], birth_pre['trade_direction'] = 0, 0
    birth_pre['qty_ahead_pre'] = 0
    birth_pre['amount_reference_price_tick_pre'] = entries.price_tick.to_numpy(np.int64)
    birth_pre['amount_reference_reason_pre'] = 'submit_price'
    for name in ('ref_complete_pre', 'count_eligible_pre', 'qty_eligible_pre', 'amount_eligible_pre'):
        birth_pre[name] = True
    component('source_and_births')
    if initial.empty:
        births = pd.DataFrame(columns=mapped.columns)
    if birth_pre.empty:
        birth_pre = pd.DataFrame(columns=pre.columns)
    birth_post = None if kernel_projection else birth_pre
    if kernel_projection:
        pre = pre.loc[pre.event_leg.isin(('order', 'cancel'))].copy(deep=False)
        pre.index=pd.RangeIndex(len(pre))
    residual=initial.loc[initial.has_add]
    residual_ids=set(residual.order_id.to_numpy(np.int64))
    residual_post_sequences=dict(zip(residual.last_initial_seq.to_numpy(np.int64),
        residual.native_add_seq.to_numpy(np.int64)))
    if residual_post_sequences and not kernel_projection:
        native_orders = np.flatnonzero(native_post.event_leg.eq('order').to_numpy())
        native_order_sequences = native_post.seq.to_numpy(np.int64)[native_orders].tolist()
        order_positions = dict(zip(native_order_sequences, native_orders.tolist(), strict=True))
        mapped_sources = projected_post.seq.map(residual_post_sequences)
        targets = mapped_sources.notna() & mapped_sources.isin(order_positions)
        sources = mapped_sources.loc[targets].map(order_positions).to_numpy(np.int64)
        for name in book_columns:
            if name not in projected_post:
                continue
            projected_post.loc[targets, name] = pd.Series(native_post[name].iloc[sources].to_numpy(),
                index=projected_post.index[targets])
    remove = mapped.etype.eq('order') & mapped.order_id.isin(residual_ids)
    public_events = pd.concat([mapped.loc[~remove], pd.DataFrame(births, columns=mapped.columns)], ignore_index=True)
    public_events = public_events.sort_values('seq', kind='stable', ignore_index=True)
    if public_events.seq.duplicated().any():
        raise ValueError('public logical birth conflicts with channel clock')
    public_events['event_pos'] = np.arange(len(public_events), dtype=np.int64)
    public_events.loc[~public_events.etype.eq('order'), 'side'] = ''
    keep_states = ~(pre.event_leg.eq('order') & pre.action_order_id.isin(residual_ids))
    mapped_state_sequences = sequence[_sequence_positions(native_sequences,pre.loc[keep_states,'seq'].to_numpy(np.int64))]
    state_order = np.argsort(np.concatenate((mapped_state_sequences, birth_pre.seq.to_numpy(np.int64))), kind='stable')
    state_positions = _sequence_positions(public_events.seq.to_numpy(np.int64),np.concatenate((mapped_state_sequences,
        birth_pre.seq.to_numpy(np.int64)))[state_order])
    component('public_events')

    def project_states(frame, added):
        attrs = dict(frame.attrs)
        result = frame.loc[keep_states].copy(deep=False)
        result['seq'] = mapped_state_sequences
        result = pd.concat([result, pd.DataFrame(added, columns=frame.columns)], ignore_index=True)
        result = result.iloc[state_order]
        result.index = pd.RangeIndex(len(result))
        result['event_pos'] = state_positions
        if 'ord_type' in result:
            result['ord_type'] = 'L'
        if 'ref_complete_pre' in result:
            trade = result.event_leg.isin(('trade_bid', 'trade_ask'))
            result.loc[trade, 'ref_complete_pre'] = True
        for name in ('best_bid_tick_pre', 'best_ask_tick_pre', 'spread_ticks_pre', 'qty_ahead_pre', 'amount_reference_price_tick_pre'):
            if name in result:
                result[name] = pd.array(result[name], dtype='Int64')
        for name in ('pre_state_complete_pre', 'ref_complete_pre', 'count_eligible_pre', 'qty_eligible_pre', 'amount_eligible_pre'):
            if name in result:
                result[name] = pd.array(result[name], dtype='boolean')
        for side in ('bid','ask'):
            count,boundary=side+'_topn_count_pre',side+'_topn_boundary_pre'
            if count in result:
                result[count]=result[count].to_numpy(np.int64)
            if boundary in result:
                result[boundary]=result[boundary].to_numpy(float)
        result.attrs = attrs
        return result

    public_pre = project_states(pre, birth_pre)
    if not kernel_projection:
        if calibration_projection:
            public_post=pd.concat([projected_post.loc[keep_states,list(quote_columns)],
                birth_post.loc[:,list(quote_columns)]],ignore_index=True).iloc[state_order].reset_index(drop=True)
            public_post['event_pos']=state_positions
            for name in ('best_bid_tick_pre','best_ask_tick_pre'):
                integers=pd.array(public_post[name],dtype='Int64')
                public_post[name]=(inferred_optional_int64(integers.to_numpy(dtype=np.int64,na_value=0),integers.isna())
                    if len(integers) else [])
        else:
            public_post = project_states(projected_post, birth_post)
            for name in ('best_bid_tick_pre', 'best_ask_tick_pre', 'spread_ticks_pre', 'pre_state_complete_pre'):
                if name in public_post:
                    public_post[name] = list(public_post[name])
        public_post.attrs = {}
        public_pre.attrs['szse_post_state_frame'] = _PostStateFrame(public_post)
    component('public_states')
    mapped_facts = facts.copy(deep=False)
    # 公开匹配末端是最后一笔执行；原生 episode_closed_seq 是后继闭合凭证。
    endpoints=facts.last_initial_seq.where(facts.initial_quantity.gt(0),facts.native_add_seq).to_numpy(np.int64)
    mapped_facts['initial_end_seq'] = sequence[_sequence_positions(native_sequences,endpoints)]
    capture = capture_replayed_pair_children() if kernel_projection or calibration_projection else nullcontext(())
    with capture as pair_children:
        lifecycle = clean_lifecycle(public_events, public_pre, window_spec,
            materialize_children=not (kernel_projection or calibration_projection))
    numeric_lifecycle=lifecycle is not None
    if lifecycle is None:
        ledger = FormalLifecycleReplay(day=replay.day, code=replay.code, channel_no=replay.channel_no, window_spec=window_spec)
        ledger._measure_individual_events = False
        order_pre = {int(r.seq): r._asdict() for r in public_pre.loc[public_pre.event_leg.eq('order'),
            list(_LIFECYCLE_PRESTATE_COLUMNS)].itertuples(index=False)}
        for row in public_events.itertuples(index=False):
            ledger.consume(row, submit_pre=order_pre.get(int(row.seq), {}))
        lifecycle = ledger.finish()
    component('lifecycle')
    public_events.drop(columns='formal_view', errors='ignore', inplace=True)
    level_observation = {}
    if kernel_projection or calibration_projection:
        from .formal_factor_input import FactorInput, FactorInputOptions
        from .sse_visible_input import assert_public_input,PUBLIC_PRESTATE_ATTRIBUTES
        canonical = public_events
        canonical['ord_type'] = 'L'
        canonical['price_tick'] = canonical.price_tick.astype(float)
        aligned = mapped_facts.reindex(lifecycle.order_id)
        lifecycle['visible_has_add'] = aligned.has_add.to_numpy(bool)
        lifecycle['visible_initial_quantity'] = aligned.initial_quantity.to_numpy(np.int64)
        prices = pd.Series(np.where(mapped_facts.has_add, mapped_facts.display_price,
            mapped_facts.execution_price), index=mapped_facts.index)
        if not np.isfinite(prices.to_numpy(float)).all() or (prices<=0).any():
            raise ValueError('public orders require a positive visible price')
        aligned_prices=np.asarray(np.where(aligned.has_add,aligned.display_price,aligned.execution_price),dtype=float)
        for name in ('submit_price_tick', 'effective_price_tick_pre', 'amount_reference_price_tick_pre'):
            lifecycle[name] = aligned_prices
        lifecycle['amount_reference_reason_pre'] = 'submit_price'
        lifecycle['submit_qty']=aligned.quantity.to_numpy(np.int64)
        lifecycle['submit_ts']=to_datetime(aligned.first_time.to_numpy())
        lifecycle['fill_ratio'] = lifecycle.traded_qty/lifecycle.submit_qty
        lifecycle['cancel_ratio'] = lifecycle.cancelled_qty/lifecycle.submit_qty
        public_pre['price_tick'] = public_pre.price_tick.astype(float)
        locations=mapped_facts.index.get_indexer(public_pre.action_order_id)
        if np.any(locations<0):
            raise ValueError('native public projection references an unknown logical order')
        pre_prices=prices.to_numpy(float)[locations]
        public_pre['amount_reference_price_tick_pre'] = pre_prices
        if calibration_projection:
            order=public_pre.event_leg.eq('order').to_numpy()
            trade=public_pre.event_leg.isin(('trade_bid','trade_ask')).to_numpy()
            initial_qty=mapped_facts.initial_quantity.to_numpy(np.int64)[locations]
            fact_quantity=mapped_facts.quantity.to_numpy(np.int64)
            fact_time=to_datetime(mapped_facts.first_time).to_numpy()
            public_pre['visible_has_add']=mapped_facts.has_add.to_numpy(bool)[locations]
            public_pre['visible_initial_quantity']=initial_qty
            public_pre['visible_side_sign']=np.where(mapped_facts.side.to_numpy()[locations]=='B',1.,-1.)
            candidates=np.flatnonzero(order & (initial_qty>0))
            ends=mapped_facts.initial_end_seq.to_numpy(np.int64)[locations[candidates]]
            display_positions=np.searchsorted(public_pre.seq.to_numpy(np.int64),ends,side='right')
            displayed=display_positions<len(public_pre)
            targets=candidates[displayed]
            for name in ('best_bid_tick_pre','best_ask_tick_pre'):
                values=public_pre[name].to_numpy(copy=True)
                values[targets]=public_pre[name].to_numpy()[display_positions[displayed]]
                public_pre['visible_display_'+name]=values
            public_pre.loc[order,'amount_reference_reason_pre']='submit_price'
            public_pre.loc[~trade,'price_tick']=pre_prices[~trade]
            if 'effective_price_tick_pre' in public_pre:
                public_pre['effective_price_tick_pre']=pre_prices
            public_pre.loc[trade,'price_tick']=public_pre.loc[trade,'trade_price_tick']
            public_pre.loc[order,'qty']=fact_quantity[locations[order]]
            public_pre.loc[order,'ts']=fact_time[locations[order]]
            public_pre.loc[order & (initial_qty>0),'qty_ahead_pre']=0.
            selected=canonical.etype.eq('order')
            canonical_locations=mapped_facts.index.get_indexer(canonical.loc[selected,'order_id'])
            if np.any(canonical_locations<0):
                raise ValueError('public events reference an unknown logical order')
            canonical.loc[selected,'price_tick']=prices.to_numpy(float)[canonical_locations]
            canonical.loc[selected,'qty']=fact_quantity[canonical_locations]
            canonical.loc[selected,'ts']=fact_time[canonical_locations]
        for frame in (canonical, lifecycle, public_pre):
            frame.drop(columns=[name for name in frame if name.startswith(
                ('original_', 'raw_', 'native_', 'source_ord_type', 'source_price'))], inplace=True)
        canonical.attrs, lifecycle.attrs = {}, {}
        public_pre.attrs.pop('szse_post_state_frame', None)
        public_pre.attrs={k:v for k,v in public_pre.attrs.items() if k in PUBLIC_PRESTATE_ATTRIBUTES}
        public_pre.attrs['sse_calibration_projection'] = 'structural_v1' if calibration_projection else 'pair_kernel_v1'
        result = FactorInput(canonical, lifecycle, public_pre, FactorInputOptions(
            public_order_behavior=True, response_variant=variant, union_a=True, trade_price_concentration=True),
            _pair_children=pair_children[0] if pair_children else None)
        assert_public_input(result, mapped_facts)
    else:
        if calibration_projection:
            public_pre.attrs.pop('szse_post_state_frame',None)
        result = substitute_public_input(public_events,
            SimpleNamespace(lifecycle=lifecycle, event_prestate=public_pre), mapped_facts,
            variant=variant, take_ownership=True,level_observation=level_observation)
    component('public_fields')
    if calibration_projection:
        public_post['ts']=result.events.ts.to_numpy('datetime64[ns]')[state_positions]
        result.event_prestate.attrs['szse_post_state_frame']=_PostStateFrame(public_post)
        result.event_prestate.attrs['sse_calibration_projection']='structural_v1'
    handoff = summarize_public_input(result, mapped_facts, clock=channel_index.identity)
    component('qualification')
    finish('input_construction', start)
    phases['input_construction']['components']=construction_components
    if level_observation:
        phases['input_construction']['public_price_level'] = level_observation
    return result, dict(contract='sse-native-v2-public-v5', replay=replay.diagnostics(),
        clock=channel_index.identity, phases=phases, synthetic_births=len(births),
        merged_residuals=len(residual_ids), input_handoff=handoff, numeric_prestate=numeric_prestate,
        lifecycle_child_mode=('canonical_event_arrays' if numeric_lifecycle and
            (kernel_projection or calibration_projection) else 'materialized'))
