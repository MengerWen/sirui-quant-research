"""公开软分支订单的独立入场距离；不读取撤换候选或未来结果。"""
from dataclasses import dataclass
import math

import numpy as np
import pandas as pd

from .formal_calibration_quantiles import WeightedSupportRun, reduce_stock_day


METHOD = 'sse-public-entry-marketability-v1'
SCALE = 'theta_marketability_ticks'
SOURCE_CONTRACT = ('public_entry_gap_ticks', 'public_soft_entry_once')
CATEGORIES = ('pure_execution', 'displayed_initial_execution', 'soft_positive',
              'soft_zero', 'soft_missing_opponent', 'quality_error')


class PublicMarketabilityError(ValueError):
    def __init__(self, reason, *, counts=None):
        self.reason = reason
        self.counts = counts
        super().__init__('public marketability quality error: ' + reason)


@dataclass(frozen=True)
class PublicMarketabilitySample:
    summary: dict
    support: WeightedSupportRun
    # 只供同次 RAM 内 oracle 核对，调用方不得持久化完整输入。
    observations: pd.DataFrame | None = None


def _integer_ids(series, label):
    if series.isna().any():
        raise PublicMarketabilityError('missing ' + label)
    if not pd.api.types.is_integer_dtype(series.dtype):
        if not all(isinstance(v, (int, np.integer)) and not isinstance(v, (bool, np.bool_))
                   for v in series):
            raise PublicMarketabilityError('non-integer ' + label)
    if (series <= 0).any() or (series > np.iinfo(np.int64).max).any():
        raise PublicMarketabilityError('out-of-range ' + label)
    return pd.Index(series.to_numpy(dtype=np.int64))


def collect_public_marketability(value, *, window_spec, quote, retain_observations=False):
    """在认证公开输入中每订单取一次；空正支持合法，质量错误直接失败。"""
    if (not value.options.public_order_behavior or value.options.public_definition != 'v5'
            or quote.exchange != 'XSHG' or window_spec.market != 'XSHG'):
        raise PublicMarketabilityError('requires certified XSHG public v5 input')
    tick = quote.raw_units_per_tick
    if isinstance(tick, bool) or not isinstance(tick, (int, np.integer)) or tick <= 0:
        raise PublicMarketabilityError('invalid quote units')
    if not value.event_prestate.attrs.get('source_event_order_proven', False):
        raise PublicMarketabilityError('unproven source ordering')
    life = value.lifecycle
    required = {'order_id', 'date', 'code', 'submit_ts', 'submit_qty', 'submit_price_tick',
                'side', 'visible_has_add', 'visible_initial_quantity'}
    if not required.issubset(life):
        raise PublicMarketabilityError('missing public lifecycle fields')
    ids = _integer_ids(life.order_id, 'order identity')
    if ids.has_duplicates:
        raise PublicMarketabilityError('duplicate order identity')
    if (not life.date.astype(str).eq(quote.date).all()
            or not life.code.astype(str).str.zfill(6).eq(quote.code).all()):
        raise PublicMarketabilityError('stock-day differs from quote source')
    stamps = pd.to_datetime(life.submit_ts, errors='raise')
    if stamps.isna().any():
        raise PublicMarketabilityError('missing public timestamp')
    start = pd.Timestamp(quote.date + ' ' + str(window_spec.evidence_start))
    end = pd.Timestamp(quote.date + ' ' + str(window_spec.evidence_end_exclusive))
    within = (stamps >= start) & (stamps < end)
    life = life.loc[within]
    ids = ids[within.to_numpy()]
    pre = value.event_prestate
    columns = {'event_leg', 'action_order_id', 'best_bid_tick_pre', 'best_ask_tick_pre',
               'ref_complete_pre'}
    if not columns.issubset(pre):
        raise PublicMarketabilityError('missing public order prestate fields')
    orders = pre.loc[pre.event_leg.eq('order')]
    pre_ids = _integer_ids(orders.action_order_id, 'prestate order identity')
    if pre_ids.has_duplicates:
        raise PublicMarketabilityError('duplicate public order prestate')
    positions = pre_ids.get_indexer(ids)
    if np.any(positions < 0):
        raise PublicMarketabilityError('missing order prestate reference')
    aligned = orders.iloc[positions]
    if not life.visible_has_add.isin((True, False)).all() or life.visible_has_add.isna().any():
        raise PublicMarketabilityError('invalid public display qualification')
    displayed = life.visible_has_add.to_numpy(bool)
    initial = life.visible_initial_quantity.to_numpy(float)
    qty = life.submit_qty.to_numpy(float)
    price = life.submit_price_tick.to_numpy(float)
    buy = life.side.eq('B').to_numpy()
    valid = (life.side.isin(('B', 'S')).to_numpy()
             & np.isfinite(initial) & (initial >= 0) & (initial == np.floor(initial))
             & np.isfinite(qty) & (qty > 0) & (qty == np.floor(qty)) & (initial <= qty)
             & np.isfinite(price) & (price > 0) & (price == np.floor(price))
             & aligned.ref_complete_pre.fillna(False).to_numpy(bool)
             & (displayed | (initial > 0)))
    opponent = np.where(buy, aligned.best_ask_tick_pre.to_numpy(float, na_value=np.nan),
                        aligned.best_bid_tick_pre.to_numpy(float, na_value=np.nan))
    # NULL 表示合法单侧盘口；非有限或非正的已给价格属于来源错误。
    missing = pd.isna(opponent)
    valid &= missing | (np.isfinite(opponent) & (opponent > 0) & (opponent == np.floor(opponent)))
    gap = np.maximum(np.where(buy, 1., -1.) * (opponent - price) / tick, 0.)
    soft = displayed & (initial == 0)
    masks = dict(pure_execution=valid & ~displayed,
                 displayed_initial_execution=valid & displayed & (initial > 0),
                 soft_positive=valid & soft & ~missing & (gap > 0),
                 soft_zero=valid & soft & ~missing & (gap == 0),
                 soft_missing_opponent=valid & soft & missing,
                 quality_error=~valid)
    counts = {name: int(mask.sum()) for name, mask in masks.items()}
    if sum(counts.values()) != len(life):
        raise AssertionError('public order categories do not partition the population')
    if counts['quality_error']:
        raise PublicMarketabilityError('invalid public facts or references', counts=counts)
    positive = gap[masks['soft_positive']]
    summary = dict(date=quote.date, code=quote.code, method=METHOD,
        source_kind='public_order', source_column=SOURCE_CONTRACT[0], lane=SOURCE_CONTRACT[1],
        independently_estimated=True, units='quote_tick', raw_units_per_tick=int(tick),
        quote_source_sha256=quote.source_sha256, population=len(life), counts=counts,
        by_side={side: {name: int((mask & life.side.eq(side).to_numpy()).sum())
                       for name, mask in masks.items()} for side in ('B', 'S')},
        board='STAR' if quote.code.startswith('688') else 'Main',
        empty_positive_reason=None if len(positive) else 'no_public_soft_positive_distance')
    summary.update({SCALE+'__median': float(np.median(positive)) if len(positive) else math.nan,
                    SCALE+'__positive_count': len(positive),
                    SCALE+'__zero_count': counts['soft_zero'],
                    SCALE+'__missing_count': counts['soft_missing_opponent']})
    observations = None
    if retain_observations:
        category = np.empty(len(life), dtype=object)
        for name, mask in masks.items():
            category[mask] = name
        observations = pd.DataFrame(dict(order_id=ids.to_numpy(), category=category,
            gap_ticks=np.where(soft, gap, np.nan)))
    return PublicMarketabilitySample(summary, reduce_stock_day(positive), observations)
