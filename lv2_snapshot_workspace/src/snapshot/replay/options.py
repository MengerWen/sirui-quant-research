"""原生市场回放及时间持有合同的显式版本选择。"""
from __future__ import annotations

from dataclasses import asdict, dataclass


ORIGINAL_REPLAY = "original"
LIMIT_EPISODES_REPLAY = "szse-limit-episodes-v2"
MATCHING_EPISODES_REPLAY = "szse-matching-episodes-v2"
CORRECTED_REPLAY = "szse-matching-episodes-v3"
RULE_SUPPORTED_REPLAY = "szse-matching-episodes-v4"
PRICE_CLOSED_REPLAY = "szse-matching-episodes-v5"
OBSERVABLE_REPLAY = "szse-matching-episodes-v6"
CUTOFF_REPLAY = "szse-matching-episodes-v7"
CUTOFF_TRUNCATION_CONTRACT = "szse-observable-cutoff-truncation-v1"
NATIVE_REPLAY = "native-corrected-v1"
NATIVE_SSE_REPLAY = "sse-native-resting-v1"
NATIVE_SSE_CUTOFF_REPLAY = "sse-native-resting-v2"
SSE_CUTOFF_CLOSURE_CONTRACT = "sse-cutoff-same-timestamp-matching-v1"
POST_EVENT_CONTRACT = "post-event-hold-grid-lag-v1"


@dataclass(frozen=True)
class ReplayOptions:
    version: str = ORIGINAL_REPLAY
    post_event_hold: bool = False

    def __post_init__(self):
        if self.version not in (ORIGINAL_REPLAY, LIMIT_EPISODES_REPLAY, MATCHING_EPISODES_REPLAY, CORRECTED_REPLAY, RULE_SUPPORTED_REPLAY, PRICE_CLOSED_REPLAY, OBSERVABLE_REPLAY, CUTOFF_REPLAY, NATIVE_REPLAY, NATIVE_SSE_REPLAY, NATIVE_SSE_CUTOFF_REPLAY):
            raise ValueError(f"unknown SZSE replay version: {self.version}")
        if not isinstance(self.post_event_hold, bool):
            raise TypeError("post_event_hold must be bool")
        if self.version in (CORRECTED_REPLAY, RULE_SUPPORTED_REPLAY, PRICE_CLOSED_REPLAY, OBSERVABLE_REPLAY, CUTOFF_REPLAY, NATIVE_REPLAY, NATIVE_SSE_REPLAY, NATIVE_SSE_CUTOFF_REPLAY) and not self.post_event_hold:
            raise ValueError("corrected replay requires post-event holding")

    @classmethod
    def corrected(cls):
        """新研究使用实际成交价与严格输入合同。"""
        return cls(OBSERVABLE_REPLAY, True)

    def resolve(self, *, is_sse):
        if self.version == NATIVE_REPLAY:
            return ReplayOptions(NATIVE_SSE_CUTOFF_REPLAY if is_sse else OBSERVABLE_REPLAY, True)
        if (is_sse and self.fix_a) or (not is_sse and self.version in (NATIVE_SSE_REPLAY, NATIVE_SSE_CUTOFF_REPLAY)):
            raise ValueError('replay contract differs from the native source exchange')
        return self

    @property
    def execution_prices(self):
        return self.version in (CORRECTED_REPLAY, RULE_SUPPORTED_REPLAY, PRICE_CLOSED_REPLAY, OBSERVABLE_REPLAY, CUTOFF_REPLAY, NATIVE_REPLAY, NATIVE_SSE_REPLAY, NATIVE_SSE_CUTOFF_REPLAY)

    @property
    def fix_a(self):
        return self.version in (LIMIT_EPISODES_REPLAY, MATCHING_EPISODES_REPLAY, CORRECTED_REPLAY, RULE_SUPPORTED_REPLAY, PRICE_CLOSED_REPLAY, OBSERVABLE_REPLAY, CUTOFF_REPLAY, NATIVE_REPLAY)

    @property
    def fix_c(self):
        return self.version in (MATCHING_EPISODES_REPLAY, CORRECTED_REPLAY, RULE_SUPPORTED_REPLAY, PRICE_CLOSED_REPLAY, OBSERVABLE_REPLAY, CUTOFF_REPLAY, NATIVE_REPLAY)

    @property
    def cancel_classification(self):
        if self.version in (OBSERVABLE_REPLAY, CUTOFF_REPLAY, NATIVE_REPLAY):
            from .visible import OBSERVABLE_IMMEDIATE_RESIDUAL
            return OBSERVABLE_IMMEDIATE_RESIDUAL
        if self.version in (RULE_SUPPORTED_REPLAY, PRICE_CLOSED_REPLAY):
            from .visible import RULE_SUPPORTED_CANCEL
            return RULE_SUPPORTED_CANCEL
        return None

    @property
    def terminal_closure(self):
        if self.version in (PRICE_CLOSED_REPLAY, OBSERVABLE_REPLAY, CUTOFF_REPLAY, NATIVE_REPLAY):
            from .visible import LIMIT_TERMINAL_CLOSURE
            return LIMIT_TERMINAL_CLOSURE
        return None

    @property
    def cutoff_truncation(self):
        return CUTOFF_TRUNCATION_CONTRACT if self.version == CUTOFF_REPLAY else None

    @property
    def sse_cutoff_closure(self):
        return SSE_CUTOFF_CLOSURE_CONTRACT if self.version == NATIVE_SSE_CUTOFF_REPLAY else None

    @property
    def enabled(self):
        return self.fix_a or self.post_event_hold

    def metadata(self):
        result = {**asdict(self), "fix_a": self.fix_a, "fix_c": self.fix_c,
                "temporal_state_contract": POST_EVENT_CONTRACT if self.post_event_hold else "pre-event-hold-v1",
                "terminal_closure_contract": "same-channel-native-successor-v1"}
        if self.execution_prices:
            result.update(trade_price_source="execution-v1", input_quality_contract="complete-known-contiguous-v1")
        if self.version == NATIVE_REPLAY:
            result['market_contracts'] = dict(XSHE=OBSERVABLE_REPLAY, XSHG=NATIVE_SSE_CUTOFF_REPLAY)
            result['input_quality_contract'] = 'native-market-specific-v1'
        elif self.version in (NATIVE_SSE_REPLAY, NATIVE_SSE_CUTOFF_REPLAY):
            result['input_quality_contract'] = 'native-resting-passive-ledger-v1'
        if self.sse_cutoff_closure is not None:
            result['sse_cutoff_closure_contract'] = self.sse_cutoff_closure
        if self.cancel_classification is not None:
            result['szse_cancel_classification_contract'] = self.cancel_classification
        if self.terminal_closure is not None:
            result['terminal_closure_contract'] = 'same-channel-or-limit-price-v1'
            result['szse_terminal_price_closure_contract'] = self.terminal_closure
        if self.cutoff_truncation is not None:
            result['cutoff_truncation_contract'] = self.cutoff_truncation
        return result


DEFAULT_REPLAY_OPTIONS = ReplayOptions(NATIVE_REPLAY, True)
CORRECTED_RESEARCH_REPLAY_OPTIONS = ReplayOptions.corrected()


def validate_replay_events(options, events):
    """零价 M/U 委托合法；成交、限价委托和消息数量必须为正。"""
    if not options.execution_prices or events.empty:
        return
    from ..order_semantics import is_adapted_frame
    if is_adapted_frame(events):
        raise ValueError('adapted order flow cannot certify a native replay contract')
    if events.seq.le(0).any() or events.qty.le(0).any():
        raise ValueError("corrected replay requires positive native sequences and quantities")
    order = events.etype.eq('order')
    trade = events.etype.eq('trade')
    cancel = events.etype.eq('cancel')
    if events.loc[order | cancel, 'order_id'].le(0).any() or (
        events.loc[trade, ['bid_id', 'ask_id']].le(0).to_numpy().any()
    ):
        raise ValueError("corrected replay requires positive order references")
    priced = trade | (order & events.ord_type.eq('L'))
    if events.loc[priced, 'price_tick'].le(0).any():
        raise ValueError("corrected replay requires positive execution and limit prices")


def validate_replay_plan(options, plan, *, events=None):
    """正确研究版本不允许未知引用使整股修复退回原盘口。"""
    if not options.execution_prices or options.version in (NATIVE_SSE_REPLAY, NATIVE_SSE_CUTOFF_REPLAY):
        return
    if plan is None:
        raise ValueError("corrected replay requires a certified replay plan")
    if ((plan.diagnostics.get('rule_supported_investor_cancels', 0)
            or plan.diagnostics.get('immediate_residual_orders', 0))
            and options.cancel_classification != plan.diagnostics.get('cancel_classification')):
        raise ValueError('replay cancel classification differs from its version contract')
    if plan.terminal_price_proofs and options.terminal_closure != plan.diagnostics.get('terminal_price_closure_contract'):
        raise ValueError('terminal closure differs from its version contract')
    if plan.diagnostics.get('unknown_trade_references', 0):
        raise ValueError("corrected replay has unknown order references")
    if plan.diagnostics.get('limit_price_violations', 0):
        raise ValueError('corrected replay has source limit_price violations')
    orders = getattr(plan.orders, '_columnar_frame', None)
    classes = getattr(plan.classifications, '_columnar_frame', None)
    if orders is not None and (orders.initial_quantity.dtype.kind not in 'iu'
            or orders.initial_quantity.isna().any() or orders.initial_block_contiguous.dtype != bool):
        orders = None
    if classes is not None and any(classes[name].dtype != bool
            for name in ('uncertain', 'ambiguous', 'terminal_incomplete')):
        classes = None
    noncontiguous = (bool(((orders.initial_quantity > 0) & ~orders.initial_block_contiguous).any())
        if orders is not None else
        any(int(row.initial_quantity) > 0 and not row.initial_block_contiguous for row in plan.orders.values()))
    if noncontiguous:
        raise ValueError("corrected replay has noncontiguous initial matching blocks")
    unresolved = (bool((classes.uncertain | classes.ambiguous).any()) if classes is not None else
        any(row.uncertain or row.ambiguous for row in plan.classifications.values()))
    if unresolved:
        raise ValueError("corrected replay has uncertain or ambiguous order types")
    if plan.diagnostics.get('resting_market_price_inference_mismatches', 0):
        raise ValueError("corrected replay has conflicting market-order resting prices")
    incomplete = (bool(classes.terminal_incomplete.any()) if classes is not None else
        any(row.terminal_incomplete for row in plan.classifications.values()))
    if options.cutoff_truncation is None and incomplete:
        raise ValueError('corrected replay requires closure of every terminal matching block')
    if events is not None:
        from .szse import replay_source_identity
        if not plan.source_identity or replay_source_identity(events) != plan.source_identity:
            raise ValueError('corrected replay source identity differs from its matching plan')


def execution_event_fields(events, event_positions):
    """按原生事件身份取成交价和主动方向，买卖动作腿共用一笔成交。"""
    source = events.set_index('event_pos').loc[event_positions]
    return _execution_fields_from_source(events,source)


def _execution_fields_from_source(events,source):
    """从调用方已按源位置选择的行复用成交价和方向定义。"""
    import numpy as np
    trade = source.etype.eq('trade').to_numpy()
    prices = np.where(trade, source.price_tick.to_numpy(np.int64), 0)
    from ..order_semantics import is_native_sse_frame as is_sse_frame
    if is_sse_frame(events):
        direction = np.where(trade & source.side.eq('B').to_numpy(), 1,
            np.where(trade & source.side.eq('S').to_numpy(), -1, 0)).astype(np.int64)
        return prices, direction
    orders = events.loc[events.etype.eq('order')]
    import pandas as pd
    identities = pd.Index(orders.order_id)
    sequence = orders.seq.to_numpy(np.int64)
    def order_sequence(values):
        positions = identities.get_indexer(values)
        result = np.full(len(values), -1, np.int64)
        known = positions >= 0
        result[known] = sequence[positions[known]]
        return result
    buy, sell = order_sequence(source.bid_id), order_sequence(source.ask_id)
    direction = np.where(trade & (buy > sell), 1, np.where(trade & (sell > buy), -1, 0)).astype(np.int64)
    return prices, direction


def evidence_cutoff(windows, events):
    import pandas as pd
    end = windows.window_spec.evidence_end_exclusive
    return pd.Timestamp(events.ts.iloc[0]).normalize() + pd.Timedelta(
        hours=end.hour, minutes=end.minute, seconds=end.second, microseconds=end.microsecond)


def temporal_quote_frame(frame, *, columns=None):
    """仅在显式 B 合同下读取同次回放的后态。"""
    if not frame.attrs.get("szse_post_event_hold", False):
        return None
    holder = frame.attrs.get("szse_post_state_frame")
    if holder is None:
        if frame.empty:
            return frame
        raise ValueError("post-event holding requires post-event quotes")
    if columns is not None and hasattr(holder, 'project'):
        return holder.project(columns)
    value = holder.frame
    return value if columns is None else value.loc[:, list(columns)]


def attach_replay_metadata(frame, options, *, accelerated, plan=None):
    if not isinstance(options, ReplayOptions):
        raise TypeError("replay_options must be ReplayOptions")
    if options.enabled or "szse_post_state_frame" in frame.attrs:
        frame.attrs.update(szse_replay_version=options.version, szse_replay_fix_a=options.fix_a,
            szse_replay_fix_c=options.fix_c, szse_post_event_hold=options.post_event_hold,
            replay_options=options.metadata(), szse_replay_accelerated=bool(accelerated))
        if options.execution_prices:
            frame.attrs['trade_price_source'] = 'execution-v1'
        if plan is not None:
            frame.attrs["szse_closure_diagnostics"] = dict(plan.closure_diagnostics)
            if options.cancel_classification is not None:
                frame.attrs['szse_cancel_classification_diagnostics'] = {
                    key: plan.diagnostics[key] for key in
                    ('contract', 'cancel_classification', 'rule_supported_investor_cancels',
                     'immediate_residual_orders', 'immediate_residual_removed_quantity')
                    if key in plan.diagnostics}
            if options.cutoff_truncation is not None:
                terminal_count = plan.closure_diagnostics.get('terminal_unclosed',
                    plan.diagnostics.get('terminal_incomplete'))
                classes = getattr(plan.classifications, '_columnar_frame', None)
                if classes is not None and classes.terminal_incomplete.dtype != bool:
                    classes = None
                rows = ([] if terminal_count == 0 else
                    list(classes.loc[classes.terminal_incomplete].itertuples(index=False))
                    if classes is not None else
                    [row for row in plan.classifications.values() if row.terminal_incomplete])
                frame.attrs['cutoff_truncation_diagnostics'] = dict(
                    contract=options.cutoff_truncation, blocks=len(rows),
                    quantity=sum(int(row.original_quantity)-int(row.initial_quantity) for row in rows))
                if rows:
                    frame.attrs['cutoff_truncation_diagnostics']['source_identity'] = plan.source_identity
    if options.version in (OBSERVABLE_REPLAY, CUTOFF_REPLAY):
        from .visible import observable_projection, project_observable_frame, project_observable_post_frame
        projection = observable_projection(plan,
            include_cutoff=bool(frame.attrs.get('cutoff_truncation_diagnostics', {}).get('blocks', 0)))
        if projection:
            holder = frame.attrs.get('szse_post_state_frame')
            if holder is not None:
                if hasattr(holder, 'transform'):
                    holder.transform(project_observable_post_frame, projection,
                        projection_columns=("event_leg", "action_order_id", "seq", "qty"))
                else:
                    project_observable_post_frame(holder.frame, projection)
            frame = project_observable_frame(frame, projection, prestate=True)
    return frame
