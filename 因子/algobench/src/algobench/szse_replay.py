"""深市初始撮合余量发布回放；由显式入口启用。"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import hashlib

from .paths import ensure_reuse_paths
ensure_reuse_paths()
from snapshot.orderbook import OrderBook
from snapshot.sse_orderbook import passive_priority_conflicts
from .visible_order_flow import szse_initial_processing, szse_visible_tables

REPLAY_VERSION = 'szse-matching-episodes-v1'
TEMPORAL_STATE_CONTRACT = 'post-event-hold-grid-lag-v1'


def replay_source_identity(events):
    """绑定实际原生整数、源时刻和订单字段，不能把旧计划用于另一份输入。"""
    frame = events if events.seq.is_monotonic_increasing else events.sort_values('seq', kind='stable')
    kinds = frame.etype.map({'order': 1, 'trade': 2, 'cancel': 3}).to_numpy(np.int8)
    digest = hashlib.sha256(kinds.tobytes())
    digest.update(pd.to_datetime(frame.ts).to_numpy(dtype='datetime64[ns]').astype(np.int64).tobytes())
    digest.update(str(frame.code.iloc[0]).split('.')[0].zfill(6).encode('ascii'))
    for name in ('channel_no', 'seq', 'qty', 'price_tick', 'order_id', 'bid_id', 'ask_id'):
        values = frame[name].fillna(0).to_numpy(np.int64).copy()
        if name in ('bid_id', 'ask_id'):
            values[kinds != 2] = 0
        elif name == 'order_id':
            values[kinds == 2] = 0
        elif name == 'price_tick':
            values[kinds == 3] = 0
        digest.update(values.tobytes())
    sides = frame.side.map({'B': 1, 'S': -1}).fillna(0).to_numpy(np.int8)
    sides[kinds != 1] = 0
    types = frame.ord_type.map({'L': 1, 'M': 2, 'U': 3}).fillna(0).to_numpy(np.int8)
    types[kinds != 1] = 0
    digest.update(sides.tobytes()); digest.update(types.tobytes())
    return digest.hexdigest()


def original_accelerator_frame(windows, serial, *, top_n=5, trade_lookback_ms=1000,
                               emitted_event_legs=('order','trade_bid','trade_ask','cancel')):
    """原B输入沿用加速前态，并与后态回放同时产生的前态逐值精确核对。"""
    from .event_prestate_accel import build_event_prestate_accelerated
    from .replay_options import ReplayOptions
    if windows.canonical_block is None:raise ValueError('accelerator certification requires canonical events')
    block=windows.canonical_block
    accelerated=build_event_prestate_accelerated(windows,block.frame.iloc[block.replay_positions],
        top_n=top_n,trade_lookback_ms=trade_lookback_ms,event_prestate_columns=tuple(serial.columns),
        emitted_event_legs=tuple(emitted_event_legs), replay_options=ReplayOptions())
    if accelerated is None:raise ValueError('original accelerator unavailable for exactness certification')
    accelerated.attrs=serial.attrs.copy()
    try:pd.testing.assert_frame_equal(accelerated,serial,check_exact=True)
    except AssertionError:
        columns=[column for column in accelerated if column not in serial or not accelerated[column].equals(serial[column])]
        raise ValueError('original accelerator parity differs: '+str(columns)) from None
    return accelerated,dict(passed=True,rows=len(serial),column_count=len(serial.columns))


@dataclass
class ReplayPlan:
    orders: dict
    classifications: dict
    diagnostics: dict
    market_prices: dict = field(default_factory=dict)
    closure_proofs: dict = field(default_factory=dict)
    closure_diagnostics: dict = field(default_factory=dict)
    source_identity: str = ''
    source_day: str = ''
    cutoff_exclusive: object = None

    @classmethod
    def from_events(cls, events, *, cutoff=None):
        """复用规范事件中的三表字段，不增加取数或持久缓存。"""
        source = events.rename(columns={"ts": "data_time"}).copy(deep=False)
        source = source.assign(price=source.price_tick.to_numpy(np.float64) / 10000.)
        frames = [source.loc[source.etype.eq(kind)].copy() for kind in ("order", "trade", "cancel")]
        day = pd.Timestamp(source.data_time.iloc[0]).date().isoformat()
        return cls.from_tables(*frames, day=day, cutoff=cutoff)

    def with_channel_closures(self, evidence):
        """后续同频道原生消息认证块已闭合，不推测缺失的成交。"""
        from dataclasses import replace
        if evidence.source_diagnostics.get('source_day') != self.source_day:
            raise ValueError('closure evidence date differs from replay source date')
        evidence_cutoff = evidence.source_diagnostics.get('cutoff_exclusive')
        if evidence_cutoff is None or self.cutoff_exclusive is None or pd.Timestamp(evidence_cutoff) > self.cutoff_exclusive:
            raise ValueError('closure evidence exceeds the replay cutoff')
        classifications = dict(self.classifications)
        proofs = dict(self.closure_proofs)
        terminal = [oid for oid, row in classifications.items() if row.terminal_incomplete]
        candidate_count = len(terminal) + len(proofs)
        released = int(self.closure_diagnostics.get("terminal_released_quantity", 0))
        for oid in terminal:
            order = self.orders[oid]
            witness = evidence.successor(int(order.channel_no), int(order.initial_end_seq), oid)
            if witness is None:
                continue
            row = classifications[oid]
            remaining = int(row.original_quantity) - int(row.initial_quantity)
            classifications[oid] = row._replace(terminal_incomplete=False,
                has_visible_add=not row.automatic and remaining > 0,
                published_remainder=remaining if not row.automatic else 0)
            proofs[oid] = int(witness)
            released += remaining if not row.automatic else 0
        counts = dict(terminal_candidates=candidate_count, terminal_closed=len(proofs),
            terminal_unclosed=candidate_count - len(proofs), terminal_released_quantity=released,
            terminal_unpublished_quantity=sum(int(classifications[oid].original_quantity)
                - int(classifications[oid].initial_quantity) for oid in terminal if oid not in proofs))
        return replace(self, classifications=classifications, closure_proofs=proofs, closure_diagnostics=counts)

    @classmethod
    def from_tables(cls, order, trade, cancel, *, day, cutoff=None):
        from snapshot.events import build_event_stream
        source = build_event_stream(order, trade, cancel).rename(columns={'evtype': 'etype', 'price_i': 'price_tick'})
        identity = replay_source_identity(source)
        boundary = pd.Timestamp(day+' 09:35:00') if cutoff is None else pd.Timestamp(cutoff)
        initial = szse_initial_processing(order, trade, cancel, day=day, cutoff=cutoff)
        unknown = initial.attrs['trade_messages_with_unknown_order_reference']
        if unknown:
            return cls({int(r.order_id):r for r in initial.itertuples(index=False)}, {},
                       dict(unknown_trade_references=unknown), source_identity=identity,
                       source_day=day, cutoff_exclusive=boundary)
        visible = szse_visible_tables(order, trade, cancel, day=day, anomalies='automatic', cutoff=cutoff)
        by_id = initial.set_index('order_id')
        execution_prices = np.rint(trade.price.to_numpy(np.float64)*10000).astype(np.int64)
        bid_limits = np.rint(trade.bid_id.map(by_id.price).to_numpy(np.float64)*10000).astype(np.int64)
        ask_limits = np.rint(trade.ask_id.map(by_id.price).to_numpy(np.float64)*10000).astype(np.int64)
        violations = (trade.bid_id.map(by_id.ord_type).eq('L').to_numpy() & (execution_prices > bid_limits))
        violations |= (trade.ask_id.map(by_id.ord_type).eq('L').to_numpy() & (execution_prices < ask_limits))
        visible.diagnostics['limit_price_violations'] = int(violations.sum())
        sequence=initial.set_index('order_id').seq
        active=np.where(trade.bid_id.map(sequence).to_numpy()>trade.ask_id.map(sequence).to_numpy(),
                        trade.bid_id.to_numpy(np.int64),trade.ask_id.to_numpy(np.int64))
        market_ids=set(initial.loc[initial.ord_type.eq('M'),'order_id'])
        chosen=np.isin(active,list(market_ids))
        from snapshot.sessions import continuous_time_mask
        chosen &= continuous_time_mask(trade.data_time).to_numpy()
        fills=pd.DataFrame(dict(order_id=active[chosen],price=trade.price.to_numpy()[chosen]))
        market_prices={int(oid):int(round(float(price)*10000))
                       for oid,price in fills.groupby('order_id',sort=False).price.first().items()}
        visible.diagnostics['resting_market_price_inference_mismatches']=sum(
            int(r.order_id) in market_ids and bool(r.has_visible_add)
            and market_prices.get(int(r.order_id),0)!=int(r.resting_price_tick)
            for r in visible.classifications.itertuples(index=False))
        return cls({int(r.order_id):r for r in initial.itertuples(index=False)},
            {int(r.order_id):r for r in visible.classifications.itertuples(index=False)},
            visible.diagnostics,market_prices, source_identity=identity,
            source_day=day, cutoff_exclusive=boundary)


@dataclass(frozen=True)
class ChannelClosureEvidence:
    channels: dict
    source_diagnostics: dict = field(default_factory=dict)

    @classmethod
    def from_tables(cls, order, trade, cancel, *, cutoff=None):
        """保留频道原生身份；其他股票的消息同样能够提供闭合证明。"""
        times = pd.concat([pd.to_datetime(frame.data_time) for frame in (order, trade, cancel)], ignore_index=True)
        if times.isna().any() or len(times.dt.normalize().unique()) > 1:
            raise ValueError('closure evidence requires one valid trading date')
        day = times.iloc[0].normalize() if len(times) else None
        boundary = (day + pd.Timedelta(hours=9,minutes=35)) if day is not None and cutoff is None else pd.Timestamp(cutoff) if cutoff is not None else None
        if day is not None and not day < boundary <= day + pd.Timedelta(days=1):
            raise ValueError('closure cutoff must lie within the source date')
        if boundary is not None and times.ge(boundary).any():
            raise ValueError('closure evidence reaches the exclusive cutoff')
        channels = {}
        frames = []
        for frame, kind in ((order, 'order'), (trade, 'trade'), (cancel, 'cancel')):
            is_trade = kind == 'trade'
            frames.append(pd.DataFrame(dict(channel=frame.channel_no.to_numpy(np.int64),
                seq=frame.seq.to_numpy(np.int64),
                code=frame.code.astype(str).to_numpy(), kind=kind,
                bid=frame.bid_id.to_numpy(np.int64) if is_trade else np.zeros(len(frame), np.int64),
                ask=frame.ask_id.to_numpy(np.int64) if is_trade else np.zeros(len(frame), np.int64))))
        native = pd.concat(frames, ignore_index=True)
        duplicated = native.duplicated(["channel", "seq"], keep=False)
        diagnostics = dict(identical_duplicate_rows=0, source_day=day.date().isoformat() if day is not None else '',
            cutoff_exclusive=boundary.isoformat() if boundary is not None else None)
        if duplicated.any():
            conflicts = native.loc[duplicated].copy()
            identities, payloads = {}, {}
            offset = 0
            for frame in (order, trade, cancel):
                positions = np.flatnonzero(duplicated.iloc[offset:offset+len(frame)].to_numpy())
                if len(positions):
                    hashes = pd.util.hash_pandas_object(frame.iloc[positions], index=False).to_numpy(np.uint64)
                    identities.update({int(offset+pos): int(value) for pos, value in zip(positions, hashes)})
                    payloads.update({int(offset+pos): frame.iloc[int(pos)] for pos in positions})
                offset += len(frame)
            conflicts['payload_hash'] = np.asarray([identities[int(pos)] for pos in conflicts.index], np.uint64)
            groups = conflicts.groupby(['channel', 'seq'], sort=False)
            details = dict(rows=int(duplicated.sum()), identities=groups.ngroups,
                cross_security_identities=int(groups.code.nunique().gt(1).sum()),
                mixed_kind_identities=int(groups.kind.nunique().gt(1).sum()),
                conflicting_payload_identities=sum(not all(payloads[int(group.index[0])].equals(payloads[int(pos)])
                    for pos in group.index) for _, group in groups),
                channels=int(conflicts.channel.nunique()))
            if any(details[key] for key in ('cross_security_identities', 'mixed_kind_identities', 'conflicting_payload_identities')):
                raise ValueError("native channel sequence contains conflicting messages: " + str(details))
            diagnostics['identical_duplicate_rows'] = int(native.duplicated(['channel', 'seq']).sum())
            native = native.drop_duplicates(['channel', 'seq'], keep='first')
        for channel, frame in native.groupby("channel", sort=False):
            values = frame.sort_values("seq", kind="stable")[["seq", "bid", "ask"]].to_numpy(np.int64)
            values.setflags(write=False)
            channels[int(channel)] = values
        return cls(channels, diagnostics)

    def successor(self, channel, end_seq, order_id):
        values = self.channels.get(int(channel))
        if values is None:
            return None
        position = int(np.searchsorted(values[:, 0], int(end_seq), side="right"))
        while position < len(values):
            seq, bid, ask = values[position]
            if int(order_id) not in (int(bid), int(ask)):
                return int(seq)
            position += 1
        return None


class SZSEReplayBook(OrderBook):
    """保留原始委托账本，仅按版本控制公开深度的发布时间。"""

    def __init__(self, plan, *, fix_a=True, fix_c=True, validate=True, sample_limit=5):
        super().__init__(strict=False)
        self.plan, self.fix_a, self.fix_c = plan, fix_a, fix_c
        self.validate, self.sample_limit = validate, sample_limit
        self.queues = {}
        self.counts, self.samples = Counter(), defaultdict(list)
        self.current = None
        self.pending = {}
        self.executed, self.cancelled = Counter(), Counter()
        self.published_prices = {}
        self.post_rows = []
        self.market_best_seconds = Counter()
        self.market_resting = set()
        self.last_ts = None
        self.entry_quotes = {}
        self.capture_checkpoints = False
        self.checkpoints = []

    def note(self, kind, **details):
        self.counts[kind] += 1
        if len(self.samples[kind]) < self.sample_limit:
            self.samples[kind].append(dict(seq=int(self.current.seq), **details))

    def begin_event(self, event):
        if self.last_ts is not None and self.market_resting:
            seconds = max(0., (pd.Timestamp(event.ts)-self.last_ts).total_seconds())
            best = {side:self.best_price(side) for side in ('B','S')}
            for oid in self.market_resting:
                state = self.orders[oid]
                if state.remaining > 0 and state.price_i == best[state.side]:
                    self.market_best_seconds[oid] += seconds
        self.last_ts = pd.Timestamp(event.ts)
        self.current = event
        from snapshot.sessions import is_continuous_time
        self.continuous = is_continuous_time(event.ts)

    def _queue(self, oid):
        state = self.orders[oid]
        if state.resting and state.remaining > 0:
            self.queues.setdefault((state.side, state.price_i), deque()).append(oid)
            self.published_prices[oid] = state.price_i

    def apply_order(self, order_id, side, price_i, qty, ord_type='L'):
        oid = int(order_id)
        meta = self.plan.orders[oid]
        own, opposite = self.best_price(side), self.best_price('S' if side == 'B' else 'B')
        self.entry_quotes[oid] = (own, opposite)
        continuous = self.continuous
        classification = self.plan.classifications.get(oid)
        deferred = continuous and ord_type == 'L' and self.fix_a and meta.initial_quantity > 0 and classification is not None
        super().apply_order(oid, side, price_i, qty, 'M' if deferred else ord_type)
        self.orders[oid].ord_type = ord_type
        if ord_type == 'U' and own is None:
            self.orders[oid].price_i = 0
        self._queue(oid)
        if continuous and (meta.initial_quantity > 0 or ord_type == 'M') and classification is not None:
            end = int(meta.initial_end_seq)
            removed = classification.removed_cancel_seq
            if pd.notna(removed):
                end = max(end, int(removed))
            self.pending[oid] = (end, classification)

    def apply_trade(self, bid_id, ask_id, qty):
        bid_id, ask_id, qty = int(bid_id), int(ask_id), int(qty)
        event = self.current
        if self.continuous:
            b, a = self.plan.orders.get(bid_id), self.plan.orders.get(ask_id)
            if b is None or a is None:
                if self.validate:
                    self.note('unknown_trade_reference', bid_id=bid_id, ask_id=ask_id)
            else:
                active, passive, side = (b,a,'S') if b.seq > a.seq else (a,b,'B')
                if self.validate:
                    for kind in passive_priority_conflicts(self, int(passive.order_id), side, int(event.price_tick)):
                        self.note(kind, order_id=int(passive.order_id), price=int(event.price_tick))
                    state = self.orders.get(int(passive.order_id))
                    if state is not None and (state.side != side or state.remaining < qty):
                        self.note('passive_side_quantity', order_id=int(passive.order_id))
                    if active.ord_type == 'L':
                        limit = int(round(float(active.price)*10000))
                        if (side == 'S' and event.price_tick > limit) or (side == 'B' and event.price_tick < limit):
                            self.note('active_limit_price', order_id=int(active.order_id))
        elif self.validate:
            for oid,side in ((bid_id,'B'),(ask_id,'S')):
                state = self.orders.get(oid)
                if state is None:
                    self.note('call_unknown_order_reference',order_id=oid)
                    continue
                if (side == 'B' and state.price_i < event.price_tick) or (side == 'S' and state.price_i > event.price_tick):
                    self.note('call_limit_price',order_id=oid)
                for kind in passive_priority_conflicts(self,oid,side,int(state.price_i)):
                    self.note('call_'+kind,order_id=oid)
        self.executed[bid_id] += qty
        self.executed[ask_id] += qty
        super().apply_trade(bid_id, ask_id, qty)

    def apply_cancel(self, order_id, qty):
        self.cancelled[int(order_id)] += int(qty)
        super().apply_cancel(order_id, qty)

    def finish_event(self):
        """返回本事件新发布的订单，供共用深度/FIFO索引同步。"""
        changed = []
        seq = int(self.current.seq)
        for oid, (end, classification) in tuple(self.pending.items()):
            if seq < end:
                continue
            del self.pending[oid]
            state = self.orders[oid]
            publish = not classification.terminal_incomplete and not classification.automatic
            publish &= state.remaining > 0
            publish &= state.ord_type == 'L' and self.fix_a or state.ord_type == 'M' and self.fix_c
            if publish:
                state.price_i = (int(round(float(self.plan.orders[oid].price)*10000))
                    if state.ord_type == 'L' else self.plan.market_prices.get(oid,0))
                if state.price_i > 0:
                    state.resting = True
                    self._add_level(state.side, state.price_i, state.remaining)
                    self._queue(oid)
                    changed.append(oid)
                    if state.ord_type == 'M':
                        self.market_resting.add(oid)
                elif self.validate:
                    self.note('unresolved_residual_price', order_id=oid)
        if self.validate and self.continuous and not self.pending:
            bid, ask = self.best_price('B'), self.best_price('S')
            if bid is not None and ask is not None and bid >= ask:
                self.note('crossed_after_closed_event', bid=bid, ask=ask)
        if self.capture_checkpoints:
            row = []
            for side in ('B', 'S'):
                prices, qty = self.depth(side, 2)
                row.extend((prices[0] if prices else -1, qty[0] if qty else 0,
                            prices[1] if len(prices)>1 else -1))
            self.checkpoints.append((pd.Timestamp(self.current.ts).value, seq, row))
        return changed

    def finalize(self, *, end):
        if self.last_ts is not None:
            from types import SimpleNamespace
            self.begin_event(SimpleNamespace(ts=pd.Timestamp(end)))
        conservation = []
        for oid, meta in self.plan.orders.items():
            state = self.orders.get(oid)
            live = state.remaining if state is not None else 0
            if int(meta.qty) != self.executed[oid] + self.cancelled[oid] + live:
                conservation.append(oid)
        return dict(version=REPLAY_VERSION, fix_a=self.fix_a, fix_c=self.fix_c,
            counts=dict(self.counts), samples=dict(self.samples),
            conservation_violations=len(conservation), conservation_sample=conservation[:5],
            source_orders=len(self.plan.orders), source_quantity=sum(int(r.qty) for r in self.plan.orders.values()),
            traded_legs_quantity=sum(self.executed.values()), cancelled_quantity=sum(self.cancelled.values()),
            final_resting_quantity=sum(s.remaining for s in self.orders.values() if s.resting),
            final_unrested_quantity=sum(s.remaining for s in self.orders.values() if not s.resting),
            missing_refs=self.missing_refs, market_best_seconds=dict(self.market_best_seconds))


@contextmanager
def replay_context(plan, *, fix_a, fix_c, post_state=False, certify_original=False):
    """显式替换本次引擎的前态入口；退出后恢复所有函数。"""
    from unittest.mock import patch
    from contextlib import ExitStack
    from . import (event_prestate, formal_engine, formal_window_states_v2,
                   formal_event_replay, formal_open5m_observation, depth_match_panel, algorithm_purpose_factors)
    native = event_prestate.build_event_prestate
    from .replay_options import ReplayOptions, MATCHING_EPISODES_REPLAY, LIMIT_EPISODES_REPLAY, ORIGINAL_REPLAY
    options = ReplayOptions(MATCHING_EPISODES_REPLAY if fix_c else
        LIMIT_EPISODES_REPLAY if fix_a else ORIGINAL_REPLAY, post_state)
    books = []
    def build(*args, **kwargs):
        book = SZSEReplayBook(plan, fix_a=fix_a, fix_c=fix_c, validate=False)
        books.append(book)
        kwargs.update(accelerated=False, _replay_book=book, _capture_post=post_state, replay_options=options)
        result=native(*args, **kwargs)
        if certify_original:
            if fix_a or fix_c:raise ValueError('original certification requires the original book')
            windows=args[0] if args else kwargs['windows']
            result,book.original_accelerator_parity=original_accelerator_frame(windows,result,
                top_n=int(kwargs.get('top_n',5)),trade_lookback_ms=int(kwargs.get('trade_lookback_ms',1000)),
                emitted_event_legs=kwargs.get('emitted_event_legs') or ('order','trade_bid','trade_ask','cancel'))
        return result
    original_window = formal_window_states_v2.build_window_states_v2
    original_grid = formal_open5m_observation.grid_from_causal_quote_rows
    original_depth = depth_match_panel.project_depth_match_events
    original_cancel_association = algorithm_purpose_factors._cancel_price_association
    def window(frame, **kwargs):
        if post_state:
            kwargs['_temporal_quote_rows'] = frame.attrs['szse_post_state_frame'].frame
        return original_window(frame, **kwargs)
    def grid(rows, **kwargs):
        holder = rows.attrs.get('szse_post_state_frame')
        if post_state and holder is not None:
            post = holder.frame.drop_duplicates('event_pos').set_index('event_pos')
            rows = post.loc[rows.event_pos].reset_index()
        return original_grid(rows, **kwargs)
    def cancel_association(lifecycle,frame,**kwargs):
        if post_state:
            kwargs['_endpoint_quote_rows']=frame.attrs['szse_post_state_frame'].frame
        return original_cancel_association(lifecycle,frame,**kwargs)
    def depth_replay(windows, *, top_n, event_prestate_columns, emitted_event_legs,
                     include_future=False, numeric_order_prestate=False, **kwargs):
        from .event_prestate_accel import CompactDepthCheckpoints
        book = SZSEReplayBook(plan, fix_a=fix_a, fix_c=fix_c, validate=False)
        book.capture_checkpoints = True
        pre = native(windows, top_n=top_n, projected_columns=event_prestate_columns,
            emitted_event_legs=emitted_event_legs, accelerated=False, _replay_book=book, replay_options=options)
        times = np.asarray([r[0] for r in book.checkpoints], dtype=np.int64)
        seq = np.asarray([r[1] for r in book.checkpoints], dtype=np.int64)
        states = np.asarray([r[2] for r in book.checkpoints], dtype=np.int64)
        return pre, CompactDepthCheckpoints(times, seq, states)
    def depth(events, **kwargs):
        kwargs['compact'] = False
        return original_depth(events, **kwargs)
    with ExitStack() as stack:
        stack.enter_context(patch.object(formal_engine, 'build_event_prestate', build))
        stack.enter_context(patch.object(formal_event_replay, 'build_event_prestate', build))
        stack.enter_context(patch.object(formal_window_states_v2, 'build_window_states_v2', window))
        stack.enter_context(patch.object(formal_open5m_observation, 'grid_from_causal_quote_rows', grid))
        stack.enter_context(patch.object(algorithm_purpose_factors, '_cancel_price_association', cancel_association))
        stack.enter_context(patch.object(depth_match_panel, 'build_event_prestate_with_depth_accelerated', depth_replay))
        stack.enter_context(patch.object(depth_match_panel, 'project_depth_match_events', depth))
        yield books
