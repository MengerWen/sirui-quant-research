"""公开候选资格的股票日上下文；评分核仍由formal模块执行。"""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar

import numpy as np
import pandas as pd

from .sse_original_order_rules import RuleContext, Observation, feasible_set
from .visible_order_predicates import Truth, decide, marketable, price_comparison, types_in

_ACTIVE = ContextVar('visible_candidate_policy', default=None)


def active_policy():
    return _ACTIVE.get()


# These scorers require a concrete price/queue magnitude on their pair graph.
# Mixed response profiles and f36 retain their separate known active branch.
_A_PAIR_LOGICS = frozenset((
    'same_level_refresh', 'price_saving_repost', 'aggressive_repost',
    'queue_improving_repost', 'queue_priority_component', 'queue_optimizing_run',
    'repricing_run', 'bbo_following_run', 'cost_saving_run', 'active_revision_cycle',
    'iceberg_like_replenishment', 'best_quote_response', 'queue_dilution_response',
))


class VisibleCandidatePolicy:
    def __init__(self, visible, *, day, code, metadata, version=2):
        if version not in (1, 2):
            raise ValueError('visible candidate version must be 1 or 2')
        self.version, self.day, self.code = version, day, code
        self._v1_active = (dict(zip(visible.classifications.order_id.astype('int64'),
                                   visible.classifications.initial_quantity.gt(0).astype(float)))
                           if version == 1 else None)
        # 极重股票独占较大的候选额度；常规股票保留2GiB上界。
        self.candidate_memory_budget = (8 if len(visible.order) > 200000 else 2) * 1024**3
        self.pure_ids = frozenset(int(v) for v in visible.order.loc[~visible.order.visible_has_add, 'order_id'])
        self.member = ''
        self.logic = ''
        self.counts = defaultdict(Counter)
        self.certificates = {}
        self.feasible = {}
        self.entry_times = {}
        for trade in visible.trade.sort_values('seq', kind='stable').itertuples(index=False):
            for oid in (int(trade.bid_id), int(trade.ask_id)):
                if oid in self.pure_ids and oid not in self.entry_times:
                    self.entry_times[oid] = pd.Timestamp(trade.data_time)
        tick = lambda k: int(round(float(metadata[k]) * 100))
        orders = visible.order.set_index('order_id')
        trades = visible.trade.set_index('seq')
        if trades.index.has_duplicates:
            raise ValueError('公开成交序号必须唯一')
        self._trade_prices = pd.to_numeric(trades.price, errors='coerce')
        bid_seq, ask_seq = trades.bid_id.map(orders.seq), trades.ask_id.map(orders.seq)
        self._trade_directions = np.sign(bid_seq - ask_seq)
        if (not np.isfinite(self._trade_prices.to_numpy(float)).all()
                or self._trade_prices.le(0).any()
                or not self._trade_directions.isin((-1, 1)).all()):
            raise ValueError('公开成交价格或主动方向不完整')
        for oid in self.pure_ids:
            raw = visible.price_contexts.get(oid)
            if raw is None:
                raise ValueError('pure order requires a certified public price context')
            market = 'XSHG' if code.startswith('6') else 'XSHE'
            board = ('star' if code.startswith('688') else 'chinext' if code.startswith('3') else 'main')
            c = RuleContext(day, market, board, True,
                opposite_best=raw['opposite_best'], own_best=raw['own_best'], latest_trade=raw['latest_trade'],
                previous_close=tick('prev_close'), daily_lower=tick('limit_down'), daily_upper=tick('limit_up'))
            o = Observation(raw['side'], int(orders.at[oid, 'qty']), tuple(raw['execution_prices']),
                episode_complete=raw['episode_complete'], last_level_exhausted=raw['last_level_exhausted'])
            f = feasible_set(o, c, raw['next_opposite_price'])
            self.feasible[oid] = f
            self.certificates[oid] = (Truth.UNKNOWN if c.opposite_best is None else decide(marketable(o.side, c.opposite_best), f))
        if set(self.entry_times) != set(self.pure_ids):
            raise ValueError('pure order lacks a public first execution')
        self._pure_index = pd.Index(sorted(self.pure_ids), dtype='int64')
        self._certificate_array = np.array([int(self.certificates[int(oid)]) for oid in self._pure_index], dtype=np.int8)

    @contextmanager
    def activate(self):
        token = _ACTIVE.set(self)
        try:
            yield self
        finally:
            _ACTIVE.reset(token)

    @contextmanager
    def scorer(self, member, logic):
        previous = self.member, self.logic
        self.member, self.logic = member, logic
        try:
            yield
        finally:
            self.member, self.logic = previous

    @property
    def cache_group(self):
        return 'A' if self.version == 1 or self.logic in _A_PAIR_LOGICS else 'three-valued'

    @property
    def online_pair_reduction(self):
        return getattr(self, 'pair_execution', 'memory') == 'stream'

    def v1_marketability(self, order_ids):
        """登记的v1采用I(初始公开主动成交量>0)。"""
        if self.version != 1:
            raise ValueError('binary public marketability belongs to visible v1')
        return np.fromiter((self._v1_active.get(int(oid), np.nan) for oid in order_ids),
                           dtype=np.float64, count=len(order_ids))

    def replay_order(self, order):
        """M/0仅为不入公开簿的回放指令；生命周期对因子隔离这些字段。"""
        result = order.copy()
        pure = result.order_id.isin(self.pure_ids)
        result.loc[pure, 'ord_type'] = 'M'
        result.loc[pure, 'price'] = 0.0
        if pure.any():
            result.loc[pure, 'data_time'] = result.loc[pure, 'order_id'].map(self.entry_times)
        result.attrs['visible_replay_only'] = True
        return result

    def window_trade_rows(self, rows, *, raw_units_per_tick):
        """窗口成交统计读取T；订单前态的动作价格继续由评分器使用。"""
        result = rows.copy()
        selected = result.event_leg.astype(str).str.startswith('trade')
        seq = result.loc[selected, 'seq']
        prices = seq.map(self._trade_prices)
        directions = seq.map(self._trade_directions)
        if prices.isna().any() or directions.isna().any():
            raise ValueError('窗口成交序号缺少公开T引用')
        # 普通A股报价单位为0.01元；前态价格字段使用运行时原始价格单位。
        result.loc[selected, 'price_tick'] = np.rint(prices.to_numpy(float) * 100) * raw_units_per_tick
        result.loc[selected, 'trade_direction'] = directions.to_numpy(float)
        return result

    def lifecycle(self, frame):
        result = frame.copy()
        pure = result.order_id.isin(self.pure_ids).to_numpy()
        result['visible_has_add'] = ~pure
        # V denotes a visible pure execution, and is never an original type.
        result.loc[pure, 'ord_type'] = [
            'V' if self.certificates[int(oid)] == Truth.TRUE else 'X'
            for oid in result.loc[pure, 'order_id']]
        for name in ('submit_price_tick', 'effective_price_tick_pre', 'amount_reference_price_tick_pre'):
            if name in result:
                result[name] = result[name].astype(float)
                result.loc[pure, name] = np.nan
        result.attrs['visible_candidate_version'] = self.version
        return result

    def filter_pairs(self, frame):
        if frame.empty:
            return frame
        pure = frame.replacement_order_id.isin(self.pure_ids).to_numpy()
        if not np.any(pure):
            return frame
        counts = self.counts[self.member]
        if self.cache_group == 'A':
            counts['requires_A_excluded'] += int(pure.sum())
            counts['FALSE'] += int(pure.sum())
            return frame.loc[~pure].copy()
        decisions = np.ones(len(frame), dtype=np.int8)
        positions = self._pure_index.get_indexer(frame.replacement_order_id.to_numpy()[pure])
        decisions[pure] = self._certificate_array[positions]
        for result in Truth:
            counts[result.name] += int(np.count_nonzero(pure & (decisions == int(result))))
        return frame.loc[decisions == int(Truth.TRUE)].copy()

    def summaries(self, members):
        return {member: {name: int(self.counts[member][name]) for name in
            ('TRUE', 'FALSE', 'UNKNOWN', 'requires_A_excluded')} for member in members}

    def price_signs(self, frame):
        signs = np.sign(pd.to_numeric(frame.directed_price_change_ticks, errors='coerce').to_numpy(float))
        if self.cache_group == 'A':
            return signs
        for i, row in enumerate(frame.itertuples(index=False)):
            oid = int(row.replacement_order_id)
            if oid not in self.pure_ids or not np.isfinite(row.old_price_tick):
                continue
            outcomes = []
            for operation in ('gt', 'eq', 'lt'):
                result = decide(types_in('L') & price_comparison(operation, int(row.old_price_tick)), self.feasible[oid])
                outcomes.append(result)
                self.counts[self.member][result.name] += 1
            if Truth.TRUE in outcomes:
                sign = (1., 0., -1.)[outcomes.index(Truth.TRUE)]
                signs[i] = sign if str(row.side) == 'B' else -sign
        return signs


def filter_visible_pairs(frame):
    policy = active_policy()
    return frame if policy is None else policy.filter_pairs(frame)


def record_reduced_pair_qualification(params, *, times=1):
    policy = active_policy()
    if policy is not None and policy.online_pair_reduction:
        from .visible_stream_execution import record_online_qualification
        record_online_qualification(params,times=times)
