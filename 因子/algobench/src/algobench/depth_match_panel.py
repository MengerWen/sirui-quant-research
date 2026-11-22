"""Causal order projection sharing the established numeric book replay."""
from __future__ import annotations

from datetime import time as clock_time
from dataclasses import replace
import time

import numpy as np
import pandas as pd

from .event_windows import CanonicalEventArrays, CanonicalEventBlock, split_event_windows
from .event_prestate_accel import build_event_prestate_with_depth_accelerated, njit
from .formal_evaluation_specs import FactorWindowSpec
from .depth_match_registry import depth_match_registry_hash
from .depth_match_factors import window_bounds
from .formal_model328_manifest import content_hash

WINDOW = FactorWindowSpec('open5m', 'mkt_szse', 'win_0930_0935', clock_time(9, 30),
                         clock_time(9, 35), 'same_day', depth_match_registry_hash())
PRE_COLUMNS = ('seq', 'ts', 'event_pos', 'action_order_id', 'action_side', 'ord_type',
               'price_tick', 'qty', 'best_bid_tick_pre', 'best_ask_tick_pre',
               'bid_prices_topn_pre', 'ask_prices_topn_pre', 'bid_qty_topn_pre',
               'ask_qty_topn_pre', 'pre_state_complete_pre')
PROJECT_COLUMNS = ('order_key', 'channel_no', 'seq', 'submit_ns', 'side', 'Q', 'D1', 'D2',
                   'p1', 'p2', 'A', 'R2', 'B1', 'E', 'excess_cancel', 'active_qty',
                   'lag_D1', 'lag_p1', 'lag_observable', 'state_reason')


def _execution_scan(kind, ts, qty, price, side, types, order_slot, bid_slot, ask_slot,
                    target, initial_depth, initial_price, checkpoints, cutoff):
    n = len(target)
    remaining = np.zeros(n, np.int64)
    submitted = np.full(n, -1, np.int64)
    last_active_pos = np.full(n, -1, np.int64)
    order_side = np.zeros(n, np.int8)
    order_type = np.full(n, -1, np.int8)
    limit_price = np.zeros(n, np.int64)
    active_qty = np.zeros(n, np.int64)
    best_qty = np.zeros(n, np.int64)
    last_trade = np.full(n, -1, np.int64)
    cancelled = np.zeros(n, np.int64)
    cancel_end = np.full(n, -1, np.int64)
    passive = np.zeros(n, np.bool_)
    ended = np.zeros(n, np.bool_)
    uncertain = np.zeros(n, np.bool_)
    known_book = np.ones(len(kind), np.bool_)
    complete = True
    for i in range(len(kind)):
        known_book[i] = complete
        if kind[i] == 0:
            s = order_slot[i]
            if submitted[s] >= 0:
                raise ValueError('duplicate order key conflict')
            submitted[s] = i
            last_active_pos[s] = i
            remaining[s] = qty[i]
            order_side[s] = side[i]
            order_type[s] = types[i]
            limit_price[s] = price[i]
            if types[i] < 0 or (types[i] == 0 and price[i] <= 0):
                complete = False
        elif kind[i] == 1:
            b, a = bid_slot[i], ask_slot[i]
            if b < 0 or a < 0 or submitted[b] < 0 or submitted[a] < 0:
                complete = False
                for s in (b, a):
                    if s >= 0:
                        uncertain[s] = True
                continue
            if order_side[b] != 1 or order_side[a] != -1:
                raise ValueError('trade side conservation failure')
            candidate = b if submitted[b] > submitted[a] else a
            role_known = last_active_pos[candidate] == i - 1 and not ended[candidate]
            # Initial aggressor identity follows the verified contiguous event sequence.
            r = target[candidate]
            if role_known and r >= 0:
                p = initial_price[r]
                role_known = p > 0 and (order_type[candidate] == 1 or
                    (order_type[candidate] == 0 and
                     (limit_price[candidate] >= p if order_side[candidate] == 1 else limit_price[candidate] <= p)))
            for s in (b, a):
                if qty[i] > remaining[s]:
                    raise ValueError('trade quantity conservation failure')
                remaining[s] -= qty[i]
                if s == candidate and role_known:
                    active_qty[s] += qty[i]
                    if target[s] >= 0 and price[i] == initial_price[target[s]]:
                        best_qty[s] += qty[i]
                    last_trade[s] = ts[i]
                    last_active_pos[s] = i
                elif s != candidate and role_known:
                    passive[s] = True
                    ended[s] = True
                else:
                    uncertain[s] = True
                if remaining[s] == 0:
                    ended[s] = True
            if role_known and remaining[candidate] > 0 and order_type[candidate] == 0:
                opponent = checkpoints[i, 3] if order_side[candidate] == 1 else checkpoints[i, 0]
                # A limit residual is in the book when its price cannot reach any remaining opponent.
                cannot_reach = opponent < 0 or (limit_price[candidate] < opponent
                    if order_side[candidate] == 1 else limit_price[candidate] > opponent)
                if cannot_reach:
                    ended[candidate] = True
        else:
            s = order_slot[i]
            if s < 0 or submitted[s] < 0:
                complete = False
                continue
            if qty[i] > remaining[s]:
                raise ValueError('cancel quantity conservation failure')
            remaining[s] -= qty[i]
            cancelled[s] += qty[i]
            ended[s] = True
            if remaining[s] == 0:
                cancel_end[s] = ts[i]
    E = np.full(n, -1, np.int8)
    excess = np.full(n, -1, np.int8)
    for s in range(n):
        r = target[s]
        if r < 0:
            continue
        d = initial_depth[r]
        if not uncertain[s] and ended[s]:
            E[s] = int(active_qty[s] == d and best_qty[s] == d and d > 0)
        if passive[s] or E[s] == 0:
            excess[s] = 0
        elif E[s] == 1 and last_trade[s] >= 0:
            if cancel_end[s] >= 0:
                excess[s] = int(cancel_end[s] - last_trade[s] <= 100_000_000)
            elif last_trade[s] + 100_000_000 < cutoff:
                excess[s] = 0
    return E, excess, active_qty, known_book


_scan = njit(cache=True, nogil=True)(_execution_scan) if njit else _execution_scan


def prepare_depth_match_kernels():
    """Compile input-only signatures without loading or processing market events."""
    if njit is None:return
    from numba import types
    from .event_prestate_accel import prepare_event_prestate_kernel
    from .depth_match_factors import _adjacent
    prepare_event_prestate_kernel()
    def array(dtype,ndim=1):return types.Array(dtype,ndim,'A',readonly=True)
    b=array(types.int8);i=array(types.int64);f=array(types.float64)
    scan_signature=(b,i,i,i,b,b,i,i,i,i,i,i,array(types.int64,2),types.int64)
    if scan_signature not in _scan.overloads:_scan.compile(scan_signature)
    _scan.disable_compile()
    adjacent_signature=(b,f,i,b,i,i)
    if adjacent_signature not in _adjacent.overloads:_adjacent.compile(adjacent_signature)
    _adjacent.disable_compile()


def _canonical(frame: pd.DataFrame, window_spec=WINDOW) -> CanonicalEventBlock:
    frame = frame.copy().reset_index(drop=True)
    ts = frame.ts.to_numpy(dtype='datetime64[ns]').astype(np.int64)
    day = pd.Timestamp(frame.ts.iloc[0]).date()
    start, end = window_bounds(day, window_spec.evidence_start, window_spec.evidence_end_exclusive)
    evidence = (ts >= start) & (ts < end)
    frame['event_pos'] = np.arange(len(frame), dtype=np.int64)
    frame['formal_view'] = np.where(evidence, 'evidence', 'context')
    kinds = frame.etype.map({'order': 0, 'trade': 1, 'cancel': 2})
    if kinds.isna().any():
        raise ValueError('unknown event kind')
    side = frame.side.map({'B': 1, 'S': -1}).fillna(0).to_numpy(np.int8)
    types = frame.ord_type.map({'L': 0, 'M': 1, 'U': 2}).fillna(-1).to_numpy(np.int8)
    if np.any((kinds.to_numpy() == 0) & (side == 0)):
        raise ValueError('invalid new order side')
    a = CanonicalEventArrays(kinds.to_numpy(np.int8), evidence, frame.seq.to_numpy(np.int64),
        frame.event_pos.to_numpy(np.int64), ts, frame.qty.to_numpy(np.int64), frame.price_tick.to_numpy(np.int64),
        frame.order_id.to_numpy(np.int64), frame.bid_id.to_numpy(np.int64), frame.ask_id.to_numpy(np.int64), side, types)
    return CanonicalEventBlock(frame, np.flatnonzero(~evidence), np.flatnonzero(evidence),
                               np.array([], dtype=np.int64), window_spec, a)


def project_depth_match_events(events: pd.DataFrame, *, compact=True, canonical_ordered=False,
                               submission_evidence=None, replay_options=None, replay_plan=None,
                               order_domain='v6_economic', shared_replay=None,
                               window_start=WINDOW.evidence_start,
                               cutoff=WINDOW.evidence_end_exclusive) -> pd.DataFrame:
    """Project one stock-day; discard forbidden events before inspecting their payload."""
    if events.empty:
        return pd.DataFrame(columns=PROJECT_COLUMNS)
    from .replay_options import DEFAULT_REPLAY_OPTIONS, ReplayOptions
    replay_options = DEFAULT_REPLAY_OPTIONS if replay_options is None else replay_options
    if not isinstance(replay_options, ReplayOptions):
        raise TypeError("replay_options must be ReplayOptions")
    events = events.rename(columns={'evtype': 'etype', 'price_i': 'price_tick'}).copy()
    stamps = pd.to_datetime(events.ts)
    if isinstance(stamps.dtype, pd.DatetimeTZDtype):
        stamps = stamps.dt.tz_convert('Asia/Shanghai').dt.tz_localize(None)
    if stamps.isna().any() or stamps.dt.normalize().nunique() != 1:
        raise ValueError('events must have one valid exchange date')
    _, end = window_bounds(stamps.iloc[0].date(), window_start, cutoff)
    window = WINDOW
    rolling = (window_start, cutoff) != (WINDOW.evidence_start, WINDOW.evidence_end_exclusive)
    if rolling:
        window = replace(WINDOW, evidence_start=window_start, evidence_end_exclusive=cutoff,
                         spec_hash=content_hash([WINDOW.spec_hash, str(window_start), str(cutoff)]))
        if shared_replay is not None or replay_plan is not None:
            raise ValueError('opening replay cannot be supplied for a rolling DM window')
    events['ts'] = stamps
    events = events.loc[stamps.to_numpy(dtype='datetime64[ns]').astype(np.int64) < end].copy()
    if events.empty:
        return pd.DataFrame(columns=PROJECT_COLUMNS)
    if events.code.nunique() != 1:
        raise ValueError('one stock required')
    from .sse_reconstruction import is_sse_frame, reconstruct_sse_orders, depth_projection
    replay_options = replay_options.resolve(is_sse=is_sse_frame(events))
    if is_sse_frame(events):
        if replay_options.fix_a or replay_plan is not None:
            raise ValueError("SZSE replay options require native SZSE events")
        replay = reconstruct_sse_orders(events, window_spec=window, submissions=submission_evidence,
                                        replay_options=replay_options)
        return depth_projection(replay)
    if order_domain not in ('v6_economic', 'historical_all_submissions'):
        raise ValueError('unknown DM order domain')
    plan_builds = 0
    if events.duplicated(['channel_no','seq']).any():
        events=events.drop_duplicates()
    if canonical_ordered:
        channel_values=events.channel_no.to_numpy(np.int64);seq_values=events.seq.to_numpy(np.int64)
        if np.any(channel_values[1:]<channel_values[:-1]) or np.any((channel_values[1:]==channel_values[:-1])&(seq_values[1:]<seq_values[:-1])):
            raise ValueError('canonical input is not ordered')
    else:
        events=events.sort_values(['channel_no','seq'],kind='stable')
    if events.duplicated(['channel_no', 'seq']).any():
        raise ValueError('event sequence conflict')
    orders = events.loc[events.etype.eq('order')]
    if orders.duplicated(['channel_no', 'order_id']).any():
        raise ValueError('duplicate order key conflict')
    for col in ('qty', 'seq', 'channel_no', 'order_id', 'bid_id', 'ask_id', 'price_tick'):
        values = pd.to_numeric(events[col], errors='raise')
        if values.isna().any() or (values != values.astype(np.int64)).any():
            raise ValueError(f'invalid integer {col}')
        events[col] = values.astype(np.int64)
    if (events.qty <= 0).any() or (orders.order_id <= 0).any():
        raise ValueError('invalid quantity/order key')
    parts = []
    replay_calls, shared_reuses = 0, 0
    multiple_channels = events.channel_no.nunique() > 1
    if multiple_channels and replay_plan is not None:
        raise ValueError('a stock replay plan belongs to one channel')
    for channel, frame in events.groupby('channel_no', sort=False):
        channel_plan = replay_plan
        if order_domain == 'v6_economic' and channel_plan is None:
            if shared_replay is not None and not multiple_channels:
                channel_plan = shared_replay.plan_for(frame, replay_options)
            if channel_plan is None:
                from .szse_replay import ReplayPlan
                from snapshot.replay.visible import OBSERVABLE_IMMEDIATE_RESIDUAL, LIMIT_TERMINAL_CLOSURE
                channel_plan = ReplayPlan.from_events(frame, cutoff=pd.Timestamp(end, unit='ns'),
                    cancel_classification=OBSERVABLE_IMMEDIATE_RESIDUAL,
                    terminal_closure=LIMIT_TERMINAL_CLOSURE)
                plan_builds += 1
        block = _canonical(frame, window)
        a = block.event_arrays
        if np.any(a.ts_ns[1:] < a.ts_ns[:-1]):
            raise ValueError('event time reverses reliable sequence')
        if not np.any(a.evidence & (a.kind == 0)):
            continue
        windows = split_event_windows(block)
        replay = (shared_replay.replay_for(block, replay_options)
            if compact and shared_replay is not None and channel_plan is shared_replay.plan else None)
        if replay is None:
            replay_calls += 1
            replay = build_event_prestate_with_depth_accelerated(windows, top_n=2,
                event_prestate_columns=PRE_COLUMNS, emitted_event_legs=('order',), include_future=False,
                numeric_order_prestate=compact,
                replay_options=replay_options, replay_plan=channel_plan)
        else:
            shared_reuses += 1
        if replay is None:
            raise ValueError('cannot establish legal numeric book')
        pre, checkpoints = replay
        ids = np.sort(a.order_id[a.kind == 0])
        def slots(values):
            indices = np.searchsorted(ids, values)
            valid = (indices < len(ids)) & (ids[np.minimum(indices, len(ids)-1)] == values)
            return np.where(valid, indices, -1).astype(np.int64)
        action_ids=pre.order_ids if compact else pre.action_order_id.to_numpy(np.int64)
        sequence=pre.seq if compact else pre.seq.to_numpy(np.int64)
        pos = pre.event_pos if compact else pre.event_pos.to_numpy(np.int64)
        n=len(pos)
        targets = np.full(len(ids), -1, np.int64)
        order_indices = slots(action_ids)
        targets[order_indices] = np.arange(n)
        side = a.side[pos]
        if compact:
            p1=np.where(side==1,pre.ask_prices[:,0],pre.bid_prices[:,0])
            p2=np.where(side==1,pre.ask_prices[:,1],pre.bid_prices[:,1])
            D1=np.where(side==1,pre.ask_qty[:,0],pre.bid_qty[:,0])
            D2=np.where(side==1,pre.ask_qty[:,1],pre.bid_qty[:,1])
            bid=pre.best_bid;ask=pre.best_ask
            two_sided=(bid!=np.iinfo(np.int64).min)&(ask!=np.iinfo(np.int64).min)
        else:
            D1=np.zeros(n,np.int64);D2=D1.copy();p1=D1.copy();p2=D1.copy()
            for j,row in enumerate(pre.itertuples(index=False)):
                ps=row.ask_prices_topn_pre if side[j]==1 else row.bid_prices_topn_pre
                qs=row.ask_qty_topn_pre if side[j]==1 else row.bid_qty_topn_pre
                if len(ps):p1[j],D1[j]=ps[0],qs[0]
                if len(ps)>1:p2[j],D2[j]=ps[1],qs[1]
            bid=pre.best_bid_tick_pre.to_numpy(np.float64,na_value=np.nan)
            ask=pre.best_ask_tick_pre.to_numpy(np.float64,na_value=np.nan)
            two_sided=np.isfinite(bid)&np.isfinite(ask)
        E, excess, active_qty, known_book = _scan(a.kind, a.ts_ns, a.qty, a.price_tick, a.side,
            a.ord_type, slots(a.order_id), slots(a.bid_id), slots(a.ask_id), targets, D1, p1,
            checkpoints.values, end)
        valid = known_book[pos] & (~two_sided | (bid < ask))
        if multiple_channels:
            valid[:] = False
        types, prices = a.ord_type[pos], a.price_tick[pos]
        A = np.full(n, -1, np.int8)
        limits = valid & (types == 0) & (prices > 0) & (D1 > 0)
        A[limits] = np.where(side[limits] == 1, prices[limits] >= p1[limits], prices[limits] <= p1[limits])
        A[valid & (types == 1) & (D1 > 0)] = 1
        A[valid & (types == 2)] = 0
        A[valid & (D1 == 0) & ((types == 1) | ((types == 0) & (prices > 0)))] = 0
        R2 = np.full(n, -1, np.int8)
        reach = limits & (p2 > 0) & (D2 > 0)
        R2[reach] = np.where(side[reach] == 1, prices[reach] >= p2[reach], prices[reach] <= p2[reach])
        B1 = np.where((A >= 0) & (R2 >= 0), ((A == 1) & (R2 == 0)).astype(np.int8), -1).astype(np.int8)
        lag = np.searchsorted(a.ts_ns, a.ts_ns[pos] - 1_000_000_000, side='left') - 1
        clamped = np.maximum(lag, 0)
        cp = checkpoints.values[clamped]
        lag_two_sided=(cp[:,0]>0)&(cp[:,3]>0)
        lag_ok = (lag >= 0) & known_book[clamped] & (~lag_two_sided | (cp[:,3]>cp[:,0]))
        lag_ok &= valid
        key_prefix = f'{pd.Timestamp(frame.ts.iloc[0]).date()}:{frame.code.iloc[0]}:{channel}'
        result = pd.DataFrame(dict(
            order_key=[f'{key_prefix}:{i}' for i in action_ids],
            channel_no=channel, seq=sequence, submit_ns=a.ts_ns[pos], side=side, Q=a.qty[pos],
            D1=D1, D2=D2, p1=p1, p2=p2, A=A, R2=R2, B1=B1, E=E[order_indices],
            excess_cancel=excess[order_indices], active_qty=active_qty[order_indices],
            lag_D1=np.where(side == 1, cp[:, 4], cp[:, 1]),
            lag_p1=np.where(side == 1, cp[:, 3], cp[:, 0]), lag_observable=lag_ok,
            state_reason=np.where(multiple_channels, 'cross_channel_order_unknown',
                         np.where(~valid, 'book_unknown', np.where(types < 0, 'order_type_unknown',
                         np.where((types==0)&(prices<=0),'invalid_limit_price','observed'))))))
        if order_domain == 'v6_economic' and len(result):
            eligible = {oid for oid, row in channel_plan.classifications.items()
                        if row.initial_quantity > 0 or row.has_visible_add}
            result = result.loc[pd.Index(action_ids).isin(eligible)]
        parts.append(result)
    result = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=PROJECT_COLUMNS)
    result.attrs['order_domain'] = order_domain
    if replay_options.enabled:
        result.attrs["replay_options"] = replay_options.metadata()
    result.attrs.update(native_book_replays=replay_calls, shared_replay_reuses=shared_reuses,
        replay_plan_builds=plan_builds)
    return result
