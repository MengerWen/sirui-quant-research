"""Optional compiled fast path for the numeric event-prestate replay.

The public replay remains available without Numba.  When Numba is installed,
this module moves the per-event order-book/FIFO loop into one compiled call and
materialises the exact ``event_prestate_v1`` pandas schema afterwards.
Unsupported or anomalous inputs return ``None`` so the established Python
state machine remains the fail-closed fallback.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
from .replay_options import DEFAULT_REPLAY_OPTIONS, ReplayOptions, attach_replay_metadata

if TYPE_CHECKING:
    from .event_windows import CanonicalEventBlock, EventWindows

try:  # Optional on developer machines; present in the formal server runtime.
    from numba import njit
except ImportError:  # pragma: no cover - exercised by the no-Numba test env.
    njit = None


NUMBA_EVENT_PRESTATE_AVAILABLE = njit is not None
_NA_INT = np.iinfo(np.int64).min
_TOPN_LIST_COLUMNS = frozenset(('bid_prices_topn_pre', 'bid_qty_topn_pre',
    'ask_prices_topn_pre', 'ask_qty_topn_pre'))


def prepare_event_prestate_kernel() -> None:
    """Compile the input-only replay signature for inheritance by fork workers.

    This belongs inside business startup. No event replay or support collection
    is performed, and the normal optional-Numba fallback remains available.
    """
    if njit is None:
        return
    from numba import types

    def array(dtype):
        return types.Array(dtype, 1, "A", readonly=True)

    signature = (
        (array(types.int8), array(types.boolean), array(types.boolean))
        + (array(types.int64),) * 8
        + (array(types.int8),) * 2
        + (array(types.int64),) * 2
        + (types.int64,) * 4
        + (types.boolean,)
        + (array(types.boolean), array(types.int64), array(types.int64), types.boolean, types.boolean)
    )
    if signature not in _compiled_replay.overloads:
        _compiled_replay.compile(signature)
    # All replay inputs are read-only numerically; accept contiguous and
    # strided views through this signature instead of specializing per worker.
    _compiled_replay.disable_compile()
    native_signature=(array(types.int8),)+(array(types.int64),)*7+(array(types.int8),
        array(types.int64),array(types.int64),array(types.boolean),types.int64,types.boolean)
    if native_signature not in _compiled_sse_order_ledger.overloads:
        _compiled_sse_order_ledger.compile(native_signature)
    _compiled_sse_order_ledger.disable_compile()

# Scalar output matrix columns.
(
    _BEST_BID,
    _BEST_ASK,
    _BEST_BID_QTY,
    _BEST_ASK_QTY,
    _BID_TOP_QTY,
    _ASK_TOP_QTY,
    _BID_TOTAL_QTY,
    _ASK_TOTAL_QTY,
    _SPREAD,
    _SAME_BEST_QTY,
    _OPP_BEST_QTY,
    _SAME_TOP_QTY,
    _OPP_TOP_QTY,
    _LEVEL_QTY,
    _QTY_AHEAD,
    _LAST_DIRECTION,
    _LAST_QTY,
    _RECENT_COUNT,
    _RECENT_QTY,
    _PRE_COMPLETE,
    _REF_COMPLETE,
    _AMOUNT_REF,
    _AMOUNT_REASON,
    _COUNT_ELIGIBLE,
    _QTY_ELIGIBLE,
    _AMOUNT_ELIGIBLE,
) = range(26)

_AMOUNT_REASONS = (
    "not_applicable",
    "unsupported_ord_type",
    "invalid_limit_price",
    "submit_price",
    "opponent_bbo",
    "missing_opponent_bbo",
    "same_side_bbo",
    "missing_same_side_bbo",
)

# Fused geometry scalar matrix columns.
(
    _GEOM_SUBMIT_SEQ,
    _GEOM_SUBMIT_TS_NS,
    _GEOM_SIDE,
    _GEOM_ORD_TYPE,
    _GEOM_SUBMIT_PRICE,
    _GEOM_SUBMIT_QTY,
    _GEOM_PRE_BID,
    _GEOM_PRE_ASK,
    _GEOM_OPPONENT_DEPTH,
    _GEOM_TRADE_COUNT,
    _GEOM_TOTAL_TRADE_QTY,
    _GEOM_BEST_TRADE_QTY,
) = range(12)

# Fused geometry flag matrix columns.
(
    _GEOM_TARGET,
    _GEOM_ACTIVE,
    _GEOM_PRE_COMPLETE,
    _GEOM_LIFECYCLE_OBSERVABLE,
    _GEOM_PENETRATED,
    _GEOM_VALID,
) = range(6)


@dataclass(frozen=True)
class CompactDepthCheckpoints:
    """Post-event BBO and second-price state aligned to canonical events."""

    ts_ns: np.ndarray
    seq: np.ndarray
    values: np.ndarray


@dataclass(frozen=True)
class FusedExecutionGeometry:
    """Per-order geometry state produced by the shared event replay."""

    order_ids: np.ndarray
    scalar: np.ndarray
    flags: np.ndarray


@dataclass(frozen=True)
class NumericOrderPrestate:
    """Order-only top-depth arrays aligned to the shared replay's evidence rows."""

    event_pos: np.ndarray
    order_ids: np.ndarray
    seq: np.ndarray
    bid_prices: np.ndarray
    ask_prices: np.ndarray
    bid_qty: np.ndarray
    ask_qty: np.ndarray
    best_bid: np.ndarray
    best_ask: np.ndarray


def acceleration_available() -> bool:
    return bool(NUMBA_EVENT_PRESTATE_AVAILABLE)


SSE_ORDER_PROJECTION_COLUMNS=('first_pos','add_pos','observed_qty','remaining','episode_end_seq',
    'execution_exhausted','initial_qty','last_initial_pos','initial_extreme',
    'first_window_initial_pos','window_extreme','last_window_initial_pos')


def scan_sse_order_ledger(events,*,window_start,close_initial,capture_book_state=False,
                          capture_prestate_order_slots=False, capture_public_aggressiveness=False):
    """严格原生账本的数组入口；不满足值域或资格时交回源状态机。"""
    from .formal_sse_order_ledger_native import order_ledger_build, scan_order_ledger
    native = order_ledger_build()
    if capture_public_aggressiveness and native is None:
        raise RuntimeError('public aggressiveness requires the native SSE order ledger')
    if native is None and (njit is None or capture_book_state):
        return None
    kinds=events.etype.map({'order':0,'trade':1,'cancel':2})
    side=events.side.map({'B':1,'S':-1,'':0,'N':0})
    if kinds.isna().any() or side.loc[events.etype.isin(('order','trade'))].isna().any():
        return None
    kind=kinds.to_numpy(np.int8)
    sides=side.fillna(0).to_numpy(np.int8)
    qty=events.qty.to_numpy(np.int64)
    price=events.price_tick.to_numpy(np.int64)
    owner=events.order_id.to_numpy(np.int64)
    bid=events.bid_id.to_numpy(np.int64)
    ask=events.ask_id.to_numpy(np.int64)
    if (np.any(qty<=0) or qty.max()>np.iinfo(np.int64).max//(2*len(qty))
            or np.any(owner[kind==0]<=0) or np.any((bid[kind==1]<=0)|(ask[kind==1]<=0))
            or np.any(price[kind!=2]<=0) or np.any(sides[kind==0]==0)):
        return None
    ids=np.unique(np.concatenate((owner[owner>0],bid[bid>0],ask[ask>0])))
    prices=np.unique(price[price>0])
    if not len(ids) or not len(prices):
        return None
    seconds=events.ts.dt.hour*3600+events.ts.dt.minute*60+events.ts.dt.second
    continuous=(((seconds>=34200)&(seconds<=41400))|((seconds>=46800)&(seconds<53820))).to_numpy(bool)
    sequence = events.seq.to_numpy(np.int64)
    order_slots = (_slots(ids,owner),_slots(ids,bid),_slots(ids,ask))
    arguments = (kind,
        sequence,events.ts.to_numpy('datetime64[ns]').view(np.int64),qty,price,
        *order_slots,sides,ids,prices,continuous,
        int(pd.Timestamp(window_start).value),bool(close_initial))
    checkpoints = np.empty((len(kind), 8), dtype=np.int64) if capture_book_state else None
    # Mixed missing and present episode endpoints in the public facts may use float64.
    excess = np.empty(len(ids), dtype=np.int8) if capture_book_state and sequence.max() <= 2**53 else None
    aggressiveness = np.empty((len(ids), 8), dtype=np.int64) if capture_public_aggressiveness else None
    if native is None:
        data,order_sides,initial_legs,pending,valid=_compiled_sse_order_ledger(*arguments)
    else:
        kernel = native[0].aggressiveness if capture_public_aggressiveness else native[0]
        data,order_sides,initial_legs,pending,valid=scan_order_ledger(kernel,*arguments,
            checkpoints=checkpoints,public_excess_cancel=excess,aggressiveness=aggressiveness)
    if not valid:
        return None
    born=np.flatnonzero(data[:,0]>=0)
    born=born[np.argsort(data[born,0],kind='stable')]
    prestate_slots = None
    if capture_prestate_order_slots:
        submitted = data[:,1] >= 0
        if submitted.any():
            # The ledger also contains execution-born orders. The book uses the sorted native adds only.
            selected = np.append(submitted, False)
            slots = np.cumsum(selected, dtype=np.int64) - 1
            slots[~selected] = -1
            prestate_slots = (ids[submitted], *(slots[axis] for axis in order_slots))
    projection = (ids[born],order_sides[born],data[born],initial_legs,
            int(ids[pending]) if pending>=0 else None,checkpoints,None if excess is None else excess[born],
            prestate_slots)
    return projection if aggressiveness is None else (*projection, aggressiveness[born])


def _sse_order_ledger(kind,seq,ts,quantity,event_price,owner,bid,ask,side,ids,prices,continuous,
        window_start,close_initial):
    n,m=len(ids),len(prices)
    data=np.zeros((n,12),dtype=np.int64)
    for column in (0,1,4,5,7,9,11):
        data[:,column]=-1
    order_side=np.zeros(n,dtype=np.int8)
    initial_legs=np.zeros(len(kind),dtype=np.int8)
    traded=np.zeros(n,dtype=np.int64)
    cancelled=np.zeros(n,dtype=np.int64)
    coordinates=np.full(n,-1,dtype=np.int64)
    following=np.full(n,-1,dtype=np.int64)
    heads=np.full((2,m),-1,dtype=np.int64)
    tails=np.full((2,m),-1,dtype=np.int64)
    depth=np.zeros((2,m),dtype=np.int64)
    best_bid,best_ask,pending=-1,m,-1
    for pos in range(len(kind)):
        active=-1
        if kind[pos]==1:
            a,b=bid[pos],ask[pos]
            if a==b:
                return data,order_side,initial_legs,pending,False
            directed=continuous[pos] and side[pos]!=0
            if directed:
                active=a if side[pos]==1 else b
            for leg in range(2):
                slot=a if leg==0 else b
                expected=1 if leg==0 else -1
                if slot==active:
                    if data[slot,1]>=0:
                        return data,order_side,initial_legs,pending,False
                    continue
                coordinate=coordinates[slot]
                if (data[slot,1]<0 or order_side[slot]!=expected or quantity[pos]>data[slot,3]):
                    return data,order_side,initial_legs,pending,False
                if directed:
                    level_best=best_bid if leg==0 else best_ask
                    if coordinate!=level_best or prices[coordinate]!=event_price[pos] or data[slot,3]<=0:
                        return data,order_side,initial_legs,pending,False
                    head=heads[leg,coordinate]
                    while head>=0 and data[head,3]==0:
                        head=following[head]
                    heads[leg,coordinate]=head
                    if head!=slot:
                        return data,order_side,initial_legs,pending,False
                elif ((leg==0 and prices[coordinate]<event_price[pos])
                        or (leg==1 and prices[coordinate]>event_price[pos])):
                    return data,order_side,initial_legs,pending,False
        if pending>=0 and not ((kind[pos]==1 and active==pending) or (kind[pos]==0 and owner[pos]==pending)):
            data[pending,4]=seq[pos]
            pending=-1
        if kind[pos]==0:
            slot=owner[pos]
            known=data[slot,0]>=0
            if (data[slot,1]>=0 or (known and (order_side[slot]!=side[pos] or data[slot,4]>=0))
                    or (known and data[slot,5]==0)):
                return data,order_side,initial_legs,pending,False
            if not known:
                data[slot,0]=pos
                order_side[slot]=side[pos]
            data[slot,1]=pos
            data[slot,2]+=quantity[pos]
            data[slot,3]=quantity[pos]
            data[slot,4]=seq[pos]
            coordinate=np.searchsorted(prices,event_price[pos])
            coordinates[slot]=coordinate
            lane=0 if side[pos]==1 else 1
            tail=tails[lane,coordinate]
            if heads[lane,coordinate]<0:
                heads[lane,coordinate]=slot
            elif tail>=0:
                following[tail]=slot
            tails[lane,coordinate]=slot
            depth[lane,coordinate]+=quantity[pos]
            if lane==0 and coordinate>best_bid:
                best_bid=coordinate
            if lane==1 and coordinate<best_ask:
                best_ask=coordinate
            pending=-1
        elif kind[pos]==1:
            if active>=0:
                if data[active,0]<0:
                    data[active,0]=pos
                    order_side[active]=side[pos]
                elif order_side[active]!=side[pos] or data[active,4]>=0:
                    return data,order_side,initial_legs,pending,False
                data[active,2]+=quantity[pos]
                data[active,6]+=quantity[pos]
                data[active,7]=pos
                extreme=data[active,8]
                data[active,8]=event_price[pos] if extreme==0 else (
                    max(extreme,event_price[pos]) if side[pos]==1 else min(extreme,event_price[pos]))
                if ts[pos]>=window_start:
                    if data[active,9]<0:
                        data[active,9]=pos
                    extreme=data[active,10]
                    data[active,10]=event_price[pos] if extreme==0 else (
                        max(extreme,event_price[pos]) if side[pos]==1 else min(extreme,event_price[pos]))
                    data[active,11]=pos
                initial_legs[pos]=side[pos]
                pending=active
            for leg in range(2):
                slot=bid[pos] if leg==0 else ask[pos]
                if slot!=active:
                    data[slot,3]-=quantity[pos]
                    depth[leg,coordinates[slot]]-=quantity[pos]
                traded[slot]+=quantity[pos]
            if active>=0:
                lane=1 if side[pos]==1 else 0
                coordinate=np.searchsorted(prices,event_price[pos])
                data[active,5]=int(depth[lane,coordinate]==0)
        else:
            slot=owner[pos]
            if (slot<0 or data[slot,1]<0 or quantity[pos]>data[slot,3]
                    or (side[pos]!=0 and side[pos]!=order_side[slot])):
                return data,order_side,initial_legs,pending,False
            data[slot,3]-=quantity[pos]
            lane=0 if order_side[slot]==1 else 1
            depth[lane,coordinates[slot]]-=quantity[pos]
            cancelled[slot]+=quantity[pos]
        while best_bid>=0 and depth[0,best_bid]==0:
            best_bid-=1
        while best_ask<m and depth[1,best_ask]==0:
            best_ask+=1
    proof=pending if close_initial else -1
    if pending>=0 and close_initial:
        data[pending,4]=seq[-1]
    for slot in range(n):
        if data[slot,2]!=traded[slot]+cancelled[slot]+data[slot,3]:
            return data,order_side,initial_legs,proof,False
    return data,order_side,initial_legs,proof,True


_compiled_sse_order_ledger=njit(cache=True,nogil=True)(_sse_order_ledger) if njit else _sse_order_ledger


def build_certified_sse_prestate(block: CanonicalEventBlock, reconstruction, *, top_n=5, trade_lookback_ms=1000,
                               projected_columns=None, capture_post=True,emitted_event_legs=None,
                               post_projected_columns=None, order_slots=None):
    """在原生状态机已认证的沪市流上复用公共盘口数值内核。"""
    if not NUMBA_EVENT_PRESTATE_AVAILABLE:
        return None
    if int(top_n) <= 0 or int(trade_lookback_ms) <= 0:
        raise ValueError('top_n and trade_lookback_ms must be positive')
    from .sse_reconstruction import SSEReconstruction
    from .event_prestate import EVENT_PRESTATE_COLUMNS, TOPN_BOUNDARY_COLUMNS, _PostStateFrame
    from .replay_options import ReplayOptions, NATIVE_SSE_CUTOFF_REPLAY
    if not isinstance(reconstruction, SSEReconstruction) or reconstruction.replay_version != NATIVE_SSE_CUTOFF_REPLAY:
        raise ValueError('numeric SSE prestate requires certified cutoff reconstruction')
    events = block.frame.iloc[block.replay_positions] if len(block.future_positions) else block.frame
    identity = ('seq', 'ts', 'code', 'channel_no', 'etype', 'order_id', 'bid_id', 'ask_id',
                'side', 'ord_type', 'price_tick', 'qty')
    if any(not np.array_equal(events[name].to_numpy(), reconstruction.events[name].to_numpy())
           for name in identity):
        raise ValueError('numeric SSE prestate differs from certified source')
    prepared = _prepare_inputs(block, events, order_slots=order_slots)
    if prepared is None:
        return None
    kind, evidence, seq, event_pos, ts_ns, qty, price, owner, bid, ask, side, ord_type, ids, prices = prepared
    if np.any(ord_type[kind == 0] != 0):
        return None
    columns = tuple(dict.fromkeys((*(EVENT_PRESTATE_COLUMNS if projected_columns is None else projected_columns),
        'trade_price_tick', 'trade_direction')))
    post_columns = (EVENT_PRESTATE_COLUMNS if projected_columns is None else
        tuple(name for name in columns if name not in ('trade_price_tick','trade_direction')))
    if post_projected_columns is not None:
        post_columns=tuple(post_projected_columns)
    needs_top_n = capture_post or bool(set(columns) & (_TOPN_LIST_COLUMNS | {
        'bid_depth_topn_pre','ask_depth_topn_pre','same_depth_topn_pre',
        'opponent_depth_topn_pre','book_imbalance_pre',*TOPN_BOUNDARY_COLUMNS}))
    compact_topn = not bool((set(columns) | (set(post_columns) if capture_post else set())) & _TOPN_LIST_COLUMNS)
    numeric_top_n = (-int(top_n) if compact_topn else int(top_n)) if needs_top_n else 0
    leg_bits={'order':1,'trade_bid':2,'cancel':4,'trade_ask':8}
    emitted=set(leg_bits if emitted_event_legs is None else emitted_event_legs)
    if emitted-set(leg_bits):
        raise ValueError('unknown SSE event prestate leg')
    emit_mask=sum(leg_bits[name] for name in emitted)
    capture_fifo = 'qty_ahead_pre' in columns
    native = None
    if capture_fifo and reconstruction._numeric_order_projection is not None:
        from .formal_sse_order_ledger_native import order_ledger_build
        native = order_ledger_build()
    output = _compiled_replay(kind, evidence, np.ones(len(kind), dtype=np.bool_),
        seq, event_pos, ts_ns, qty, price, owner, bid, ask, side, ord_type, ids, prices,
        numeric_top_n, int(trade_lookback_ms)*1_000_000, emit_mask, 0, False,
        np.zeros(len(ids), dtype=np.bool_), np.full(len(kind), -1, dtype=np.int64),
        np.zeros(len(ids), dtype=np.int64), capture_fifo and native is None, bool(capture_post))
    source, legs, actions = output[:3]
    if native is not None:
        from .formal_sse_order_ledger_native import fifo_prestate
        ahead = fifo_prestate(native[3], len(ids), kind, side, qty, price, owner, bid, ask, source, legs)
        output[6][:, _QTY_AHEAD] = ahead
        if capture_post and 'qty_ahead_pre' in post_columns:
            output[14][:, _QTY_AHEAD] = ahead
    # 沪市方向由成交消息给出；引用资格逐腿判断，不要求主动方先有 A。
    trades = np.flatnonzero((kind == 1) & evidence)
    prior = np.searchsorted(event_pos[trades], event_pos[source], side='left')-1
    directions = np.zeros(len(source), dtype=np.int64)
    valid = prior >= 0
    directions[valid] = side[trades[prior[valid]]]
    adds = np.flatnonzero(kind == 0)
    add_positions = np.full(len(ids), len(events), dtype=np.int64)
    add_positions[owner[adds]] = adds
    slots = _slots(ids, actions)
    references = np.zeros(len(source), dtype=np.bool_)
    known = slots >= 0
    references[known] = add_positions[slots[known]] < source[known]
    references[legs == 0] = True
    for matrix in ((output[6], output[14]) if capture_post else (output[6],)):
        matrix[:, _LAST_DIRECTION] = directions
        matrix[:, _REF_COMPLETE] = references
    result = _materialize(block, events, output, top_n=top_n,
        trade_lookback_ms=trade_lookback_ms, columns=columns)
    if capture_post:
        post = _materialize_post_state(block, events, output, top_n=top_n,
            trade_lookback_ms=trade_lookback_ms, columns=post_columns)
        result.attrs['szse_post_state_frame'] = _PostStateFrame(post)
    options = ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY, True)
    attach_replay_metadata(result, options, accelerated=True)
    result.attrs.update(order_event_semantics='native_resting_add', original_submissions_established=False,
        legal_unrested_trade_legs=(reconstruction._legal_unrested_trade_legs
            if reconstruction._legal_unrested_trade_legs is not None else
            sum(len(order.initial_trades) for order in reconstruction.orders.values())))
    return result


def build_event_prestate_accelerated(
    windows: EventWindows,
    events: pd.DataFrame,
    *,
    top_n: int,
    trade_lookback_ms: int,
    event_prestate_columns: tuple[str, ...],
    emitted_event_legs: tuple[str, ...] = (
        "order",
        "trade_bid",
        "trade_ask",
        "cancel",
    ),
    _column_hashes: dict | None = None,
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS,
    replay_plan: object | None = None,
    capture_post: bool = False,
    defer_post: bool = False,
) -> pd.DataFrame | None:
    """Return an exact accelerated prestate, or ``None`` for safe fallback."""

    if replay_options.execution_prices:
        event_prestate_columns = tuple(dict.fromkeys((*event_prestate_columns, 'trade_price_tick', 'trade_direction')))
    if not NUMBA_EVENT_PRESTATE_AVAILABLE or events.empty:
        return None
    from .sse_reconstruction import is_sse_frame
    if is_sse_frame(events):
        return None
    replay_options = replay_options.resolve(is_sse=False)
    prepared = _prepare_inputs(windows.canonical_block, events)
    if prepared is None:
        return None
    (
        kind,
        evidence,
        seq,
        event_pos,
        ts_ns,
        qty,
        price_tick,
        order_slot,
        bid_slot,
        ask_slot,
        side,
        ord_type,
        order_ids,
        prices,
    ) = prepared
    from .replay_options import evidence_cutoff
    deferred, release_slot, release_price, prices = _prepare_episodes(
        events, order_ids, prices, replay_options, replay_plan, cutoff=evidence_cutoff(windows, events))
    capture_post = bool(capture_post or replay_options.post_event_hold)
    legs = set(emitted_event_legs)
    emit_mask = (
        (1 if "order" in legs else 0)
        | (2 if "trade_bid" in legs else 0)
        | (4 if "cancel" in legs else 0)
        | (8 if "trade_ask" in legs else 0)
    )
    needs_top_n = (capture_post and not defer_post) or bool(
        set(event_prestate_columns)
        & {
            "bid_prices_topn_pre",
            "bid_qty_topn_pre",
            "ask_prices_topn_pre",
            "ask_qty_topn_pre",
            "bid_topn_count_pre",
            "ask_topn_count_pre",
            "bid_topn_boundary_pre",
            "ask_topn_boundary_pre",
            "bid_depth_topn_pre",
            "ask_depth_topn_pre",
            "same_depth_topn_pre",
            "opponent_depth_topn_pre",
            "book_imbalance_pre",
        }
    )
    # 负TopN只选择标量缓冲；扫描档数和公开元数据仍使用正的TopN。
    from .formal_shared_depth_replay import depth_capture_requested, remember_depth_replay
    capture_depth = depth_capture_requested(windows, events, replay_options, top_n=top_n,
        trade_lookback_ms=trade_lookback_ms)
    needs_top_n = needs_top_n or capture_depth
    compact_topn = needs_top_n and not capture_depth and not bool(set(event_prestate_columns) & _TOPN_LIST_COLUMNS)
    replay_inputs = (
        kind,
        evidence,
        np.ones(len(kind), dtype=np.bool_),
        seq,
        event_pos,
        ts_ns,
        qty,
        price_tick,
        order_slot,
        bid_slot,
        ask_slot,
        side,
        ord_type,
        order_ids,
        prices,
        (-int(top_n) if compact_topn else int(top_n)) if needs_top_n else 0,
        int(trade_lookback_ms) * 1_000_000,
        emit_mask,
        capture_depth,
        False,
        deferred, release_slot, release_price,
        bool((capture_post and not defer_post) or 'qty_ahead_pre' in event_prestate_columns),
        bool(capture_post and not defer_post),
    )
    output = _compiled_replay(*replay_inputs)
    if capture_depth:
        order_rows = np.flatnonzero(output[1] == 0)
        selected = events.iloc[output[0][order_rows]]
        prestate = NumericOrderPrestate(event_pos=selected.event_pos.to_numpy(np.int64),
            order_ids=output[2][order_rows], seq=selected.seq.to_numpy(np.int64),
            bid_prices=output[8][order_rows, :2], bid_qty=output[9][order_rows, :2],
            ask_prices=output[10][order_rows, :2], ask_qty=output[11][order_rows, :2],
            best_bid=output[6][order_rows, _BEST_BID], best_ask=output[6][order_rows, _BEST_ASK])
        remember_depth_replay(events, replay_options, replay_plan, prestate,
            CompactDepthCheckpoints(ts_ns=ts_ns, seq=seq, values=output[-1]))
    result = _materialize(
        windows,
        events,
        output,
        top_n=int(top_n),
        trade_lookback_ms=int(trade_lookback_ms),
        columns=event_prestate_columns,
        _column_hashes=_column_hashes,
    )
    if capture_post and defer_post:
        from .event_prestate import _PostStateFrame
        result.attrs['szse_post_state_frame'] = _PostStateFrame.deferred(
            _replay_post_state, windows, events, replay_inputs, top_n=int(top_n),
            trade_lookback_ms=int(trade_lookback_ms), projection_factory=_replay_post_state)
    else:
        _attach_post_state(result, windows, events, output, top_n=int(top_n),
            trade_lookback_ms=int(trade_lookback_ms), columns=event_prestate_columns,
            replay_inputs=replay_inputs if compact_topn else None)
    projected = attach_replay_metadata(result, replay_options, accelerated=True, plan=replay_plan)
    if _column_hashes is not None and projected is not result:
        positions = result.index.get_indexer(projected.index)
        if np.any(positions < 0):
            raise ValueError('observable prestate projection lost source row identities')
        for name, hashes in tuple(_column_hashes.items()):
            if name == 'qty':
                del _column_hashes[name]
            else:
                selected = hashes[positions]
                selected.setflags(write=False)
                _column_hashes[name] = selected
    return projected


def build_event_prestate_with_depth_accelerated(
    windows: EventWindows,
    *,
    top_n: int,
    trade_lookback_ms: int = 1000,
    event_prestate_columns: tuple[str, ...],
    emitted_event_legs: tuple[str, ...] = ("order",),
    emit_execution_geometry: bool = False,
    include_future: bool = True,
    numeric_order_prestate: bool = False,
    checkpoint_top_n: int = 0,
    checkpoint_level_counts: bool = False,
    replay_options: ReplayOptions = DEFAULT_REPLAY_OPTIONS,
    replay_plan: object | None = None,
    capture_post: bool = False,
) -> tuple[pd.DataFrame, CompactDepthCheckpoints] | tuple[
    pd.DataFrame, CompactDepthCheckpoints, FusedExecutionGeometry
] | None:
    """Build evidence prestate and full causal checkpoints in one replay."""

    if replay_options.execution_prices and event_prestate_columns:
        event_prestate_columns = tuple(dict.fromkeys((*event_prestate_columns, 'trade_price_tick', 'trade_direction')))
    if checkpoint_top_n not in (0, 5):
        raise ValueError('checkpoint_top_n must be 0 or 5')
    if checkpoint_level_counts and checkpoint_top_n != 5:
        raise ValueError('level counts require five-level checkpoints')

    block = windows.canonical_block
    if (
        not NUMBA_EVENT_PRESTATE_AVAILABLE
        or block is None
        or block.frame.empty
    ):
        return None
    events = block.frame if include_future else block.frame.iloc[block.replay_positions]
    from .sse_reconstruction import is_sse_frame
    if is_sse_frame(events):
        return None
    replay_options = replay_options.resolve(is_sse=False)
    prepared = _prepare_inputs(block, events, include_future=include_future)
    if prepared is None:
        return None
    (
        kind,
        evidence,
        seq,
        event_pos,
        ts_ns,
        qty,
        price_tick,
        order_slot,
        bid_slot,
        ask_slot,
        side,
        ord_type,
        order_ids,
        prices,
    ) = prepared
    if replay_plan is None and replay_options.fix_a:
        from .szse_replay import ReplayPlan
        from .replay_options import evidence_cutoff
        replay_plan = ReplayPlan.from_events(events, cutoff=evidence_cutoff(windows, events),
            cancel_classification=replay_options.cancel_classification,
            terminal_closure=replay_options.terminal_closure)
    from .replay_options import evidence_cutoff
    deferred, release_slot, release_price, prices = _prepare_episodes(
        events, order_ids, prices, replay_options, replay_plan, cutoff=evidence_cutoff(windows, events))
    legs = set(emitted_event_legs)
    emit_mask = (
        (1 if "order" in legs else 0)
        | (2 if "trade_bid" in legs else 0)
        | (4 if "cancel" in legs else 0)
        | (8 if "trade_ask" in legs else 0)
    )
    geometry_replay = np.zeros(len(kind), dtype=np.bool_)
    if include_future:
        geometry_replay[block.replay_positions] = True
    else:
        geometry_replay[:] = True
    output = _compiled_replay(
        kind,
        evidence,
        geometry_replay,
        seq,
        event_pos,
        ts_ns,
        qty,
        price_tick,
        order_slot,
        bid_slot,
        ask_slot,
        side,
        ord_type,
        order_ids,
        prices,
        int(top_n),
        int(trade_lookback_ms) * 1_000_000,
        emit_mask,
        3 if checkpoint_level_counts else (2 if checkpoint_top_n == 5 else True),
        bool(emit_execution_geometry),
        deferred, release_slot, release_price, True, bool(capture_post or replay_options.post_event_hold),
    )
    if not legs and not event_prestate_columns:
        prestate = pd.DataFrame()
    elif numeric_order_prestate:
        if emitted_event_legs != ('order',):
            raise ValueError('numeric order prestate requires order-only evidence')
        selected = events.iloc[output[0]]
        prestate = NumericOrderPrestate(
            event_pos=selected.event_pos.to_numpy(np.int64),
            order_ids=output[2], seq=selected.seq.to_numpy(np.int64),
            bid_prices=output[8], ask_prices=output[10],
            bid_qty=output[9], ask_qty=output[11],
            best_bid=output[6][:, _BEST_BID], best_ask=output[6][:, _BEST_ASK],
        )
    else:
        prestate = _materialize(
            windows,
            events,
            output,
            top_n=int(top_n),
            trade_lookback_ms=int(trade_lookback_ms),
            columns=event_prestate_columns,
        )
        _attach_post_state(prestate, windows, events, output, top_n=int(top_n),
            trade_lookback_ms=int(trade_lookback_ms), columns=event_prestate_columns)
        prestate = attach_replay_metadata(prestate, replay_options, accelerated=True, plan=replay_plan)
    checkpoints = CompactDepthCheckpoints(
        ts_ns=ts_ns,
        seq=seq,
        values=output[-1],
    )
    if not emit_execution_geometry:
        return prestate, checkpoints
    return prestate, checkpoints, FusedExecutionGeometry(
        order_ids=order_ids,
        scalar=output[-3],
        flags=output[-2],
    )


def attach_lagged_opponent_depth_accelerated(
    orders: pd.DataFrame,
    checkpoints: CompactDepthCheckpoints,
    *,
    offsets_ms: tuple[int, ...],
) -> pd.DataFrame:
    """Attach fixed-lag opponent depth from compact post-event arrays."""

    offsets = tuple(dict.fromkeys(int(value) for value in offsets_ms))
    if not offsets:
        raise ValueError("offsets_ms cannot be empty")
    seq_column = "submit_seq" if "submit_seq" in orders else "seq"
    required = {"side", "submit_ts", seq_column}
    missing = sorted(required.difference(orders.columns))
    if missing:
        raise ValueError(f"orders are missing required columns: {missing}")
    checkpoint_ts = np.asarray(checkpoints.ts_ns, dtype=np.int64)
    checkpoint_seq = np.asarray(checkpoints.seq, dtype=np.int64)
    values = np.asarray(checkpoints.values, dtype=np.int64)
    if values.shape != (len(checkpoint_ts), 6) or len(checkpoint_seq) != len(
        checkpoint_ts
    ):
        raise ValueError("compact depth checkpoint arrays are misaligned")
    if len(checkpoint_ts) > 1 and np.any(checkpoint_ts[1:] < checkpoint_ts[:-1]):
        raise ValueError("compact depth checkpoint timestamps must be sorted")

    result = orders.copy()
    row_count = len(result)
    order_ts = (
        pd.to_datetime(result["submit_ts"])
        .to_numpy(dtype="datetime64[ns]")
        .astype(np.int64)
    )
    order_seq = pd.to_numeric(result[seq_column]).to_numpy(dtype=np.int64)
    sides = result["side"].astype(str).str.upper().to_numpy()
    buy = sides == "B"
    sell = sides == "S"
    valid_side = buy | sell

    for offset in offsets:
        if offset == 0:
            starts = np.searchsorted(checkpoint_ts, order_ts, side="left")
            ends = np.searchsorted(checkpoint_ts, order_ts, side="right")
            source = starts - 1
            for position in np.flatnonzero(ends > starts):
                start = int(starts[position])
                end = int(ends[position])
                within = np.searchsorted(
                    checkpoint_seq[start:end],
                    order_seq[position],
                    side="left",
                )
                source[position] = start + within - 1
        else:
            target_ts = order_ts + int(offset) * 1_000_000
            source = np.searchsorted(checkpoint_ts, target_ts, side="right") - 1

        valid = (source >= 0) & valid_side
        safe_source = np.maximum(source, 0)
        depth = np.where(
            buy,
            values[safe_source, 4],
            values[safe_source, 1],
        ).astype(float)
        price = np.where(
            buy,
            values[safe_source, 3],
            values[safe_source, 0],
        ).astype(float)
        second = np.where(
            buy,
            values[safe_source, 5],
            values[safe_source, 2],
        ).astype(float)
        depth[~valid] = np.nan
        price[(~valid) | (price < 0)] = np.nan
        second[(~valid) | (second < 0)] = np.nan
        token = f"lag_{'m' if offset < 0 else 'p' if offset > 0 else 'z'}{abs(offset)}ms"
        result[f"opponent_best_qty_{token}"] = pd.array(depth, dtype="Int64")
        result[f"opponent_best_price_tick_{token}"] = pd.array(
            price, dtype="Int64"
        )
        result[f"opponent_second_price_tick_{token}"] = pd.array(
            second, dtype="Int64"
        )
        result[f"lag_observable_{token}"] = valid & np.isfinite(depth) & (depth > 0)
        result[f"lag_descriptive_only_{token}"] = offset > 0
    result.attrs["lagged_depth_schema_version"] = "lagged_opponent_depth_v1"
    result.attrs["positive_offsets_descriptive_only"] = True
    result.attrs["offsets_ms"] = offsets
    return result


def count_lagged_opponent_depth_accelerated(
    orders: pd.DataFrame,
    checkpoints: CompactDepthCheckpoints,
    *,
    offsets_ms: tuple[int, ...],
) -> pd.DataFrame:
    """Count exact lagged depth relations without materialising lag columns."""

    offsets = tuple(dict.fromkeys(int(value) for value in offsets_ms))
    if not offsets:
        raise ValueError("offsets_ms cannot be empty")
    seq_column = "submit_seq" if "submit_seq" in orders else "seq"
    required = {"side", "submit_ts", "submit_qty", seq_column}
    missing = sorted(required.difference(orders.columns))
    if missing:
        raise ValueError(f"orders are missing required columns: {missing}")
    checkpoint_ts = np.asarray(checkpoints.ts_ns, dtype=np.int64)
    checkpoint_seq = np.asarray(checkpoints.seq, dtype=np.int64)
    values = np.asarray(checkpoints.values, dtype=np.int64)
    if values.shape != (len(checkpoint_ts), 6) or len(checkpoint_seq) != len(
        checkpoint_ts
    ):
        raise ValueError("compact depth checkpoint arrays are misaligned")
    order_ts = (
        pd.to_datetime(orders["submit_ts"])
        .to_numpy(dtype="datetime64[ns]")
        .astype(np.int64)
    )
    order_seq = pd.to_numeric(orders[seq_column]).to_numpy(dtype=np.int64)
    quantities = pd.to_numeric(orders["submit_qty"]).to_numpy(dtype=np.int64)
    sides = orders["side"].astype(str).str.upper().to_numpy()
    buy = sides == "B"
    sell = sides == "S"
    valid_side = buy | sell
    rows: list[dict[str, object]] = []
    for offset in offsets:
        if offset == 0:
            starts = np.searchsorted(checkpoint_ts, order_ts, side="left")
            ends = np.searchsorted(checkpoint_ts, order_ts, side="right")
            source = starts - 1
            for position in np.flatnonzero(ends > starts):
                start = int(starts[position])
                end = int(ends[position])
                within = np.searchsorted(
                    checkpoint_seq[start:end],
                    order_seq[position],
                    side="left",
                )
                source[position] = start + within - 1
        else:
            source = np.searchsorted(
                checkpoint_ts,
                order_ts + int(offset) * 1_000_000,
                side="right",
            ) - 1
        valid = (source >= 0) & valid_side
        safe_source = np.maximum(source, 0)
        depth = np.where(
            buy,
            values[safe_source, 4],
            values[safe_source, 1],
        )
        observable = valid & (depth > 0)
        q = quantities[observable]
        d = depth[observable]
        observable_count = int(np.count_nonzero(observable))
        equal = int(np.count_nonzero(q == d))
        rows.append(
            {
                "offset_ms": int(offset),
                "is_future_descriptive": bool(offset > 0),
                "eligible_orders": int(len(orders)),
                "observable_orders": observable_count,
                "exact_qty_match_orders": equal,
                "q_lt_d_orders": int(np.count_nonzero(q < d)),
                "q_eq_d_orders": equal,
                "q_gt_d_orders": int(np.count_nonzero(q > d)),
                "exact_qty_match_mass": (
                    equal / observable_count if observable_count else 0.0
                ),
            }
        )
    return pd.DataFrame(rows)


def _prepare_episodes(events, order_ids, prices, options, plan, *, cutoff=None):
    if not isinstance(options, ReplayOptions):
        raise TypeError("replay_options must be ReplayOptions")
    from .replay_options import validate_replay_events
    validate_replay_events(options, events)
    deferred = np.zeros(len(order_ids), dtype=np.bool_)
    releases = np.full(len(events), -1, dtype=np.int64)
    release_prices = np.zeros(len(order_ids), dtype=np.int64)
    if not options.fix_a:
        return deferred, releases, release_prices, prices
    if plan is None:
        from .szse_replay import ReplayPlan
        plan = ReplayPlan.from_events(events, cutoff=cutoff, cancel_classification=options.cancel_classification,
            terminal_closure=options.terminal_closure)
    from .replay_options import validate_replay_plan
    validate_replay_plan(options, plan, events=events)
    sequence = events.seq.to_numpy(np.int64)
    opening_time = pd.Timestamp("09:30:00").time()
    classes = getattr(plan.classifications, '_columnar_frame', None)
    orders = getattr(plan.orders, '_columnar_frame', None)
    if orders is not None and (orders.initial_quantity.dtype.kind not in 'iu'
            or orders.initial_quantity.isna().any()):
        orders = None
    if classes is not None and any(classes[name].dtype != bool
            for name in ('terminal_incomplete', 'automatic')):
        classes = None
    identities = (classes.order_id.to_numpy(np.int64) if classes is not None else tuple(plan.classifications))
    try:
        slots = np.searchsorted(order_ids, np.asarray(identities, dtype=np.int64))
    except (TypeError, ValueError, OverflowError):
        slots = None
    identities_match = (slots is not None and np.all(slots < len(order_ids))
        and np.array_equal(order_ids[slots], np.asarray(identities, dtype=np.int64)))
    if classes is not None and orders is not None:
        order_positions = pd.Index(orders.order_id).get_indexer(identities)
        if np.any(order_positions < 0):
            raise KeyError(int(identities[np.flatnonzero(order_positions < 0)[0]]))
        types = orders.ord_type.to_numpy()[order_positions]
        quantities = orders.initial_quantity.to_numpy()[order_positions]
        needs = ((types == 'L') & (quantities > 0)
            | (types == 'M') & options.fix_c
            | classes.terminal_incomplete.to_numpy() & (options.cutoff_truncation is not None))
        from snapshot.events import datetime_series
        times = datetime_series(orders.data_time).iloc[order_positions]
        before_open = (times.dt.hour < 9) | ((times.dt.hour == 9) & (times.dt.minute < 30))
        selected = np.flatnonzero(~before_open.to_numpy() & (needs if identities_match else True))
        rows = zip(selected, identities[selected],
            classes.iloc[selected].itertuples(index=False),
            orders.iloc[order_positions[selected]].itertuples(index=False), strict=True)
    else:
        rows = ((ordinal, oid, classification, plan.orders[oid])
            for ordinal, (oid, classification) in enumerate(plan.classifications.items()))
    for ordinal, oid, classification, order in rows:
        cutoff_deferred = options.cutoff_truncation is not None and classification.terminal_incomplete
        limit_deferred = order.ord_type == "L" and int(order.initial_quantity) > 0
        market_deferred = order.ord_type == "M" and options.fix_c
        if identities_match and not (cutoff_deferred or limit_deferred or market_deferred):
            continue
        stamp = order.data_time
        before_open = ((stamp.hour < 9 or stamp.hour == 9 and stamp.minute < 30)
            if isinstance(stamp, pd.Timestamp) else pd.Timestamp(stamp).time() < opening_time)
        if before_open:
            continue
        slot = int(slots[ordinal] if slots is not None else np.searchsorted(order_ids, oid))
        if slot >= len(order_ids) or int(order_ids[slot]) != oid:
            raise ValueError("replay plan order identity differs from events")
        if cutoff_deferred or limit_deferred:
            deferred[slot] = True
        elif not market_deferred:
            continue
        if classification.terminal_incomplete or classification.automatic:
            continue
        end = int(order.initial_end_seq)
        if pd.notna(classification.removed_cancel_seq):
            end = max(end, int(classification.removed_cancel_seq))
        position = int(np.searchsorted(sequence, end))
        if position >= len(sequence) or int(sequence[position]) != end:
            raise ValueError("replay episode endpoint absent from events")
        if releases[position] != -1:
            raise ValueError("multiple releases share an episode endpoint")
        releases[position] = slot
        release_prices[slot] = (int(round(float(order.price) * 10000)) if order.ord_type == "L"
            else int(plan.market_prices.get(oid, 0)))
    prices = np.union1d(prices, release_prices[release_prices > 0]).astype(np.int64, copy=False)
    return deferred, releases, release_prices, prices


def _attach_post_state(result, windows, events, output, *, top_n, trade_lookback_ms, columns,
        replay_inputs=None):
    if not len(output[14]):
        return
    from .event_prestate import _PostStateFrame
    result.attrs["szse_post_state_frame"] = _PostStateFrame.deferred(
        _materialize_post_state, windows, events, output, top_n=top_n,
        trade_lookback_ms=trade_lookback_ms, replay_inputs=replay_inputs,
        projection_factory=_materialize_post_state)


def _materialize_post_state(windows, events, output, *, top_n, trade_lookback_ms, columns=None,
        replay_inputs=None):
    from .event_prestate import EVENT_PRESTATE_COLUMNS
    from .formal_lifecycle_accel import inferred_optional_int64
    if replay_inputs is not None and (columns is None or set(columns) & _TOPN_LIST_COLUMNS):
        return _replay_post_state(windows, events, replay_inputs, top_n=top_n,
            trade_lookback_ms=trade_lookback_ms, columns=columns)
    post = _materialize(windows, events, (*output[:6], *output[14:22], *output[-3:]),
        top_n=top_n, trade_lookback_ms=trade_lookback_ms,
        columns=EVENT_PRESTATE_COLUMNS if columns is None else columns)
    for name in ("best_bid_tick_pre", "best_ask_tick_pre", "spread_ticks_pre"):
        if name in post:
            values = post[name].array
            post[name] = (inferred_optional_int64(values.to_numpy(dtype=np.int64, na_value=0), values.isna())
                          if len(values) else [])
    if "pre_state_complete_pre" in post:
        post["pre_state_complete_pre"] = list(post["pre_state_complete_pre"])
    return post


def _replay_post_state(windows, events, replay_inputs, *, top_n, trade_lookback_ms, columns=None):
    inputs = list(replay_inputs)
    inputs[15], inputs[-2], inputs[-1] = top_n, True, True
    output = _compiled_replay(*inputs)
    return _materialize_post_state(windows, events, output, top_n=top_n,
        trade_lookback_ms=trade_lookback_ms, columns=columns)


def _prepare_inputs(
    block: CanonicalEventBlock | None,
    events: pd.DataFrame,
    *,
    include_future: bool = False,
    order_slots: tuple[np.ndarray, ...] | None = None,
) -> tuple[np.ndarray, ...] | None:
    compact = _compact_event_arrays(
        block,
        events,
        include_future=include_future,
    )
    if compact is None:
        etype_text = events["etype"].astype(str)
        kind_series = etype_text.map({"order": 0, "trade": 1, "cancel": 2})
        if kind_series.isna().any():
            return None
        kind = kind_series.to_numpy(dtype=np.int8)
        side_text = events["side"].astype(str).str.strip().str.upper()
        side_series = side_text.map({"B": 1, "S": -1})
        if side_series.loc[etype_text.eq("order")].isna().any():
            return None
        ord_text = events["ord_type"].astype(str).str.strip().str.upper().str[:1]
        ord_text = ord_text.mask(ord_text.eq(""), "L")
        ord_type_series = ord_text.map({"L": 0, "M": 1, "U": 2})
        if ord_type_series.loc[etype_text.eq("order")].isna().any():
            return None
        side = side_series.fillna(0).to_numpy(dtype=np.int8)
        ord_type = ord_type_series.fillna(0).to_numpy(dtype=np.int8)
        numeric: dict[str, np.ndarray] = {}
        for column in (
            "seq",
            "event_pos",
            "qty",
            "price_tick",
            "order_id",
            "bid_id",
            "ask_id",
        ):
            values = pd.to_numeric(events[column], errors="coerce")
            if values.isna().any():
                return None
            numeric[column] = values.to_numpy(dtype=np.int64, copy=False)
        evidence = events["formal_view"].astype(str).eq("evidence").to_numpy(
            dtype=np.bool_
        )
        timestamps = events["ts"]
        if not pd.api.types.is_datetime64_any_dtype(timestamps.dtype):
            return None
        ts_ns = timestamps.to_numpy(dtype="datetime64[ns]").astype(
            np.int64, copy=False
        )
    else:
        (
            kind,
            evidence,
            numeric,
            ts_ns,
            side,
            ord_type,
        ) = compact
    if np.any(numeric["qty"] <= 0):
        return None

    if order_slots is None:
        submitted = numeric["order_id"][kind == 0]
        if (not len(submitted) or len(submitted) != len(np.unique(submitted))
                or np.any(submitted <= 0)):
            return None
        order_ids = np.sort(submitted.astype(np.int64, copy=True))
        order_slot, bid_slot, ask_slot = (_slots(order_ids, numeric[name])
                                            for name in ("order_id", "bid_id", "ask_id"))
    else:
        order_ids, order_slot, bid_slot, ask_slot = order_slots
    # Opening-window extracts legitimately contain trades and cancels that
    # reference orders submitted before the query interval.  The compiled
    # replay represents those references with slot -1 and already preserves
    # the public fail-open order-book semantics for them.  Rejecting the whole
    # stock-day here forced virtually every real extract onto the Python
    # fallback despite the kernel's explicit missing-reference branches.
    prices = np.unique(
        numeric["price_tick"][(kind == 0) & (numeric["price_tick"] > 0)]
    ).astype(np.int64, copy=False)
    if not len(prices):
        return None
    return (
        kind,
        evidence,
        numeric["seq"],
        numeric["event_pos"],
        ts_ns,
        numeric["qty"],
        numeric["price_tick"],
        order_slot,
        bid_slot,
        ask_slot,
        side,
        ord_type,
        order_ids,
        prices,
    )


def _compact_event_arrays(
    block: CanonicalEventBlock | None,
    events: pd.DataFrame,
    *,
    include_future: bool = False,
) -> tuple[
    np.ndarray,
    np.ndarray,
    dict[str, np.ndarray],
    np.ndarray,
    np.ndarray,
    np.ndarray,
] | None:
    if block is None or block.event_arrays is None:
        return None
    arrays = block.event_arrays
    positions = None
    if events is not block.frame or (not include_future and len(block.future_positions)):
        positions = (np.arange(len(arrays.kind), dtype=np.int64)
                     if include_future else block.replay_positions)
        if len(events) != len(positions) or not np.array_equal(
            events.index.to_numpy(dtype=np.int64, copy=False), positions
        ):
            return None

    def select(values: np.ndarray) -> np.ndarray:
        return values if positions is None or len(positions) == len(values) else values[positions]

    numeric = {
        "seq": select(arrays.seq),
        "event_pos": select(arrays.event_pos),
        "qty": select(arrays.qty),
        "price_tick": select(arrays.price_tick),
        "order_id": select(arrays.order_id),
        "bid_id": select(arrays.bid_id),
        "ask_id": select(arrays.ask_id),
    }
    return (
        select(arrays.kind),
        select(arrays.evidence),
        numeric,
        select(arrays.ts_ns),
        select(arrays.side),
        select(arrays.ord_type),
    )


def _slots(keys: np.ndarray, values: np.ndarray) -> np.ndarray:
    positions = np.searchsorted(keys, values)
    valid = positions < len(keys)
    valid &= keys[np.minimum(positions, max(len(keys) - 1, 0))] == values
    return np.where(valid, positions, -1).astype(np.int64)


def _fenwick_add(tree, position, delta):
    index = position + 1
    size = len(tree)
    while index < size:
        tree[index] += delta
        index += index & -index


def _fenwick_prefix(tree, end):
    total = 0
    index = end
    while index > 0:
        total += tree[index]
        index -= index & -index
    return total


def _price_position(prices, value):
    low = 0
    high = len(prices)
    while low < high:
        middle = (low + high) // 2
        if prices[middle] < value:
            low = middle + 1
        else:
            high = middle
    if low >= len(prices) or prices[low] != value:
        return -1
    return low


if njit is not None:
    _fenwick_add = njit(inline="always")(_fenwick_add)
    _fenwick_prefix = njit(inline="always")(_fenwick_prefix)
    _price_position = njit(inline="always")(_price_position)


def _compiled_replay_impl(
    kind,
    evidence,
    geometry_replay,
    seq,
    event_pos,
    ts_ns,
    qty,
    price_tick,
    order_slot,
    bid_slot,
    ask_slot,
    side,
    ord_type,
    order_ids,
    prices,
    top_n,
    lookback_ns,
    emit_mask,
    emit_checkpoints,
    emit_geometry,
    deferred,
    release_slot,
    release_price,
    capture_fifo,
    capture_post,
):
    compact_topn = top_n < 0
    if compact_topn:
        top_n = -top_n
    top_width = 1 if compact_topn else top_n
    event_count = len(kind)
    output_count = 0
    for index in range(event_count):
        if evidence[index]:
            if kind[index] == 0 and emit_mask & 1:
                output_count += 1
            elif kind[index] == 1:
                if emit_mask & 2:
                    output_count += 1
                if emit_mask & 8:
                    output_count += 1
            elif kind[index] == 2 and emit_mask & 4:
                output_count += 1

    source = np.empty(output_count, dtype=np.int64)
    leg = np.empty(output_count, dtype=np.int8)  # order=0, trade_bid=1, trade_ask=2, cancel=3
    action_order = np.empty(output_count, dtype=np.int64)
    action_side = np.empty(output_count, dtype=np.int8)
    action_ord = np.empty(output_count, dtype=np.int8)  # -1 denotes missing ref.
    action_price = np.empty(output_count, dtype=np.int64)
    scalar = np.zeros((output_count, 26), dtype=np.int64)
    scalar[:, _BEST_BID] = _NA_INT
    scalar[:, _BEST_ASK] = _NA_INT
    scalar[:, _SPREAD] = _NA_INT
    scalar[:, _QTY_AHEAD] = _NA_INT
    scalar[:, _AMOUNT_REF] = _NA_INT
    floats = np.empty((output_count, 2), dtype=np.float64)
    floats[:] = np.nan
    bid_top_prices = np.zeros((output_count, top_width), dtype=np.int64)
    bid_top_qty = np.zeros((output_count, top_width), dtype=np.int64)
    ask_top_prices = np.zeros((output_count, top_width), dtype=np.int64)
    ask_top_qty = np.zeros((output_count, top_width), dtype=np.int64)
    bid_top_count = np.zeros(output_count, dtype=np.int64)
    ask_top_count = np.zeros(output_count, dtype=np.int64)
    post_count = output_count if capture_post else 0
    post_scalar = np.zeros((post_count, 26), dtype=np.int64)
    post_floats = np.empty((post_count, 2), dtype=np.float64)
    post_bid_prices = np.zeros((post_count, top_width), dtype=np.int64)
    post_bid_qty = np.zeros((post_count, top_width), dtype=np.int64)
    post_ask_prices = np.zeros((post_count, top_width), dtype=np.int64)
    post_ask_qty = np.zeros((post_count, top_width), dtype=np.int64)
    post_bid_count = np.zeros(post_count, dtype=np.int64)
    post_ask_count = np.zeros(post_count, dtype=np.int64)
    checkpoints = np.full(
        (event_count if emit_checkpoints else 0, 10 if emit_checkpoints == 3 else (8 if emit_checkpoints == 2 else 6)),
        -1,
        dtype=np.int64,
    )

    order_count = len(order_ids)
    price_count = len(prices)
    exists = np.zeros(order_count, dtype=np.bool_)
    order_side = np.zeros(order_count, dtype=np.int8)
    order_ord = np.zeros(order_count, dtype=np.int8)
    order_price = np.zeros(order_count, dtype=np.int64)
    remaining = np.zeros(order_count, dtype=np.int64)
    resting = np.zeros(order_count, dtype=np.bool_)
    registered = np.zeros(order_count, dtype=np.bool_)
    next_at_level = np.full(order_count, -1, dtype=np.int64)
    level_head = np.full((2, price_count), -1, dtype=np.int64)
    level_tail = np.full((2, price_count), -1, dtype=np.int64)
    submit_seq = np.zeros(order_count, dtype=np.int64)
    submit_last_pos = np.zeros(order_count, dtype=np.int64)
    submit_best_bid = np.full(order_count, -1, dtype=np.int64)
    submit_best_ask = np.full(order_count, -1, dtype=np.int64)

    geometry_count = order_count if emit_geometry else 0
    geometry_scalar = np.zeros((geometry_count, 12), dtype=np.int64)
    geometry_scalar[:, _GEOM_PRE_BID] = -1
    geometry_scalar[:, _GEOM_PRE_ASK] = -1
    geometry_flags = np.zeros((geometry_count, 6), dtype=np.bool_)
    lifecycle_remaining = np.zeros(geometry_count, dtype=np.int64)
    lifecycle_traded = np.zeros(geometry_count, dtype=np.int64)
    lifecycle_cancelled = np.zeros(geometry_count, dtype=np.int64)
    lifecycle_ref_complete = np.ones(geometry_count, dtype=np.bool_)
    lifecycle_anomaly = np.zeros(geometry_count, dtype=np.bool_)

    bid_depth = np.zeros(price_count, dtype=np.int64)
    ask_depth = np.zeros(price_count, dtype=np.int64)
    bid_tree = np.zeros(price_count + 1, dtype=np.int64)
    ask_tree = np.zeros(price_count + 1, dtype=np.int64)
    bid_total = 0
    ask_total = 0
    best_bid_pos = -1
    best_ask_pos = -1

    recent_ts = np.empty(event_count, dtype=np.int64)
    recent_qty = np.empty(event_count, dtype=np.int64)
    recent_head = 0
    recent_tail = 0
    recent_count = 0
    recent_total = 0
    last_direction = 0
    last_qty = 0
    out = 0

    for index in range(event_count):
        row_start = out
        while best_bid_pos >= 0 and bid_depth[best_bid_pos] <= 0:
            best_bid_pos -= 1
        while best_ask_pos >= 0 and best_ask_pos < price_count and ask_depth[best_ask_pos] <= 0:
            best_ask_pos += 1
        if best_ask_pos >= price_count:
            best_ask_pos = -1
        should_emit = evidence[index] and (
            (kind[index] == 0 and emit_mask & 1)
            or (kind[index] == 1 and emit_mask & 10)
            or (kind[index] == 2 and emit_mask & 4)
        )
        if should_emit:
            cutoff = ts_ns[index] - lookback_ns
            while recent_head < recent_tail and recent_ts[recent_head] < cutoff:
                recent_count -= 1
                recent_total -= recent_qty[recent_head]
                recent_head += 1

            best_bid = prices[best_bid_pos] if best_bid_pos >= 0 else -1
            best_ask = prices[best_ask_pos] if best_ask_pos >= 0 else -1
            best_bid_qty = bid_depth[best_bid_pos] if best_bid_pos >= 0 else 0
            best_ask_qty = ask_depth[best_ask_pos] if best_ask_pos >= 0 else 0

            bid_count = 0
            bid_top_total = 0
            pos = best_bid_pos
            while pos >= 0 and bid_count < top_n:
                if bid_depth[pos] > 0:
                    column = 0 if compact_topn else bid_count
                    bid_top_prices[out, column] = prices[pos]
                    bid_top_qty[out, column] = bid_depth[pos]
                    bid_top_total += bid_depth[pos]
                    bid_count += 1
                pos -= 1
            ask_count = 0
            ask_top_total = 0
            pos = best_ask_pos
            while pos >= 0 and pos < price_count and ask_count < top_n:
                if ask_depth[pos] > 0:
                    column = 0 if compact_topn else ask_count
                    ask_top_prices[out, column] = prices[pos]
                    ask_top_qty[out, column] = ask_depth[pos]
                    ask_top_total += ask_depth[pos]
                    ask_count += 1
                pos += 1
            complete = best_bid >= 0 and best_ask >= 0 and best_bid_qty + best_ask_qty > 0
            depth_total = bid_top_total + ask_top_total
            bbo_total = best_bid_qty + best_ask_qty
            if depth_total > 0:
                floats[out, 0] = (bid_top_total - ask_top_total) / depth_total
            if complete:
                floats[out, 1] = (
                    best_ask * best_bid_qty + best_bid * best_ask_qty
                ) / bbo_total

            action_count = (
                (1 if emit_mask & 2 else 0)
                + (1 if emit_mask & 8 else 0)
                if kind[index] == 1
                else 1
            )
            for action_number in range(action_count):
                row = out + action_number
                if action_number:
                    bid_top_prices[row, :] = bid_top_prices[out, :]
                    bid_top_qty[row, :] = bid_top_qty[out, :]
                    ask_top_prices[row, :] = ask_top_prices[out, :]
                    ask_top_qty[row, :] = ask_top_qty[out, :]
                    floats[row, :] = floats[out, :]
                source[row] = index
                scalar[row, _BEST_BID] = best_bid if best_bid >= 0 else _NA_INT
                scalar[row, _BEST_ASK] = best_ask if best_ask >= 0 else _NA_INT
                scalar[row, _BEST_BID_QTY] = best_bid_qty
                scalar[row, _BEST_ASK_QTY] = best_ask_qty
                scalar[row, _BID_TOP_QTY] = bid_top_total
                scalar[row, _ASK_TOP_QTY] = ask_top_total
                scalar[row, _BID_TOTAL_QTY] = bid_total
                scalar[row, _ASK_TOTAL_QTY] = ask_total
                scalar[row, _SPREAD] = best_ask - best_bid if complete else _NA_INT
                scalar[row, _LAST_DIRECTION] = last_direction
                scalar[row, _LAST_QTY] = last_qty
                scalar[row, _RECENT_COUNT] = recent_count
                scalar[row, _RECENT_QTY] = recent_total
                scalar[row, _PRE_COMPLETE] = 1 if complete else 0
                scalar[row, _COUNT_ELIGIBLE] = -1
                scalar[row, _QTY_ELIGIBLE] = -1
                scalar[row, _AMOUNT_ELIGIBLE] = -1
                scalar[row, _AMOUNT_REASON] = 0
                bid_top_count[row] = bid_count
                ask_top_count[row] = ask_count

            if kind[index] == 0:
                slot = order_slot[index]
                leg[out] = 0
                action_order[out] = order_ids[slot]
                action_side[out] = side[index]
                action_ord[out] = ord_type[index]
                action_price[out] = price_tick[index]
                scalar[out, _REF_COMPLETE] = 1
            elif kind[index] == 2:
                slot = order_slot[index]
                leg[out] = 3
                action_order[out] = order_ids[slot] if slot >= 0 else 0
                action_side[out] = order_side[slot] if slot >= 0 and exists[slot] else 0
                action_ord[out] = order_ord[slot] if slot >= 0 and exists[slot] else -1
                action_price[out] = order_price[slot] if slot >= 0 and exists[slot] else 0
                scalar[out, _REF_COMPLETE] = 1 if slot >= 0 and exists[slot] else 0
            else:
                bslot = bid_slot[index]
                aslot = ask_slot[index]
                refs = bslot >= 0 and aslot >= 0 and exists[bslot] and exists[aslot]
                trade_out = out
                if emit_mask & 2:
                    leg[trade_out] = 1
                    action_order[trade_out] = (
                        order_ids[bslot] if bslot >= 0 else 0
                    )
                    action_side[trade_out] = 1
                    action_ord[trade_out] = (
                        order_ord[bslot]
                        if bslot >= 0 and exists[bslot]
                        else -1
                    )
                    action_price[trade_out] = (
                        order_price[bslot]
                        if bslot >= 0 and exists[bslot]
                        else 0
                    )
                    scalar[trade_out, _REF_COMPLETE] = 1 if refs else 0
                    trade_out += 1
                if emit_mask & 8:
                    leg[trade_out] = 2
                    action_order[trade_out] = (
                        order_ids[aslot] if aslot >= 0 else 0
                    )
                    action_side[trade_out] = -1
                    action_ord[trade_out] = (
                        order_ord[aslot]
                        if aslot >= 0 and exists[aslot]
                        else -1
                    )
                    action_price[trade_out] = (
                        order_price[aslot]
                        if aslot >= 0 and exists[aslot]
                        else 0
                    )
                    scalar[trade_out, _REF_COMPLETE] = 1 if refs else 0

            for action_number in range(action_count):
                row = out + action_number
                aside = action_side[row]
                if aside == 1:
                    scalar[row, _SAME_BEST_QTY] = best_bid_qty
                    scalar[row, _OPP_BEST_QTY] = best_ask_qty
                    scalar[row, _SAME_TOP_QTY] = bid_top_total
                    scalar[row, _OPP_TOP_QTY] = ask_top_total
                elif aside == -1:
                    scalar[row, _SAME_BEST_QTY] = best_ask_qty
                    scalar[row, _OPP_BEST_QTY] = best_bid_qty
                    scalar[row, _SAME_TOP_QTY] = ask_top_total
                    scalar[row, _OPP_TOP_QTY] = bid_top_total

                level_price = action_price[row]
                if leg[row] == 0 and action_ord[row] == 2:
                    level_price = best_bid if aside == 1 else best_ask
                elif leg[row] == 0 and action_ord[row] == 1:
                    level_price = 0
                price_pos = _price_position(prices, level_price) if level_price > 0 else -1
                if price_pos >= 0:
                    scalar[row, _LEVEL_QTY] = (
                        bid_depth[price_pos] if aside == 1 else ask_depth[price_pos]
                    )

                if leg[row] == 0:
                    base = action_order[row] > 0 and qty[index] > 0
                    scalar[row, _COUNT_ELIGIBLE] = 1 if base else 0
                    scalar[row, _QTY_ELIGIBLE] = 1 if base else 0
                    reference = -1
                    reason = 1
                    if action_ord[row] == 0:
                        if action_price[row] > 0:
                            reference = action_price[row]
                            reason = 3
                        else:
                            reason = 2
                    elif action_ord[row] == 1:
                        reference = best_ask if aside == 1 else best_bid
                        reason = 4 if reference > 0 else 5
                    elif action_ord[row] == 2:
                        reference = best_bid if aside == 1 else best_ask
                        reason = 6 if reference > 0 else 7
                    scalar[row, _AMOUNT_REF] = reference if reference > 0 else _NA_INT
                    scalar[row, _AMOUNT_REASON] = reason
                    scalar[row, _AMOUNT_ELIGIBLE] = 1 if base and reference > 0 else 0
                    if capture_fifo and action_ord[row] != 1 and price_pos >= 0:
                        better = (
                            bid_total - _fenwick_prefix(bid_tree, price_pos + 1)
                            if aside == 1
                            else _fenwick_prefix(ask_tree, price_pos)
                        )
                        level_quantity = bid_depth[price_pos] if aside == 1 else ask_depth[price_pos]
                        scalar[row, _QTY_AHEAD] = better + level_quantity
                elif capture_fifo:
                    slot = bid_slot[index] if leg[row] == 1 else ask_slot[index] if leg[row] == 2 else order_slot[index]
                    if slot >= 0 and registered[slot]:
                        price_pos = _price_position(prices, order_price[slot])
                        better = (
                            bid_total - _fenwick_prefix(bid_tree, price_pos + 1)
                            if order_side[slot] == 1
                            else _fenwick_prefix(ask_tree, price_pos)
                        )
                        level_side = 0 if order_side[slot] == 1 else 1
                        cursor = level_head[level_side, price_pos]
                        ahead = 0
                        while cursor >= 0 and cursor != slot:
                            ahead += remaining[cursor]
                            cursor = next_at_level[cursor]
                        scalar[row, _QTY_AHEAD] = better + ahead
            out += action_count

        # Geometry consumes the same pre-event state before the book mutation.
        geometry_candidate = -1
        geometry_opponent_best = -1
        if emit_geometry and geometry_replay[index] and kind[index] == 1:
            bslot = bid_slot[index]
            aslot = ask_slot[index]
            bid_exists = bslot >= 0 and exists[bslot]
            ask_exists = aslot >= 0 and exists[aslot]
            determined = False
            if bid_exists and ask_exists and submit_seq[bslot] != submit_seq[aslot]:
                geometry_candidate = (
                    bslot if submit_seq[bslot] > submit_seq[aslot] else aslot
                )
                expected_side = 1 if geometry_candidate == bslot else -1
                if (
                    order_side[geometry_candidate] == expected_side
                    and seq[index] > submit_seq[geometry_candidate]
                    and event_pos[index] == submit_last_pos[geometry_candidate] + 1
                ):
                    geometry_opponent_best = (
                        submit_best_ask[geometry_candidate]
                        if expected_side == 1
                        else submit_best_bid[geometry_candidate]
                    )
                    if geometry_opponent_best > 0:
                        if order_ord[geometry_candidate] == 1:
                            determined = True
                        elif (
                            order_ord[geometry_candidate] == 0
                            and order_price[geometry_candidate] > 0
                        ):
                            determined = (
                                order_price[geometry_candidate]
                                >= geometry_opponent_best
                                if expected_side == 1
                                else order_price[geometry_candidate]
                                <= geometry_opponent_best
                            )
            if (
                determined
                and geometry_flags[geometry_candidate, _GEOM_TARGET]
            ):
                geometry_flags[geometry_candidate, _GEOM_ACTIVE] = True
                geometry_scalar[geometry_candidate, _GEOM_TRADE_COUNT] += 1
                geometry_scalar[geometry_candidate, _GEOM_TOTAL_TRADE_QTY] += qty[index]
                if price_tick[index] <= 0 or qty[index] <= 0:
                    geometry_flags[geometry_candidate, _GEOM_VALID] = False
                elif price_tick[index] == geometry_opponent_best:
                    geometry_scalar[
                        geometry_candidate, _GEOM_BEST_TRADE_QTY
                    ] += qty[index]
                elif (
                    expected_side == 1
                    and price_tick[index] > geometry_opponent_best
                ) or (
                    expected_side == -1
                    and price_tick[index] < geometry_opponent_best
                ):
                    geometry_flags[geometry_candidate, _GEOM_PENETRATED] = True

        # Apply the current event only after all evidence rows are captured.
        if kind[index] == 0:
            slot = order_slot[index]
            exists[slot] = True
            order_side[slot] = side[index]
            order_ord[slot] = ord_type[index]
            submit_seq[slot] = seq[index]
            submit_last_pos[slot] = event_pos[index]
            submit_best_bid[slot] = prices[best_bid_pos] if best_bid_pos >= 0 else -1
            submit_best_ask[slot] = prices[best_ask_pos] if best_ask_pos >= 0 else -1
            if emit_geometry and geometry_replay[index]:
                best_bid_qty = bid_depth[best_bid_pos] if best_bid_pos >= 0 else 0
                best_ask_qty = ask_depth[best_ask_pos] if best_ask_pos >= 0 else 0
                geometry_scalar[slot, _GEOM_SUBMIT_SEQ] = seq[index]
                geometry_scalar[slot, _GEOM_SUBMIT_TS_NS] = ts_ns[index]
                geometry_scalar[slot, _GEOM_SIDE] = side[index]
                geometry_scalar[slot, _GEOM_ORD_TYPE] = ord_type[index]
                geometry_scalar[slot, _GEOM_SUBMIT_PRICE] = price_tick[index]
                geometry_scalar[slot, _GEOM_SUBMIT_QTY] = qty[index]
                geometry_scalar[slot, _GEOM_PRE_BID] = submit_best_bid[slot]
                geometry_scalar[slot, _GEOM_PRE_ASK] = submit_best_ask[slot]
                geometry_scalar[slot, _GEOM_OPPONENT_DEPTH] = (
                    best_ask_qty if side[index] == 1 else best_bid_qty
                )
                geometry_flags[slot, _GEOM_TARGET] = evidence[index]
                geometry_flags[slot, _GEOM_PRE_COMPLETE] = (
                    submit_best_bid[slot] > 0
                    and submit_best_ask[slot] > 0
                    and best_bid_qty + best_ask_qty > 0
                )
                geometry_flags[slot, _GEOM_VALID] = True
                lifecycle_remaining[slot] = qty[index]
            effective_price = price_tick[index]
            is_resting = ord_type[index] == 0 and effective_price > 0
            if ord_type[index] == 2:
                effective_price = (
                    prices[best_bid_pos]
                    if side[index] == 1 and best_bid_pos >= 0
                    else prices[best_ask_pos]
                    if side[index] == -1 and best_ask_pos >= 0
                    else 0
                )
                is_resting = effective_price > 0
            elif ord_type[index] == 1:
                is_resting = False
            if deferred[slot]:
                is_resting = False
            order_price[slot] = effective_price
            remaining[slot] = qty[index]
            resting[slot] = is_resting
            if is_resting:
                pos = _price_position(prices, effective_price)
                level_side = 0 if side[index] == 1 else 1
                if side[index] == 1:
                    previous = bid_depth[pos]
                    bid_depth[pos] += qty[index]
                    bid_total += qty[index]
                    _fenwick_add(bid_tree, pos, qty[index])
                    if previous == 0 and pos > best_bid_pos:
                        best_bid_pos = pos
                else:
                    previous = ask_depth[pos]
                    ask_depth[pos] += qty[index]
                    ask_total += qty[index]
                    _fenwick_add(ask_tree, pos, qty[index])
                    if previous == 0 and (best_ask_pos < 0 or pos < best_ask_pos):
                        best_ask_pos = pos
                registered[slot] = True
                tail = level_tail[level_side, pos]
                if tail < 0:
                    level_head[level_side, pos] = slot
                else:
                    next_at_level[tail] = slot
                level_tail[level_side, pos] = slot
        elif kind[index] == 1:
            if evidence[index]:
                bslot = bid_slot[index]
                aslot = ask_slot[index]
                direction = 0
                if bslot >= 0 and aslot >= 0 and exists[bslot] and exists[aslot] and submit_seq[bslot] != submit_seq[aslot]:
                    candidate = bslot if submit_seq[bslot] > submit_seq[aslot] else aslot
                    expected_side = 1 if candidate == bslot else -1
                    opponent_best = submit_best_ask[candidate] if expected_side == 1 else submit_best_bid[candidate]
                    if (
                        order_side[candidate] == expected_side
                        and event_pos[index] == submit_last_pos[candidate] + 1
                        and opponent_best > 0
                    ):
                        if order_ord[candidate] == 1:
                            direction = expected_side
                        elif order_ord[candidate] == 0 and order_price[candidate] > 0:
                            marketable = (
                                order_price[candidate] >= opponent_best
                                if expected_side == 1
                                else order_price[candidate] <= opponent_best
                            )
                            if marketable:
                                direction = expected_side
                last_direction = direction
                last_qty = qty[index]
                recent_ts[recent_tail] = ts_ns[index]
                recent_qty[recent_tail] = qty[index]
                recent_tail += 1
                recent_count += 1
                recent_total += qty[index]
            if emit_geometry and geometry_replay[index]:
                bslot = bid_slot[index]
                aslot = ask_slot[index]
                missing = not (
                    bslot >= 0
                    and aslot >= 0
                    and exists[bslot]
                    and exists[aslot]
                )
                for slot in (bslot, aslot):
                    if slot < 0 or not exists[slot]:
                        continue
                    if missing:
                        lifecycle_ref_complete[slot] = False
                        lifecycle_anomaly[slot] = True
                    before = lifecycle_remaining[slot]
                    if before <= 0 or qty[index] <= 0 or qty[index] > before:
                        lifecycle_anomaly[slot] = True
                    lifecycle_remaining[slot] = before - qty[index]
                    lifecycle_traded[slot] += qty[index]
            for slot in (bid_slot[index], ask_slot[index]):
                if slot < 0 or not exists[slot]:
                    continue
                reduction = qty[index] if qty[index] <= remaining[slot] else remaining[slot]
                remaining[slot] -= reduction
                if resting[slot]:
                    pos = _price_position(prices, order_price[slot])
                    if order_side[slot] == 1:
                        bid_depth[pos] -= reduction
                        bid_total -= reduction
                        _fenwick_add(bid_tree, pos, -reduction)
                    else:
                        ask_depth[pos] -= reduction
                        ask_total -= reduction
                        _fenwick_add(ask_tree, pos, -reduction)
                submit_last_pos[slot] = event_pos[index]
        else:
            slot = order_slot[index]
            if slot >= 0 and exists[slot]:
                if emit_geometry and geometry_replay[index]:
                    before = lifecycle_remaining[slot]
                    if before <= 0 or qty[index] <= 0 or qty[index] > before:
                        lifecycle_anomaly[slot] = True
                    lifecycle_remaining[slot] = before - qty[index]
                    lifecycle_cancelled[slot] += qty[index]
                reduction = qty[index] if qty[index] <= remaining[slot] else remaining[slot]
                remaining[slot] -= reduction
                if resting[slot]:
                    pos = _price_position(prices, order_price[slot])
                    if order_side[slot] == 1:
                        bid_depth[pos] -= reduction
                        bid_total -= reduction
                        _fenwick_add(bid_tree, pos, -reduction)
                    else:
                        ask_depth[pos] -= reduction
                        ask_total -= reduction
                        _fenwick_add(ask_tree, pos, -reduction)
                submit_last_pos[slot] = event_pos[index]

        released = release_slot[index]
        if released >= 0 and exists[released] and remaining[released] > 0 and release_price[released] > 0:
            if resting[released]:
                raise ValueError("episode residual is already resting")
            pos = _price_position(prices, release_price[released])
            order_price[released] = release_price[released]
            resting[released] = True
            change = remaining[released]
            level_side = 0 if order_side[released] == 1 else 1
            if level_side == 0:
                bid_depth[pos] += change
                bid_total += change
                _fenwick_add(bid_tree, pos, change)
                if pos > best_bid_pos:
                    best_bid_pos = pos
            else:
                ask_depth[pos] += change
                ask_total += change
                _fenwick_add(ask_tree, pos, change)
                if best_ask_pos < 0 or pos < best_ask_pos:
                    best_ask_pos = pos
            registered[released] = True
            tail = level_tail[level_side, pos]
            if tail < 0:
                level_head[level_side, pos] = released
            else:
                next_at_level[tail] = released
            level_tail[level_side, pos] = released

        if emit_checkpoints or (capture_post and out > row_start):
            while best_bid_pos >= 0 and bid_depth[best_bid_pos] <= 0:
                best_bid_pos -= 1
            while (
                best_ask_pos >= 0
                and best_ask_pos < price_count
                and ask_depth[best_ask_pos] <= 0
            ):
                best_ask_pos += 1
            if best_ask_pos >= price_count:
                best_ask_pos = -1
        if capture_post and out > row_start:
            best_bid = prices[best_bid_pos] if best_bid_pos >= 0 else -1
            best_ask = prices[best_ask_pos] if best_ask_pos >= 0 else -1
            bq = bid_depth[best_bid_pos] if best_bid_pos >= 0 else 0
            aq = ask_depth[best_ask_pos] if best_ask_pos >= 0 else 0
            complete = best_bid > 0 and best_ask > 0 and bq + aq > 0
            for row in range(row_start, out):
                post_scalar[row, :] = scalar[row, :]
                post_scalar[row, _BEST_BID] = best_bid if best_bid > 0 else _NA_INT
                post_scalar[row, _BEST_ASK] = best_ask if best_ask > 0 else _NA_INT
                post_scalar[row, _BEST_BID_QTY] = bq
                post_scalar[row, _BEST_ASK_QTY] = aq
                post_scalar[row, _BID_TOTAL_QTY] = bid_total
                post_scalar[row, _ASK_TOTAL_QTY] = ask_total
                post_scalar[row, _SPREAD] = best_ask - best_bid if complete else _NA_INT
                post_scalar[row, _PRE_COMPLETE] = 1 if complete else 0
                bcount = 0
                bsum = 0
                cursor = best_bid_pos
                while cursor >= 0 and bcount < top_n:
                    if bid_depth[cursor] > 0:
                        column = 0 if compact_topn else bcount
                        post_bid_prices[row, column] = prices[cursor]
                        post_bid_qty[row, column] = bid_depth[cursor]
                        bsum += bid_depth[cursor]
                        bcount += 1
                    cursor -= 1
                acount = 0
                asum = 0
                cursor = best_ask_pos
                while cursor >= 0 and cursor < price_count and acount < top_n:
                    if ask_depth[cursor] > 0:
                        column = 0 if compact_topn else acount
                        post_ask_prices[row, column] = prices[cursor]
                        post_ask_qty[row, column] = ask_depth[cursor]
                        asum += ask_depth[cursor]
                        acount += 1
                    cursor += 1
                post_bid_count[row] = bcount
                post_ask_count[row] = acount
                post_scalar[row, _BID_TOP_QTY] = bsum
                post_scalar[row, _ASK_TOP_QTY] = asum
                post_floats[row, 0] = (bsum - asum) / (bsum + asum) if bsum + asum else np.nan
                post_floats[row, 1] = (best_ask * bq + best_bid * aq) / (bq + aq) if complete else np.nan
        if emit_checkpoints:
            if best_bid_pos >= 0:
                checkpoints[index, 0] = prices[best_bid_pos]
                checkpoints[index, 1] = bid_depth[best_bid_pos]
                cursor = best_bid_pos - 1
                while cursor >= 0 and bid_depth[cursor] <= 0:
                    cursor -= 1
                if cursor >= 0:
                    checkpoints[index, 2] = prices[cursor]
            else:
                checkpoints[index, 1] = 0
            if best_ask_pos >= 0:
                checkpoints[index, 3] = prices[best_ask_pos]
                checkpoints[index, 4] = ask_depth[best_ask_pos]
                cursor = best_ask_pos + 1
                while cursor < price_count and ask_depth[cursor] <= 0:
                    cursor += 1
                if cursor < price_count:
                    checkpoints[index, 5] = prices[cursor]
            else:
                checkpoints[index, 4] = 0
            if emit_checkpoints >= 2:
                bid_sum = 0
                ask_sum = 0
                count = 0
                cursor = best_bid_pos
                while cursor >= 0 and count < 5:
                    if bid_depth[cursor] > 0:
                        bid_sum += bid_depth[cursor]
                        count += 1
                    cursor -= 1
                if emit_checkpoints == 3:
                    checkpoints[index, 8] = count
                count = 0
                cursor = best_ask_pos
                while cursor >= 0 and cursor < price_count and count < 5:
                    if ask_depth[cursor] > 0:
                        ask_sum += ask_depth[cursor]
                        count += 1
                    cursor += 1
                if emit_checkpoints == 3:
                    checkpoints[index, 9] = count
                checkpoints[index, 6] = bid_sum
                checkpoints[index, 7] = ask_sum

    if emit_geometry:
        for slot in range(order_count):
            conservation = (
                geometry_scalar[slot, _GEOM_SUBMIT_QTY]
                == lifecycle_traded[slot]
                + lifecycle_cancelled[slot]
                + lifecycle_remaining[slot]
            )
            geometry_flags[slot, _GEOM_LIFECYCLE_OBSERVABLE] = (
                conservation
                and lifecycle_remaining[slot] >= 0
                and lifecycle_ref_complete[slot]
                and not lifecycle_anomaly[slot]
            )

    return (
        source,
        leg,
        action_order,
        action_side,
        action_ord,
        action_price,
        scalar,
        floats,
        bid_top_prices,
        bid_top_qty,
        ask_top_prices,
        ask_top_qty,
        bid_top_count,
        ask_top_count,
        post_scalar, post_floats, post_bid_prices, post_bid_qty,
        post_ask_prices, post_ask_qty, post_bid_count, post_ask_count,
        geometry_scalar,
        geometry_flags,
        checkpoints,
    )


_compiled_replay = (
    njit(cache=True, nogil=True)(_compiled_replay_impl)
    if njit is not None
    else _compiled_replay_impl
)


def _topn_lists(values, counts):
    """保持 Python 整数列表与各行有效档数，批量转换数值缓冲。"""
    rows = values.tolist()
    width = values.shape[1]
    for position in np.flatnonzero(counts != width):
        rows[position] = rows[position][:int(counts[position])]
    return rows


def _materialize(
    windows: EventWindows | CanonicalEventBlock,
    events: pd.DataFrame,
    output: tuple[np.ndarray, ...],
    *,
    top_n: int,
    trade_lookback_ms: int,
    columns: tuple[str, ...],
    _column_hashes: dict | None = None,
) -> pd.DataFrame:
    (
        source,
        leg,
        action_order,
        action_side,
        action_ord,
        action_price,
        scalar,
        floats,
        bid_top_prices,
        bid_top_qty,
        ask_top_prices,
        ask_top_qty,
        bid_top_count,
        ask_top_count,
    ) = output[:14]
    selected = events.iloc[source]
    row_count = len(source)
    day = pd.Timestamp(events["ts"].iloc[0]).date().isoformat()
    code = str(events["code"].iloc[0])
    channel = int(events["channel_no"].iloc[0])
    leg_names = np.asarray(("order", "trade_bid", "trade_ask", "cancel"), dtype=object)
    side_names = np.asarray(("", "B", "S"), dtype=object)
    ord_names = np.asarray(("L", "M", "U", ""), dtype=object)
    resolved_action_order = action_order.copy()
    missing_reference = (resolved_action_order == 0) & (leg != 0)
    if np.any(missing_reference):
        bid_reference = selected["bid_id"].to_numpy(dtype=np.int64, copy=False)
        ask_reference = selected["ask_id"].to_numpy(dtype=np.int64, copy=False)
        cancel_reference = selected["order_id"].to_numpy(
            dtype=np.int64,
            copy=False,
        )
        raw_reference = np.where(
            leg == 1,
            bid_reference,
            np.where(leg == 2, ask_reference, cancel_reference),
        )
        resolved_action_order[missing_reference] = raw_reference[
            missing_reference
        ]

    def nullable_int(values: np.ndarray) -> pd.arrays.IntegerArray:
        return pd.arrays.IntegerArray(values.copy(), values == _NA_INT)

    def nullable_bool(values: np.ndarray) -> pd.arrays.BooleanArray:
        return pd.arrays.BooleanArray(values.astype(bool), values < 0)

    if _column_hashes is not None:
        from .formal_exactness import numeric_sequence_column_hashes, constant_string_column_hashes

        for name, value in (("date", day), ("code", code)):
            if name in columns:
                _column_hashes[name] = constant_string_column_hashes(value, row_count)

        for name, values, lengths in (
            ("bid_prices_topn_pre", bid_top_prices, bid_top_count),
            ("bid_qty_topn_pre", bid_top_qty, bid_top_count),
            ("ask_prices_topn_pre", ask_top_prices, ask_top_count),
            ("ask_qty_topn_pre", ask_top_qty, ask_top_count),
        ):
            if name in columns:
                _column_hashes[name] = numeric_sequence_column_hashes(values, lengths)

    def indexed_strings(name, values, codes):
        if _column_hashes is not None:
            from .formal_exactness import dictionary_string_column_hashes
            _column_hashes[name] = dictionary_string_column_hashes(values, codes)
        return np.asarray(values, dtype=object)[codes]

    factories = {
        "date": lambda: [day] * row_count,
        "code": lambda: [code] * row_count,
        "channel_no": lambda: np.full(row_count, channel, dtype=np.int64),
        "seq": lambda: selected["seq"].to_numpy(dtype=np.int64, copy=False),
        "ts": lambda: selected["ts"].to_numpy(copy=False),
        "event_pos": lambda: selected["event_pos"].to_numpy(
            dtype=np.int64, copy=False
        ),
        "etype": lambda: selected["etype"].astype(str).to_numpy(dtype=object),
        "event_leg": lambda: indexed_strings("event_leg", leg_names, leg),
        "action_order_id": lambda: resolved_action_order,
        "action_side": lambda: indexed_strings("action_side", side_names,
            np.where(action_side == 1, 1, np.where(action_side == -1, 2, 0))
        ),
        "ord_type": lambda: indexed_strings("ord_type", ord_names, np.where(action_ord < 0, 3, action_ord)),
        "price_tick": lambda: action_price,
        "qty": lambda: selected["qty"].to_numpy(dtype=np.int64, copy=False),
        "best_bid_tick_pre": lambda: nullable_int(scalar[:, _BEST_BID]),
        "best_ask_tick_pre": lambda: nullable_int(scalar[:, _BEST_ASK]),
        "best_bid_qty_pre": lambda: scalar[:, _BEST_BID_QTY],
        "best_ask_qty_pre": lambda: scalar[:, _BEST_ASK_QTY],
        "bid_topn_count_pre": lambda: bid_top_count,
        "ask_topn_count_pre": lambda: ask_top_count,
        "bid_topn_boundary_pre": lambda: np.where(bid_top_count > 0,
            bid_top_prices[np.arange(row_count), np.minimum(np.maximum(bid_top_count - 1, 0), bid_top_prices.shape[1]-1)], np.nan),
        "ask_topn_boundary_pre": lambda: np.where(ask_top_count > 0,
            ask_top_prices[np.arange(row_count), np.minimum(np.maximum(ask_top_count - 1, 0), ask_top_prices.shape[1]-1)], np.nan),
        "bid_prices_topn_pre": lambda: _topn_lists(bid_top_prices, bid_top_count),
        "bid_qty_topn_pre": lambda: _topn_lists(bid_top_qty, bid_top_count),
        "ask_prices_topn_pre": lambda: _topn_lists(ask_top_prices, ask_top_count),
        "ask_qty_topn_pre": lambda: _topn_lists(ask_top_qty, ask_top_count),
        "bid_depth_topn_pre": lambda: scalar[:, _BID_TOP_QTY],
        "ask_depth_topn_pre": lambda: scalar[:, _ASK_TOP_QTY],
        "bid_depth_total_pre": lambda: scalar[:, _BID_TOTAL_QTY],
        "ask_depth_total_pre": lambda: scalar[:, _ASK_TOTAL_QTY],
        "spread_ticks_pre": lambda: nullable_int(scalar[:, _SPREAD]),
        "same_best_qty_pre": lambda: scalar[:, _SAME_BEST_QTY],
        "opponent_best_qty_pre": lambda: scalar[:, _OPP_BEST_QTY],
        "same_depth_topn_pre": lambda: scalar[:, _SAME_TOP_QTY],
        "opponent_depth_topn_pre": lambda: scalar[:, _OPP_TOP_QTY],
        "book_imbalance_pre": lambda: floats[:, 0],
        "microprice_tick_pre": lambda: floats[:, 1],
        "price_level_qty_pre": lambda: scalar[:, _LEVEL_QTY],
        "qty_ahead_pre": lambda: nullable_int(scalar[:, _QTY_AHEAD]),
        "last_trade_side_pre": lambda: np.where(
            scalar[:, _LAST_DIRECTION] > 0,
            "B",
            np.where(scalar[:, _LAST_DIRECTION] < 0, "S", ""),
        ),
        "last_trade_direction_pre": lambda: scalar[:, _LAST_DIRECTION],
        "last_trade_qty_pre": lambda: scalar[:, _LAST_QTY],
        "recent_trade_count_pre": lambda: scalar[:, _RECENT_COUNT],
        "recent_trade_qty_pre": lambda: scalar[:, _RECENT_QTY],
        "trade_intensity_pre": lambda: scalar[:, _RECENT_QTY].astype(np.float64)
        / (trade_lookback_ms / 1000.0),
        "pre_state_complete_pre": lambda: pd.array(
            scalar[:, _PRE_COMPLETE].astype(bool), dtype="boolean"
        ),
        "ref_complete_pre": lambda: pd.array(
            scalar[:, _REF_COMPLETE].astype(bool), dtype="boolean"
        ),
        "amount_reference_price_tick_pre": lambda: nullable_int(
            scalar[:, _AMOUNT_REF]
        ),
        "amount_reference_reason_pre": lambda: indexed_strings("amount_reference_reason_pre",
            _AMOUNT_REASONS, scalar[:, _AMOUNT_REASON]),
        "count_eligible_pre": lambda: nullable_bool(scalar[:, _COUNT_ELIGIBLE]),
        "qty_eligible_pre": lambda: nullable_bool(scalar[:, _QTY_ELIGIBLE]),
        "amount_eligible_pre": lambda: nullable_bool(
            scalar[:, _AMOUNT_ELIGIBLE]
        ),
    }
    if 'trade_price_tick' in columns or 'trade_direction' in columns:
        from .replay_options import _execution_fields_from_source
        execution_price, execution_direction = _execution_fields_from_source(events,selected)
        factories['trade_price_tick'] = lambda: execution_price
        factories['trade_direction'] = lambda: execution_direction
    result = pd.DataFrame(
        {name: factories[name]() for name in columns},
        columns=columns,
    )
    result.attrs["event_prestate_schema_version"] = "event_prestate_v1"
    result.attrs["source_event_order_proven"] = True
    result.attrs["window"] = windows.window_spec.output_token
    result.attrs["factor_window_id"] = windows.window_spec.window_id
    result.attrs["factor_window_spec_hash"] = windows.window_spec.spec_hash
    result.attrs["top_n"] = int(top_n)
    result.attrs["trade_lookback_ms"] = int(trade_lookback_ms)
    result.attrs["fifo_queue_schema_version"] = "fifo_queue_v1"
    from snapshot.order_semantics import carry_order_semantics
    carry_order_semantics(events, result)
    return result
