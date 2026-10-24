"""深市初始撮合余量发布回放；由显式入口启用。"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import hashlib

from ..orderbook import OrderBook
from ..sse_orderbook import passive_priority_conflicts
from .visible import szse_initial_processing, szse_visible_tables
from ..events import datetime_series

REPLAY_VERSION = 'szse-matching-episodes-v1'
TEMPORAL_STATE_CONTRACT = 'post-event-hold-grid-lag-v1'


def replay_source_identity(events):
    """绑定实际原生整数、源时刻和订单字段，不能把旧计划用于另一份输入。"""
    frame = events if events.seq.is_monotonic_increasing else events.sort_values('seq', kind='stable')
    kinds = frame.etype.map({'order': 1, 'trade': 2, 'cancel': 3}).to_numpy(np.int8)
    digest = hashlib.sha256(kinds.tobytes())
    digest.update(datetime_series(frame.ts).to_numpy(dtype='datetime64[ns]').astype(np.int64).tobytes())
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




def _tables_from_events(events, *, project_source_tables=False):
    source = events.rename(columns={"ts": "data_time"}).copy(deep=False)
    source = source.assign(price=source.price_tick.to_numpy(np.float64) / 10000.)
    if project_source_tables:
        from ..io import TABLE_COLUMNS
        frames = [source.loc[source.etype.eq(kind),
            [column for column in TABLE_COLUMNS[kind] if column in source]].copy()
            for kind in ("order", "trade", "cancel")]
    else:
        frames = [source.loc[source.etype.eq(kind)].copy() for kind in ("order", "trade", "cancel")]
    day = pd.Timestamp(source.data_time.iloc[0]).date().isoformat()
    return frames, day, events.rename(columns={'etype': 'evtype', 'price_tick': 'price_i'})


def initial_queue_evidence(events):
    """Project the historical default queue fields through the same numeric classifier."""
    from .visible_numeric import numeric_visible_evidence
    frames, day, native = _tables_from_events(events, project_source_tables=True)
    initial = szse_initial_processing(*frames, day=day)
    if initial.empty or initial.attrs['trade_messages_with_unknown_order_reference']:
        return None
    numeric = numeric_visible_evidence(initial, *frames, native, terminal_contract=None,
        observable_immediate=False, ambiguous_automatic=True)
    if numeric is None:
        return None
    from .visible import _validate_visible_quantity_accounting
    evidence = numeric['evidence']
    visible = evidence.loc[~(evidence.visible_quantity.eq(0) & evidence.automatic), 'visible_quantity']
    if visible.le(0).any():
        raise ValueError('unclassified zero visible quantity cannot enter factor orders')
    order, trade, cancel = frames
    removed = cancel.seq.isin(set(evidence.removed_cancel_seq.dropna().astype('int64')))
    diagnostics = dict(original_quantity=int(order.qty.sum()), visible_quantity=int(visible.sum()),
        removed_quantity=int(order.qty.sum()) - int(visible.sum()),
        original_cancel_quantity=int(cancel.qty.sum()),
        visible_cancel_quantity=int(cancel.loc[~removed, 'qty'].sum()),
        removed_cancel_quantity=int(cancel.loc[removed, 'qty'].sum()),
        trade_quantity=int(trade.qty.sum()), source_live_quantity=numeric['source_live_quantity'],
        cutoff_unpublished_quantity=int((evidence.original_quantity - evidence.initial_quantity)
            .loc[evidence.terminal_incomplete].sum()))
    _validate_visible_quantity_accounting(diagnostics, evidence)
    result = evidence[['initial_quantity', 'has_visible_add']].copy()
    result.attrs['queue_projection_contract'] = 'legacy-default-initial-queue-v1'
    return result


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
    terminal_price_proofs: dict = field(default_factory=dict)

    @classmethod
    def from_events(cls, events, *, cutoff=None, cancel_classification=None,
                    terminal_closure=None, project_source_tables=False):
        """复用规范事件中的三表字段，不增加取数或持久缓存。"""
        frames, day, native = _tables_from_events(events,
            project_source_tables=project_source_tables)
        return cls.from_tables(*frames, day=day, cutoff=cutoff,
            cancel_classification=cancel_classification, terminal_closure=terminal_closure,
            _source_events=native)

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
        candidate_count = len(terminal) + len(proofs) + len(self.terminal_price_proofs)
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
        closed_count = len(proofs) + len(self.terminal_price_proofs)
        counts = dict(terminal_candidates=candidate_count, terminal_closed=closed_count,
            terminal_unclosed=candidate_count - closed_count, terminal_released_quantity=released,
            terminal_unpublished_quantity=sum(int(classifications[oid].original_quantity)
                - int(classifications[oid].initial_quantity) for oid in terminal if oid not in proofs))
        if self.terminal_price_proofs:
            counts['terminal_price_closed'] = len(self.terminal_price_proofs)
        return replace(self, classifications=classifications, closure_proofs=proofs, closure_diagnostics=counts)

    @classmethod
    def from_tables(cls, order, trade, cancel, *, day, cutoff=None, cancel_classification=None,
                    terminal_closure=None, _source_events=None):
        from ..events import build_event_stream
        native = build_event_stream(order, trade, cancel) if _source_events is None else _source_events
        source = native.rename(columns={'evtype': 'etype', 'price_i': 'price_tick'})
        identity = replay_source_identity(source)
        boundary = pd.Timestamp(day+' 09:35:00') if cutoff is None else pd.Timestamp(cutoff)
        initial = szse_initial_processing(order, trade, cancel, day=day, cutoff=cutoff)
        unknown = initial.attrs['trade_messages_with_unknown_order_reference']
        if unknown:
            return cls({int(r.order_id):r for r in initial.itertuples(index=False)}, {},
                       dict(unknown_trade_references=unknown), source_identity=identity,
                       source_day=day, cutoff_exclusive=boundary)
        visible = szse_visible_tables(order, trade, cancel, day=day,
            anomalies='automatic', cutoff=cutoff, cancel_classification=cancel_classification,
            terminal_closure=terminal_closure, _initial_processing=initial, _source_events=native)
        execution_prices = np.rint(trade.price.to_numpy(np.float64)*10000).astype(np.int64)
        index = pd.Index(initial.order_id)
        bids, asks = index.get_indexer(trade.bid_id), index.get_indexer(trade.ask_id)
        try:
            prices = initial.price.to_numpy(np.float64)
            finite_prices = (np.isfinite(prices).all()
                and np.all(np.abs(prices) < np.iinfo(np.int64).max // 10000))
        except (TypeError, ValueError):
            finite_prices = False
        if np.all(bids >= 0) and np.all(asks >= 0) and finite_prices:
            # 已知引用共享整数位置，价格转换保持足够的int64安全范围。
            limits = np.rint(prices*10000).astype(np.int64)
            limited = initial.ord_type.eq('L').to_numpy()
            violations = ((limited[bids] & (execution_prices > limits[bids]))
                | (limited[asks] & (execution_prices < limits[asks])))
            sequences = initial.seq.to_numpy(np.int64)
            active = np.where(sequences[bids] > sequences[asks],
                trade.bid_id.to_numpy(np.int64), trade.ask_id.to_numpy(np.int64))
        else:
            by_id = initial.set_index('order_id')
            bid_limits = np.rint(trade.bid_id.map(by_id.price).to_numpy(np.float64)*10000).astype(np.int64)
            ask_limits = np.rint(trade.ask_id.map(by_id.price).to_numpy(np.float64)*10000).astype(np.int64)
            violations = (trade.bid_id.map(by_id.ord_type).eq('L').to_numpy() & (execution_prices > bid_limits))
            violations |= (trade.ask_id.map(by_id.ord_type).eq('L').to_numpy() & (execution_prices < ask_limits))
            sequence=by_id.seq
            active=np.where(trade.bid_id.map(sequence).to_numpy()>trade.ask_id.map(sequence).to_numpy(),
                            trade.bid_id.to_numpy(np.int64),trade.ask_id.to_numpy(np.int64))
        visible.diagnostics['limit_price_violations'] = int(violations.sum())
        market_ids=set(initial.loc[initial.ord_type.eq('M'),'order_id'])
        chosen=np.isin(active,list(market_ids))
        from ..sessions import continuous_time_mask
        chosen &= continuous_time_mask(trade.data_time).to_numpy()
        market_orders, execution_values = active[chosen], trade.price.to_numpy()[chosen]
        if execution_values.dtype.kind in 'fiub' and np.isfinite(execution_values).all():
            first = np.sort(np.unique(market_orders, return_index=True)[1])
            market_prices = {int(market_orders[position]):
                int(round(float(execution_values[position])*10000)) for position in first}
        else:
            # 可空及非数值价格保留分组first的跳空与错误语义。
            fills=pd.DataFrame(dict(order_id=market_orders,price=execution_values))
            market_prices={int(oid):int(round(float(price)*10000))
                for oid,price in fills.groupby('order_id',sort=False).price.first().items()}
        resting = visible.classifications.loc[visible.classifications.has_visible_add
            & visible.classifications.order_id.isin(market_ids), ['order_id', 'resting_price_tick']]
        visible.diagnostics['resting_market_price_inference_mismatches']=sum(
            market_prices.get(int(oid),0)!=int(price) for oid,price in resting.itertuples(index=False,name=None))
        result = cls({int(r.order_id):r for r in initial.itertuples(index=False)},
            {int(r.order_id):r for r in visible.classifications.itertuples(index=False)},
            visible.diagnostics,market_prices, source_identity=identity,
            source_day=day, cutoff_exclusive=boundary, terminal_price_proofs=visible.terminal_price_proofs)
        if result.terminal_price_proofs:
            released = sum(int(result.orders[oid].qty - result.orders[oid].initial_quantity)
                for oid in result.terminal_price_proofs)
            result.closure_diagnostics = dict(terminal_price_closed=len(result.terminal_price_proofs),
                terminal_released_quantity=released)
        return result


def _closure_time_bounds(frames, *, cutoff, start):
    times = pd.concat([datetime_series(frame.data_time) for frame in frames], ignore_index=True)
    if times.isna().any():
        raise ValueError('closure evidence requires one valid trading date')
    day = times.iloc[0].normalize() if len(times) else None
    if day is not None and (times.min() < day or times.max() >= day + pd.Timedelta(days=1)):
        raise ValueError('closure evidence requires one valid trading date')
    boundary = (day + pd.Timedelta(hours=9,minutes=35)) if day is not None and cutoff is None else pd.Timestamp(cutoff) if cutoff is not None else None
    if day is not None and not day < boundary <= day + pd.Timedelta(days=1):
        raise ValueError('closure cutoff must lie within the source date')
    if boundary is not None and times.ge(boundary).any():
        raise ValueError('closure evidence reaches the exclusive cutoff')
    lower = pd.Timestamp(start) if start is not None else None
    if lower is not None and (day is None or not day <= lower < boundary):
        raise ValueError('闭合证明起点必须位于源日期和排他截止之间')
    diagnostics = dict(identical_duplicate_rows=0, source_day=day.date().isoformat() if day is not None else '',
        cutoff_exclusive=boundary.isoformat() if boundary is not None else None)
    if lower is not None:
        diagnostics['evidence_start_inclusive'] = lower.isoformat()
    return times, lower, diagnostics


def _closure_channel_values(parts):
    count = sum(len(part[0]) for part in parts)
    values = np.zeros((count, 3), dtype=np.int64)
    valid = np.empty(count, dtype=np.bool_)
    offset = 0
    for sequence, bid, ask, keep in parts:
        end = offset + len(sequence)
        values[offset:end, 0] = sequence
        if bid is not None:
            values[offset:end, 1] = bid
            values[offset:end, 2] = ask
        valid[offset:end] = keep
        offset = end
    order = np.argsort(values[:, 0], kind='stable')
    sequence = values[order, 0]
    if np.any(sequence[1:] == sequence[:-1]):
        return None
    result = values[order[valid[order]]]
    result.setflags(write=False)
    return result


@dataclass(frozen=True)
class ChannelClosureEvidence:
    channels: dict
    source_diagnostics: dict = field(default_factory=dict)

    @classmethod
    def from_tables(cls, order, trade, cancel, *, cutoff=None, start=None):
        """保留频道原生身份；其他股票的消息同样能够提供闭合证明。"""
        times, lower, diagnostics = _closure_time_bounds((order, trade, cancel), cutoff=cutoff, start=start)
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
        if lower is not None:
            native = native.loc[times.loc[native.index].ge(lower)]
        for channel, frame in native.groupby("channel", sort=False):
            values = frame.sort_values("seq", kind="stable")[["seq", "bid", "ask"]].to_numpy(np.int64)
            values.setflags(write=False)
            channels[int(channel)] = values
        return cls(channels, diagnostics)

    @classmethod
    def from_frame_groups(cls, order, trade, cancel, *, cutoff=None, start=None, workers=16):
        """从逐股同构输入构造只读数值证据；重复身份交由完整表校验。"""
        if type(workers) is not int or not 1 <= workers <= 16:
            raise ValueError('channel evidence workers must fit the sixteen-core budget')
        groups = tuple(tuple(group) for group in (order, trade, cancel))

        def full_tables():
            tables = []
            for group in groups:
                rows = [frame for frame in group if len(frame)]
                tables.append(pd.concat(rows, ignore_index=True) if rows else group[0].iloc[:0])
            return tables

        for group in groups:
            rows = [frame for frame in group if len(frame)]
            if rows and any(not frame.columns.equals(rows[0].columns)
                    or not frame.dtypes.equals(rows[0].dtypes) for frame in rows[1:]):
                return cls.from_tables(*full_tables(), cutoff=cutoff, start=start)
        sources = [(kind, frame) for kind, group in enumerate(groups) for frame in group if len(frame)]
        if not sources:
            return cls.from_tables(*full_tables(), cutoff=cutoff, start=start)
        times, lower, diagnostics = _closure_time_bounds(
            [frame for _, frame in sources], cutoff=cutoff, start=start)
        valid = times.ge(lower).to_numpy() if lower is not None else np.ones(len(times), dtype=bool)
        partitions, channel_order = {}, {}
        offset = 0
        for kind, frame in sources:
            channel = frame.channel_no.to_numpy(np.int64)
            keep = valid[offset:offset+len(frame)]
            offset += len(frame)
            sequence = frame.seq.to_numpy(np.int64)
            bid = frame.bid_id.to_numpy(np.int64) if kind == 1 else None
            ask = frame.ask_id.to_numpy(np.int64) if kind == 1 else None
            keys = pd.unique(channel)
            for key in pd.unique(channel[keep]):
                channel_order.setdefault(int(key), None)
            for key in keys:
                positions = slice(None) if len(keys) == 1 else channel == key
                partitions.setdefault(int(key), []).append((sequence[positions],
                    bid[positions] if bid is not None else None,
                    ask[positions] if ask is not None else None, keep[positions]))
        keys = list(partitions)
        with ThreadPoolExecutor(max_workers=min(workers, len(keys))) as pool:
            values = list(pool.map(_closure_channel_values, (partitions[key] for key in keys)))
        if any(value is None for value in values):
            return cls.from_tables(*full_tables(), cutoff=cutoff, start=start)
        by_channel = dict(zip(keys, values))
        channels = {key: by_channel[key] for key in channel_order}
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

    def __init__(self, plan, *, fix_a=True, fix_c=True, validate=True, sample_limit=5,
                 cutoff_truncation=False):
        super().__init__(strict=False)
        self.plan, self.fix_a, self.fix_c = plan, fix_a, fix_c
        self.validate, self.sample_limit = validate, sample_limit
        self.cutoff_truncation = cutoff_truncation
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
        from ..sessions import is_continuous_time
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
        deferred |= (continuous and self.cutoff_truncation and classification is not None
                     and classification.terminal_incomplete)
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
