"""Leakage-safe Open5m order contexts and stock-day window states.

The module deliberately builds one unique market-event axis per stock-day.  All
H=8/32 features are then prefix/rolling lookups on that axis; no order performs
a slice scan and no artificial time bucket is created.
"""

from __future__ import annotations

from .formal_text import normalized_text

from dataclasses import dataclass
import math
from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np
import pandas as pd
from .formal_datetime import to_datetime


def kurtosis(*args, **kwargs):
    from scipy.stats import kurtosis as scipy_kurtosis

    return scipy_kurtosis(*args, **kwargs)


def skew(*args, **kwargs):
    from scipy.stats import skew as scipy_skew

    return scipy_skew(*args, **kwargs)

EPSILON = 1.0e-12
EVIDENCE_START = pd.Timedelta(hours=9, minutes=30)
EVIDENCE_END = pd.Timedelta(hours=9, minutes=35)

ORDER_CONTEXT_IDS = (
    "x01_spread_wide",
    "x02_queue_crowded",
    "x03_opponent_thin",
    "x04_book_align",
    "x05_book_oppose",
    "x06_passive_neartouch",
    "x07_stale_quote_250ms",
    "x08_stale_quote_1000ms",
    "x09_ofi8_align",
    "x10_ofi8_oppose",
    "x11_ofi32_align",
    "x12_ofi32_oppose",
    "x13_tradeflow8_align",
    "x14_tradeflow8_oppose",
    "x15_aggressive",
    "x16_depth_consuming",
    "x17_multilevel_sweep",
    "x18_instant_fill",
    "x19_trend8_align",
    "x20_trend8_oppose",
    "x21_trend32_align",
    "x22_trend32_oppose",
    "x23_short_volatility",
    "x24_recent_jump",
    "x25_same_book_frontloaded",
    "x26_opponent_book_frontloaded",
    "x27_same_best_thickness",
    "x28_opponent_best_thickness",
)

WINDOW_STATE_IDS = (
    "z01_return_skew_signed",
    "z02_return_excess_kurtosis",
    "z03_semivariance_asymmetry",
    "z04_path_efficiency",
    "z05_max_drawdown_strength",
    "z06_trade_price_concentration",
    "z07_price_trade_resonance_signed",
    "z08_realized_volatility",
    "z09_jump_variation_share",
    "z10_local_count_illiquidity",
    "z11_average_spread_wide",
    "z12_average_opponent_thin",
)

ORDER_CONTEXT_IDS_V2 = tuple({
    "x04_book_align": "x04_signed_book_imbalance",
    "x05_book_oppose": "x05_absolute_book_imbalance",
    "x25_same_book_frontloaded": "x25_common_book_frontloaded",
    "x26_opponent_book_frontloaded": "x26_relative_book_frontloaded",
    "x27_same_best_thickness": "x27_relative_best_depth",
    "x28_opponent_best_thickness": "x28_absolute_best_depth",
}.get(name, name) for name in ORDER_CONTEXT_IDS)
SIGNED_ORDER_CONTEXT_IDS = frozenset({
    "x04_signed_book_imbalance", "x26_relative_book_frontloaded", "x27_relative_best_depth",
})

SIGNED_WINDOW_STATE_IDS = frozenset(
    {
        "z01_return_skew_signed",
        "z02_return_excess_kurtosis",
        "z03_realized_semivariance_balance",
        "z07_trade_direction_price_change_alignment",
        "z03_semivariance_asymmetry",
        "z07_price_trade_resonance_signed",
    }
)


@dataclass(frozen=True)
class ContextMatrixResult:
    order_ids: np.ndarray
    ids: tuple[str, ...]
    values: np.ndarray
    coverage: np.ndarray
    telemetry: Mapping[str, object]
    event_axis: object | None = None
    scale_comparison: Mapping[str, np.ndarray] | None = None
    reference_contexts: ContextMatrixResult | None = None

    def __post_init__(self) -> None:
        values = np.asarray(self.values, dtype=np.float64)
        coverage = np.asarray(self.coverage, dtype=bool)
        order_ids = np.asarray(self.order_ids, dtype=np.int64)
        if values.shape != (len(order_ids), len(self.ids)):
            raise ValueError("context values do not match order/id axes")
        if coverage.shape != values.shape:
            raise ValueError("context coverage must match context values")
        if not np.isfinite(values).all():
            raise ValueError("order contexts must be finite")
        lower = np.array([-1.0 if name in SIGNED_ORDER_CONTEXT_IDS else 0.0 for name in self.ids])
        if np.any((values < lower) | (values > 1.0)):
            raise ValueError("order contexts are outside their signed or unsigned bounds")
        order_ids.setflags(write=False)
        values.setflags(write=False)
        coverage.setflags(write=False)
        object.__setattr__(self, "order_ids", order_ids)
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "coverage", coverage)
        object.__setattr__(self, "telemetry", MappingProxyType(dict(self.telemetry)))

    def __getitem__(self, context_id: str) -> np.ndarray:
        return self.values[:, self.ids.index(context_id)]


@dataclass(frozen=True)
class WindowStateResult:
    ids: tuple[str, ...]
    values: np.ndarray
    coverage: np.ndarray
    telemetry: Mapping[str, object]

    def __post_init__(self) -> None:
        values = np.asarray(self.values, dtype=np.float64)
        coverage = np.asarray(self.coverage, dtype=bool)
        if values.shape != (len(self.ids),) or coverage.shape != values.shape:
            raise ValueError("window-state axes do not match")
        if not np.isfinite(values).all():
            raise ValueError("window states must be finite")
        for state_id, value in zip(self.ids, values, strict=True):
            lower = -1.0 if state_id in SIGNED_WINDOW_STATE_IDS else 0.0
            if not lower <= float(value) <= 1.0:
                raise ValueError(f"window state {state_id} is outside its bounds")
        values.setflags(write=False)
        coverage.setflags(write=False)
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "coverage", coverage)
        object.__setattr__(self, "telemetry", MappingProxyType(dict(self.telemetry)))

    def __getitem__(self, state_id: str) -> float:
        return float(self.values[self.ids.index(state_id)])


@dataclass(frozen=True)
class _EventAxis:
    frame: pd.DataFrame
    positions: np.ndarray
    timestamps_ns: np.ndarray
    best_bid: np.ndarray
    best_ask: np.ndarray
    best_bid_qty: np.ndarray
    best_ask_qty: np.ndarray
    spread: np.ndarray
    microprice: np.ndarray
    ofi_prefix: np.ndarray
    trade_prefix: np.ndarray
    trade_mask: np.ndarray
    trade_sign: np.ndarray
    bid_age_seconds: np.ndarray
    ask_age_seconds: np.ndarray
    jump_strength: np.ndarray
    position_to_offset: Mapping[int, int]


def build_order_context_matrix(
    lifecycle: pd.DataFrame,
    order_prestate: pd.DataFrame,
    event_prestate: pd.DataFrame,
    *,
    market_impacts: pd.DataFrame | None = None,
    diagnostic_scores: Mapping[str, object] | None = None,
    tick_size: float = 1.0,
    depth_scale: float | None = None,
    marketability_scale_ticks: float = 1.0,
    book_decay_ticks: float | None = None,
    input_options=None,
    window_spec=None,
    include_reference_contexts: bool = True,
) -> ContextMatrixResult:
    """Build all 28 order contexts with one shared event-history scan."""

    _require_columns(
        lifecycle,
        ("order_id", "submit_ts", "side", "ord_type", "submit_price_tick", "submit_qty"),
        "lifecycle",
    )
    if lifecycle["order_id"].duplicated().any():
        raise ValueError("lifecycle order_id must be unique")
    tick = _positive(tick_size, "tick_size")
    marketability_scale = _positive(marketability_scale_ticks, "marketability_scale_ticks")
    contract_v2 = depth_scale is not None
    retain_reference = contract_v2 and include_reference_contexts
    if contract_v2:
        depth_scale = _positive(depth_scale, "depth_scale")
        if book_decay_ticks is None:
            raise ValueError("the v2 book shape requires the frozen BBO scale")
        book_decay_ticks = _positive(book_decay_ticks, "book_decay_ticks")
    output_ids = ORDER_CONTEXT_IDS_V2 if contract_v2 else ORDER_CONTEXT_IDS
    _validate_evidence_timestamps(lifecycle, "submit_ts", "lifecycle", window_spec=window_spec)
    _validate_evidence_timestamps(event_prestate, "ts", "event_prestate", window_spec=window_spec)
    if "ts" in order_prestate:
        _validate_evidence_timestamps(order_prestate, "ts", "order_prestate", window_spec=window_spec)
    impacts = market_impacts if market_impacts is not None else pd.DataFrame()
    if not impacts.empty and "shock_ts" in impacts:
        _validate_evidence_timestamps(impacts, "shock_ts", "market_impacts", window_spec=window_spec)

    axis = _build_event_axis(event_prestate, impacts)
    order_ids = pd.to_numeric(lifecycle["order_id"], errors="raise").to_numpy(
        dtype=np.int64, copy=True
    )
    prestates = _align_order_prestate(_context_order_prestate(order_prestate), order_ids)
    count = len(order_ids)
    reference_values, reference_coverage = {}, {}
    values = np.zeros((count, len(ORDER_CONTEXT_IDS)), dtype=np.float64)
    coverage = np.zeros_like(values, dtype=bool)
    column = {name: position for position, name in enumerate(ORDER_CONTEXT_IDS)}

    side_text = normalized_text(lifecycle["side"].astype("string"), strip=True)
    side = np.where(side_text.eq("B"), 1.0, np.where(side_text.eq("S"), -1.0, 0.0))
    qty = _numeric(lifecycle["submit_qty"])
    price = _numeric(lifecycle["submit_price_tick"])
    ord_type = normalized_text(lifecycle["ord_type"].astype("string"), strip=True).to_numpy()

    spread_raw = _numeric_column(prestates, "spread_ticks_pre")
    spread_ticks = spread_raw / tick
    valid_spread = np.isfinite(spread_ticks) & (spread_ticks > 0.0)
    values[:, column["x01_spread_wide"]] = np.where(
        valid_spread,
        np.maximum(spread_ticks - 1.0, 0.0) / np.maximum(spread_ticks, 1.0),
        0.0,
    )
    coverage[:, column["x01_spread_wide"]] = valid_spread

    ahead = _numeric_column(prestates, "qty_ahead_pre")
    valid_queue = np.isfinite(ahead) & (ahead >= 0.0) & np.isfinite(qty) & (qty > 0.0)
    values[:, column["x02_queue_crowded"]] = np.where(
        valid_queue, ahead / (ahead + qty + EPSILON), 0.0
    )
    coverage[:, column["x02_queue_crowded"]] = valid_queue

    opponent_depth = _numeric_column(prestates, "opponent_depth_topn_pre")
    valid_depth = (
        np.isfinite(opponent_depth)
        & (opponent_depth >= 0.0)
        & np.isfinite(qty)
        & (qty > 0.0)
    )
    values[:, column["x03_opponent_thin"]] = np.where(
        valid_depth, qty / (qty + opponent_depth + EPSILON), 0.0
    )
    coverage[:, column["x03_opponent_thin"]] = valid_depth

    if not contract_v2 or retain_reference:
        imbalance = _numeric_column(prestates, "book_imbalance_pre")
        valid_book = np.isfinite(imbalance) & (side != 0.0)
        signed_book = side * np.clip(imbalance, -1.0, 1.0)
    if retain_reference:
        reference_values["x04_book_align"] = np.where(valid_book, np.maximum(signed_book, 0.0), 0.0)
        reference_values["x05_book_oppose"] = np.where(valid_book, np.maximum(-signed_book, 0.0), 0.0)
        reference_coverage["x04_book_align"] = reference_coverage["x05_book_oppose"] = valid_book.copy()
    if contract_v2:
        bid_depth = _numeric_column(prestates, "bid_depth_topn_pre")
        ask_depth = _numeric_column(prestates, "ask_depth_topn_pre")
        total_depth = bid_depth + ask_depth
        valid_book = (side != 0) & np.isfinite(total_depth) & (bid_depth >= 0) & (ask_depth >= 0) & (total_depth > 0)
        signed_book = np.divide(side * (bid_depth - ask_depth), total_depth, out=np.zeros(count), where=valid_book)
        values[:, column["x04_book_align"]] = np.where(valid_book, signed_book, 0.0)
        values[:, column["x05_book_oppose"]] = np.where(valid_book, np.abs(signed_book), 0.0)
    else:
        values[:, column["x04_book_align"]] = np.where(valid_book, np.maximum(signed_book, 0.0), 0.0)
        values[:, column["x05_book_oppose"]] = np.where(valid_book, np.maximum(-signed_book, 0.0), 0.0)
    coverage[:, column["x04_book_align"]] = valid_book
    coverage[:, column["x05_book_oppose"]] = valid_book

    best_bid = _numeric_column(prestates, "best_bid_tick_pre")
    best_ask = _numeric_column(prestates, "best_ask_tick_pre")
    same_best = np.where(side > 0.0, best_bid, best_ask)
    opponent_best = np.where(side > 0.0, best_ask, best_bid)
    marketable, marketable_coverage = _marketability_vector(
        side,
        ord_type,
        price,
        opponent_best,
        same_best,
        tick,
        marketability_scale,
    )
    from .visible_candidate_policy import active_policy
    visibility = active_policy()
    if visibility is not None and getattr(visibility, 'version', 2) == 1:
        marketable = visibility.v1_marketability(order_ids)
        marketable_coverage = np.isfinite(marketable) & (side != 0)
    effective_price = np.where(ord_type == "U", same_best, price) if contract_v2 else price
    near_touch = (
        np.isfinite(effective_price)
        & np.isfinite(same_best)
        & (np.abs(effective_price - same_best) <= tick + EPSILON)
        & np.isin(ord_type, ("L", "U"))
    )
    values[:, column["x06_passive_neartouch"]] = np.where(
        marketable_coverage & near_touch, 1.0 - marketable, 0.0
    )
    coverage[:, column["x06_passive_neartouch"]] = marketable_coverage & np.isfinite(same_best)
    if contract_v2:
        coverage[:, column["x06_passive_neartouch"]] |= np.isin(ord_type, ("M", "V")) & (side != 0)
    scale_comparison = None
    if contract_v2:
        old_marketable, old_observed = _marketability_vector(
            side, ord_type, price, opponent_best, same_best, tick, 1.0)
        if visibility is not None and getattr(visibility, 'version', 2) == 1:
            old_marketable, old_observed = marketable.copy(), marketable_coverage.copy()
        if not np.array_equal(old_observed, marketable_coverage):
            raise ValueError("marketability scale changes order coverage")
        if retain_reference:
            reference_near = np.isfinite(price) & np.isfinite(same_best) & (np.abs(price-same_best) <= tick+EPSILON) & np.isin(ord_type,("L","U"))
            reference_values["x06_passive_neartouch"] = np.where(old_observed & reference_near, 1.0-old_marketable, 0.0)
            reference_coverage["x06_passive_neartouch"] = old_observed & np.isfinite(same_best)
        old_passive = np.where(old_observed & near_touch, 1.0 - old_marketable, 0.0)
        scale_comparison = dict(
            old_context=old_passive,
            new_context=values[:, column["x06_passive_neartouch"]].copy(),
            old_marketability=np.where(old_observed, old_marketable, np.nan),
            new_marketability=np.where(marketable_coverage, marketable, np.nan),
            old_coverage=(old_observed & np.isfinite(same_best)) | ((ord_type == "M") & (side != 0)),
            new_coverage=coverage[:, column["x06_passive_neartouch"]].copy(),
            near_touch=near_touch,
            signed_gap_ticks=np.where(np.isin(ord_type, ("L", "U")),
                side * (opponent_best - effective_price) / tick, np.nan),
            order_type_code=np.select([ord_type == "L", ord_type == "U", ord_type == "M"], [1, 2, 3], default=0).astype(np.int8),
        )
    values[:, column["x15_aggressive"]] = marketable
    coverage[:, column["x15_aggressive"]] = marketable_coverage

    event_offsets = _order_event_offsets(prestates, lifecycle, axis)
    valid_offsets = event_offsets >= 0
    same_age = np.zeros(count, dtype=np.float64)
    same_age[valid_offsets] = np.where(
        side[valid_offsets] > 0.0,
        axis.bid_age_seconds[event_offsets[valid_offsets]],
        axis.ask_age_seconds[event_offsets[valid_offsets]],
    )
    valid_age = valid_offsets & (side != 0.0) & np.isfinite(same_age)
    values[:, column["x07_stale_quote_250ms"]] = np.where(
        valid_age, 1.0 - np.exp(-same_age / 0.25), 0.0
    )
    values[:, column["x08_stale_quote_1000ms"]] = np.where(
        valid_age, 1.0 - np.exp(-same_age), 0.0
    )
    coverage[:, column["x07_stale_quote_250ms"]] = valid_age
    coverage[:, column["x08_stale_quote_1000ms"]] = valid_age

    for horizon, align_id, oppose_id in (
        (8, "x09_ofi8_align", "x10_ofi8_oppose"),
        (32, "x11_ofi32_align", "x12_ofi32_oppose"),
    ):
        available = valid_offsets & (event_offsets >= horizon) & (side != 0.0)
        ofi = np.zeros(count, dtype=np.float64)
        positions = np.flatnonzero(available)
        if len(positions):
            stop = event_offsets[positions]
            raw = axis.ofi_prefix[stop] - axis.ofi_prefix[stop - horizon]
            depth_sum = _numeric_column(prestates, "bid_depth_topn_pre")[positions] + _numeric_column(
                prestates, "ask_depth_topn_pre"
            )[positions]
            valid_raw = np.isfinite(raw) & np.isfinite(depth_sum) & (depth_sum >= 0.0)
            normalized = np.zeros(len(positions), dtype=np.float64)
            normalized[valid_raw] = raw[valid_raw] / (
                np.abs(raw[valid_raw]) + depth_sum[valid_raw] + EPSILON
            )
            ofi[positions] = normalized
            available[positions[~valid_raw]] = False
        signed = side * ofi
        values[:, column[align_id]] = np.where(available, np.maximum(signed, 0.0), 0.0)
        values[:, column[oppose_id]] = np.where(available, np.maximum(-signed, 0.0), 0.0)
        coverage[:, column[align_id]] = available
        coverage[:, column[oppose_id]] = available

    trade_available = valid_offsets & (event_offsets >= 8) & (side != 0.0)
    tradeflow = np.zeros(count, dtype=np.float64)
    positions = np.flatnonzero(trade_available)
    if len(positions):
        stop = event_offsets[positions]
        signed_trade = axis.trade_prefix[stop] - axis.trade_prefix[stop - 8]
        absolute_trade = _rolling_abs_trade(axis.trade_prefix, stop, 8)
        tradeflow[positions] = signed_trade / (absolute_trade + EPSILON)
    signed_tradeflow = side * tradeflow
    values[:, column["x13_tradeflow8_align"]] = np.where(
        trade_available, np.maximum(signed_tradeflow, 0.0), 0.0
    )
    values[:, column["x14_tradeflow8_oppose"]] = np.where(
        trade_available, np.maximum(-signed_tradeflow, 0.0), 0.0
    )
    coverage[:, column["x13_tradeflow8_align"]] = trade_available
    coverage[:, column["x14_tradeflow8_oppose"]] = trade_available

    diagnostic_scores = diagnostic_scores or {}
    for factor_id, context_id in (
        ("f24_depth_c", "x16_depth_consuming"),
        ("f25_sweep_c", "x17_multilevel_sweep"),
        ("f23_instfill_c", "x18_instant_fill"),
    ):
        diagnostic, observed = _aligned_optional_scores(
            diagnostic_scores.get(factor_id), order_ids
        )
        values[:, column[context_id]] = diagnostic
        coverage[:, column[context_id]] = observed

    for horizon, align_id, oppose_id in (
        (8, "x19_trend8_align", "x20_trend8_oppose"),
        (32, "x21_trend32_align", "x22_trend32_oppose"),
    ):
        available = valid_offsets & (event_offsets >= horizon) & (side != 0.0)
        trend = np.zeros(count, dtype=np.float64)
        positions = np.flatnonzero(available)
        if len(positions):
            stop = event_offsets[positions]
            current = axis.microprice[stop]
            prior = axis.microprice[stop - horizon]
            scale = np.maximum(spread_raw[positions], tick)
            valid_trend = np.isfinite(current) & np.isfinite(prior) & np.isfinite(scale)
            trend_values = np.zeros(len(positions), dtype=np.float64)
            trend_values[valid_trend] = np.tanh(
                (current[valid_trend] - prior[valid_trend]) / scale[valid_trend]
            )
            trend[positions] = trend_values
            available[positions[~valid_trend]] = False
        signed_trend = side * trend
        values[:, column[align_id]] = np.where(available, np.maximum(signed_trend, 0.0), 0.0)
        values[:, column[oppose_id]] = np.where(available, np.maximum(-signed_trend, 0.0), 0.0)
        coverage[:, column[align_id]] = available
        coverage[:, column[oppose_id]] = available

    volatility_available = valid_offsets & (event_offsets >= 8)
    positions = np.flatnonzero(volatility_available)
    if len(positions):
        stop = event_offsets[positions]
        rms = _prior_rms(axis.microprice, axis.spread, stop, 8, tick)
        valid_rms = np.isfinite(rms)
        values[positions, column["x23_short_volatility"]] = np.where(
            valid_rms, rms / (1.0 + rms), 0.0
        )
        coverage[positions, column["x23_short_volatility"]] = valid_rms

        jumps = _prior_rolling_max(axis.jump_strength, stop, 8)
        valid_jump = np.isfinite(jumps)
        values[positions, column["x24_recent_jump"]] = np.where(
            valid_jump, np.clip(jumps, 0.0, 1.0), 0.0
        )
        coverage[positions, column["x24_recent_jump"]] = valid_jump

    same_prices = np.where(side[:, None] > 0.0, _object_column(prestates, "bid_prices_topn_pre")[:, None], _object_column(prestates, "ask_prices_topn_pre")[:, None])[:, 0]
    same_qty = np.where(side[:, None] > 0.0, _object_column(prestates, "bid_qty_topn_pre")[:, None], _object_column(prestates, "ask_qty_topn_pre")[:, None])[:, 0]
    opp_prices = np.where(side[:, None] > 0.0, _object_column(prestates, "ask_prices_topn_pre")[:, None], _object_column(prestates, "bid_prices_topn_pre")[:, None])[:, 0]
    opp_qty = np.where(side[:, None] > 0.0, _object_column(prestates, "ask_qty_topn_pre")[:, None], _object_column(prestates, "bid_qty_topn_pre")[:, None])[:, 0]
    for prices, quantities, context_id in (
        (same_prices, same_qty, "x25_same_book_frontloaded"),
        (opp_prices, opp_qty, "x26_opponent_book_frontloaded"),
    ):
        target = column[context_id]
        old_scores = np.zeros(count) if retain_reference else None
        scores, observed = _frontloaded_vectors(prices, quantities, tick, decay_ticks=book_decay_ticks if contract_v2 else None,
            reference_scores=old_scores)
        if retain_reference:
            reference_values[context_id], reference_coverage[context_id] = old_scores, observed.copy()
        values[:, target] = scores
        coverage[:, target] = observed

    same_best_qty = _numeric_column(prestates, "same_best_qty_pre")
    opponent_best_qty = _numeric_column(prestates, "opponent_best_qty_pre")
    best_sum = same_best_qty + opponent_best_qty
    valid_best = np.isfinite(best_sum) & (best_sum > 0.0)
    values[:, column["x27_same_best_thickness"]] = np.where(
        valid_best, same_best_qty / (best_sum + EPSILON), 0.0
    )
    values[:, column["x28_opponent_best_thickness"]] = np.where(
        valid_best, opponent_best_qty / (best_sum + EPSILON), 0.0
    )
    coverage[:, column["x27_same_best_thickness"]] = valid_best
    coverage[:, column["x28_opponent_best_thickness"]] = valid_best

    if retain_reference:
        for name in ("x27_same_best_thickness", "x28_opponent_best_thickness"):
            reference_values[name], reference_coverage[name] = values[:, column[name]].copy(), coverage[:, column[name]].copy()
    if contract_v2:
        own_at, opp_at = column["x25_same_book_frontloaded"], column["x26_opponent_book_frontloaded"]
        joint = coverage[:, own_at] & coverage[:, opp_at] & (side != 0)
        own, opp = values[:, own_at].copy(), values[:, opp_at].copy()
        values[:, own_at] = np.where(joint, (own + opp) / 2, 0.0)
        values[:, opp_at] = np.where(joint, own - opp, 0.0)
        coverage[:, own_at] = coverage[:, opp_at] = joint
        valid_best &= (same_best_qty >= 0) & (opponent_best_qty >= 0) & (side != 0)
        values[:, column["x27_same_best_thickness"]] = np.divide(
            same_best_qty - opponent_best_qty, best_sum, out=np.zeros(count), where=valid_best)
        values[:, column["x28_opponent_best_thickness"]] = np.where(valid_best, -np.expm1(-best_sum / depth_scale), 0.0)
        coverage[:, column["x27_same_best_thickness"]] = valid_best
        coverage[:, column["x28_opponent_best_thickness"]] = valid_best

    lower = np.array([-1.0 if name in SIGNED_ORDER_CONTEXT_IDS else 0.0 for name in output_ids])
    from .visible_candidate_policy import active_policy
    visibility = active_policy()
    if visibility is not None:
        pure = np.isin(order_ids, tuple(visibility.pure_ids))
        for name in ('x02_queue_crowded', 'x06_passive_neartouch'):
            values[pure, column[name]] = 0.0
            coverage[pure, column[name]] = True
        if scale_comparison is not None:
            # 两种尺度共用公开A资格；缺少A时近触贡献确定为零。
            for version in ('old','new'):
                scale_comparison[version+'_context'][pure] = 0.0
                scale_comparison[version+'_coverage'][pure] = True
    if input_options is not None and input_options.public_order_behavior:
        initial = lifecycle.visible_initial_quantity.to_numpy(np.int64) > 0
        pure = ~lifecycle.visible_has_add.to_numpy(bool)
        values[initial,column['x15_aggressive']] = 1.
        coverage[initial,column['x15_aggressive']] = True
        values[pure,column['x02_queue_crowded']] = 0.
        coverage[pure,column['x02_queue_crowded']] = True
        from .formal_factor_input import display_marketability
        displayed_m = display_marketability(lifecycle, prestates, marketability_scale, tick, options=input_options)
        displayed = lifecycle.visible_has_add.to_numpy(bool)
        prices = lifecycle.submit_price_tick.to_numpy(float)
        same = np.where(side > 0,best_bid,best_ask)
        valid = displayed & np.isfinite(prices) & np.isfinite(same) & np.isfinite(displayed_m)
        values[:,column['x06_passive_neartouch']] = np.where(valid & (np.abs(prices-same)<=tick+EPSILON),1.-displayed_m,0.)
        coverage[:,column['x06_passive_neartouch']] = valid | ~displayed
    np.clip(values, lower, 1.0, out=values)
    coverage_counts = coverage.sum(axis=0, dtype=np.int64)
    denominator = max(count, 1)
    telemetry = {
        "event_history_scan_count": 1,
        "event_axis_count": int(len(axis.positions)),
        "order_count": int(count),
        "coverage_by_context": {
            context_id: float(coverage_counts[position] / denominator)
            for position, context_id in enumerate(output_ids)
        },
        "missing_by_context": {
            context_id: int(count - coverage_counts[position])
            for position, context_id in enumerate(output_ids)
        },
        "post_cutoff_input_count": 0,
    }
    return ContextMatrixResult(
        order_ids=order_ids,
        ids=output_ids,
        values=values,
        coverage=coverage,
        telemetry=telemetry,
        event_axis=axis,
        scale_comparison=scale_comparison,
        reference_contexts=(ContextMatrixResult(order_ids=order_ids, ids=tuple(reference_values),
            values=np.clip(np.column_stack(list(reference_values.values())), 0., 1.),
            coverage=np.column_stack([reference_coverage[name] for name in reference_values]),
            telemetry={"input_contract":"same order prestate; historical context formulas"}) if retain_reference else None),
    )


def build_window_state_vector(
    lifecycle: pd.DataFrame,
    event_prestate: pd.DataFrame,
    order_contexts: ContextMatrixResult,
    *,
    market_impacts: pd.DataFrame | None = None,
    state_ids: tuple[str, ...] | None = None,
) -> WindowStateResult:
    """Build the 12 full-window states without constructing time buckets."""

    requested = WINDOW_STATE_IDS if state_ids is None else tuple(state_ids)
    if not requested or len(set(requested)) != len(requested) or set(requested) - set(WINDOW_STATE_IDS):
        raise ValueError("historical state selection must be nonempty, known and unique")
    _validate_evidence_timestamps(lifecycle, "submit_ts", "lifecycle")
    _validate_evidence_timestamps(event_prestate, "ts", "event_prestate")
    impacts = market_impacts if market_impacts is not None else pd.DataFrame()
    if not impacts.empty and "shock_ts" in impacts:
        _validate_evidence_timestamps(impacts, "shock_ts", "market_impacts")
    axis = (
        order_contexts.event_axis
        if isinstance(order_contexts.event_axis, _EventAxis)
        else _build_event_axis(event_prestate, impacts)
    )
    values = np.zeros(len(WINDOW_STATE_IDS), dtype=np.float64)
    coverage = np.zeros(len(WINDOW_STATE_IDS), dtype=bool)
    at = {name: position for position, name in enumerate(WINDOW_STATE_IDS)}

    micro = axis.microprice
    spread = np.maximum(axis.spread, 1.0)
    valid_pair = (
        np.isfinite(micro[1:])
        & np.isfinite(micro[:-1])
        & np.isfinite(spread[1:])
        & (spread[1:] > 0.0)
    )
    raw_changes = np.diff(micro)[valid_pair]
    normalized_changes = raw_changes / spread[1:][valid_pair]
    nonzero = normalized_changes[np.isfinite(normalized_changes) & (normalized_changes != 0.0)]
    enough_moments = len(nonzero) >= 8
    if enough_moments:
        skew_value = float(skew(nonzero, bias=False)) if "z01_return_skew_signed" in requested else math.nan
        kurtosis_value = float(kurtosis(nonzero, fisher=False, bias=False))
        if math.isfinite(skew_value):
            values[at["z01_return_skew_signed"]] = skew_value / (1.0 + abs(skew_value))
            coverage[at["z01_return_skew_signed"]] = True
        if math.isfinite(kurtosis_value):
            excess = max(kurtosis_value - 3.0, 0.0)
            values[at["z02_return_excess_kurtosis"]] = excess / (1.0 + excess)
            coverage[at["z02_return_excess_kurtosis"]] = True
        squares = nonzero * nonzero
        denominator = float(np.sum(squares))
        values[at["z03_semivariance_asymmetry"]] = float(
            (np.sum(squares[nonzero > 0.0]) - np.sum(squares[nonzero < 0.0]))
            / (denominator + EPSILON)
        )
        coverage[at["z03_semivariance_asymmetry"]] = True

    finite_micro = micro[np.isfinite(micro)]
    finite_changes = raw_changes[np.isfinite(raw_changes)]
    total_variation = float(np.sum(np.abs(finite_changes)))
    if len(finite_micro) >= 2 and total_variation > 0.0:
        values[at["z04_path_efficiency"]] = float(
            abs(finite_micro[-1] - finite_micro[0]) / (total_variation + EPSILON)
        )
        coverage[at["z04_path_efficiency"]] = True
        running_peak = np.maximum.accumulate(finite_micro)
        drawdown = float(np.max(running_peak - finite_micro))
        finite_spread = axis.spread[np.isfinite(axis.spread) & (axis.spread > 0.0)]
        if len(finite_spread):
            scaled = drawdown / (float(np.median(finite_spread)) + EPSILON)
            values[at["z05_max_drawdown_strength"]] = scaled / (1.0 + scaled)
            coverage[at["z05_max_drawdown_strength"]] = True

        rms = float(np.sqrt(np.mean(normalized_changes * normalized_changes)))
        if math.isfinite(rms):
            values[at["z08_realized_volatility"]] = rms / (1.0 + rms)
            coverage[at["z08_realized_volatility"]] = True
        change_jump = axis.jump_strength[:-1][valid_pair]
        absolute = np.abs(raw_changes)
        if len(change_jump) == len(absolute):
            values[at["z09_jump_variation_share"]] = float(
                np.sum(absolute[change_jump > 0.0]) / (np.sum(absolute) + EPSILON)
            )
            coverage[at["z09_jump_variation_share"]] = True

    trade_mask = axis.trade_mask
    trade_prices = _numeric(axis.frame.loc[trade_mask, "price_tick"])
    trade_prices = trade_prices[np.isfinite(trade_prices)]
    trade_count = int(len(trade_prices))
    if trade_count:
        _, counts = np.unique(trade_prices, return_counts=True)
        if len(counts) == 1:
            concentration = 1.0
        else:
            probabilities = counts.astype(np.float64) / float(np.sum(counts))
            entropy = -float(np.sum(probabilities * np.log(probabilities)))
            concentration = 1.0 - entropy / math.log(len(counts))
        values[at["z06_trade_price_concentration"]] = concentration
        coverage[at["z06_trade_price_concentration"]] = True

        trade_sign = axis.trade_sign[trade_mask]
        price_changes = np.diff(trade_prices)
        usable = min(len(price_changes), max(len(trade_sign) - 1, 0))
        if usable:
            resonance = trade_sign[1 : usable + 1] * np.sign(price_changes[:usable])
            resonance = resonance[np.isfinite(resonance)]
            if len(resonance):
                values[at["z07_price_trade_resonance_signed"]] = float(np.mean(resonance))
                coverage[at["z07_price_trade_resonance_signed"]] = True

        finite_spread = axis.spread[np.isfinite(axis.spread) & (axis.spread > 0.0)]
        if len(finite_changes) and len(finite_spread):
            elasticity = float(np.sum(np.abs(finite_changes))) / (
                trade_count * float(np.median(finite_spread)) + EPSILON
            )
            values[at["z10_local_count_illiquidity"]] = elasticity / (1.0 + elasticity)
            coverage[at["z10_local_count_illiquidity"]] = True

    context_count_mask = np.ones(len(order_contexts.order_ids), dtype=bool)
    if "count_eligible_pre" in lifecycle:
        context_count_mask = (
            lifecycle.set_index("order_id")["count_eligible_pre"]
            .reindex(order_contexts.order_ids)
            .fillna(False)
            .to_numpy(dtype=bool)
        )
    for context_token, state_id in (
        ("x01", "z11_average_spread_wide"),
        ("x03", "z12_average_opponent_thin"),
    ):
        context_position = _context_position(order_contexts.ids, context_token)
        denominator = int(np.count_nonzero(context_count_mask))
        if denominator:
            values[at[state_id]] = float(
                np.sum(order_contexts.values[context_count_mask, context_position]) / denominator
            )
            coverage[at[state_id]] = True

    np.clip(values, -1.0, 1.0, out=values)
    for state_id in set(WINDOW_STATE_IDS) - SIGNED_WINDOW_STATE_IDS:
        values[at[state_id]] = max(values[at[state_id]], 0.0)
    telemetry = {
        "event_history_scan_count": 1,
        "event_axis_count": int(len(axis.positions)),
        "time_bucket_column_count": 0,
        "nonzero_return_count": int(len(nonzero)),
        "trade_count": trade_count,
        "coverage_by_state": {
            state_id: bool(coverage[position])
            for position, state_id in enumerate(WINDOW_STATE_IDS) if state_id in requested
        },
        "post_cutoff_input_count": 0,
    }
    return WindowStateResult(
        ids=requested,
        values=values[[at[name] for name in requested]],
        coverage=coverage[[at[name] for name in requested]],
        telemetry=telemetry,
    )


def _build_event_axis(
    event_prestate: pd.DataFrame,
    market_impacts: pd.DataFrame,
) -> _EventAxis:
    _require_columns(
        event_prestate,
        (
            "event_pos",
            "ts",
            "event_leg",
            "action_side",
            "price_tick",
            "spread_ticks_pre",
            "microprice_tick_pre",
        ),
        "event_prestate",
    )
    # 事件轴只保留上下文与窗口状态实际使用的列，盘口列表仍由订单上下文读取。
    columns = ("event_pos", "seq", "ts", "event_leg", "action_side", "price_tick",
        "spread_ticks_pre", "microprice_tick_pre", "best_bid_tick_pre", "best_ask_tick_pre",
        "best_bid_qty_pre", "best_ask_qty_pre", "trade_direction", "last_trade_direction_pre")
    source = pd.DataFrame(event_prestate, copy=False)
    ordered = source.loc[:, [name for name in columns if name in source]].sort_values(
        ["event_pos", "seq"], kind="mergesort")
    frame = ordered.drop_duplicates("event_pos", keep="first").reset_index(drop=True)
    positions = pd.to_numeric(frame["event_pos"], errors="raise").to_numpy(
        dtype=np.int64, copy=True
    )
    if len(positions) and np.any(np.diff(positions) <= 0):
        raise ValueError("event_prestate event_pos must be strictly ordered")
    timestamps_ns = to_datetime(frame["ts"], errors="raise").astype("int64").to_numpy(copy=True)
    best_bid = _numeric_column(frame, "best_bid_tick_pre")
    best_ask = _numeric_column(frame, "best_ask_tick_pre")
    best_bid_qty = _numeric_column(frame, "best_bid_qty_pre")
    best_ask_qty = _numeric_column(frame, "best_ask_qty_pre")
    spread = _numeric(frame["spread_ticks_pre"])
    microprice = _numeric(frame["microprice_tick_pre"])

    ofi = np.zeros(len(frame), dtype=np.float64)
    if len(frame) > 1:
        new_bid = best_bid[1:]
        old_bid = best_bid[:-1]
        new_ask = best_ask[1:]
        old_ask = best_ask[:-1]
        valid = (
            np.isfinite(new_bid)
            & np.isfinite(old_bid)
            & np.isfinite(new_ask)
            & np.isfinite(old_ask)
            & np.isfinite(best_bid_qty[1:])
            & np.isfinite(best_bid_qty[:-1])
            & np.isfinite(best_ask_qty[1:])
            & np.isfinite(best_ask_qty[:-1])
        )
        contribution = (
            (new_bid >= old_bid) * best_bid_qty[1:]
            - (new_bid <= old_bid) * best_bid_qty[:-1]
            - (new_ask <= old_ask) * best_ask_qty[1:]
            + (new_ask >= old_ask) * best_ask_qty[:-1]
        )
        ofi[1:] = np.where(valid, contribution, 0.0)
    ofi_prefix = np.concatenate(([0.0], np.cumsum(ofi, dtype=np.float64)))

    trade_mask = frame["event_leg"].astype("string").str.startswith("trade").to_numpy()
    trade_sign = _event_trade_signs(frame, trade_mask=trade_mask)
    trade_prefix = np.concatenate(([0.0], np.cumsum(trade_sign, dtype=np.float64)))
    bid_age = _quote_age_seconds(best_bid, timestamps_ns)
    ask_age = _quote_age_seconds(best_ask, timestamps_ns)
    jump = np.zeros(len(frame), dtype=np.float64)
    if not market_impacts.empty and {
        "shock_event_pos",
        "volatility_jump_strength",
    }.issubset(market_impacts.columns):
        impact_positions = pd.to_numeric(
            market_impacts["shock_event_pos"], errors="coerce"
        ).to_numpy(dtype=np.float64)
        strengths = _numeric(market_impacts["volatility_jump_strength"])
        # The zero-initialized maximum ignores nonpositive strengths, including -0.
        valid = (np.isfinite(impact_positions) & np.isfinite(strengths) & (strengths > 0.0)
            & (impact_positions >= -(2. ** 63)) & (impact_positions < 2. ** 63))
        requested = impact_positions[valid].astype(np.int64)
        offsets = np.searchsorted(positions, requested)
        inside = offsets < len(positions)
        matched = np.zeros(len(offsets), dtype=bool)
        matched[inside] = positions[offsets[inside]] == requested[inside]
        np.maximum.at(jump, offsets[matched], strengths[valid][matched])
    readonly_arrays = (
        positions,
        timestamps_ns,
        best_bid,
        best_ask,
        best_bid_qty,
        best_ask_qty,
        spread,
        microprice,
        ofi_prefix,
        trade_prefix,
        trade_mask,
        trade_sign,
        bid_age,
        ask_age,
        jump,
    )
    for array in readonly_arrays:
        array.setflags(write=False)
    return _EventAxis(
        frame=frame,
        positions=positions,
        timestamps_ns=timestamps_ns,
        best_bid=best_bid,
        best_ask=best_ask,
        best_bid_qty=best_bid_qty,
        best_ask_qty=best_ask_qty,
        spread=spread,
        microprice=microprice,
        ofi_prefix=ofi_prefix,
        trade_prefix=trade_prefix,
        trade_mask=trade_mask,
        trade_sign=trade_sign,
        bid_age_seconds=bid_age,
        ask_age_seconds=ask_age,
        jump_strength=jump,
        position_to_offset=MappingProxyType(
            {int(position): offset for offset, position in enumerate(positions)}
        ),
    )


def _event_trade_signs(frame: pd.DataFrame, *, trade_mask: np.ndarray | None = None) -> np.ndarray:
    leg = (frame["event_leg"].astype("string").str.startswith("trade").to_numpy()
        if trade_mask is None else trade_mask)
    result = np.zeros(len(frame), dtype=np.float64)
    if "trade_direction" in frame:
        candidate = _numeric(frame["trade_direction"])
        result[leg & np.isfinite(candidate)] = np.sign(candidate[leg & np.isfinite(candidate)])
    if "last_trade_direction_pre" in frame and len(frame) > 1:
        next_direction = _numeric(frame["last_trade_direction_pre"])[1:]
        use = leg[:-1] & (result[:-1] == 0.0) & np.isfinite(next_direction)
        result[:-1][use] = np.sign(next_direction[use])
    side = normalized_text(frame["action_side"].astype("string"), strip=True)
    fallback = np.where(side.eq("B"), 1.0, np.where(side.eq("S"), -1.0, 0.0))
    use = leg & (result == 0.0)
    result[use] = fallback[use]
    return result


def _quote_age_seconds(values: np.ndarray, timestamps_ns: np.ndarray) -> np.ndarray:
    if not len(values):
        return np.zeros(0, dtype=np.float64)
    unchanged = np.isfinite(values[1:]) & np.isfinite(values[:-1]) & (values[1:] == values[:-1])
    last_change = np.zeros(len(values), dtype=np.int64)
    last_change[1:] = np.where(unchanged, 0, np.arange(1, len(values), dtype=np.int64))
    np.maximum.accumulate(last_change, out=last_change)
    # 保持 int64 时间差后再转 float64，包含原实现的时间戳回退和溢出语义。
    return np.maximum((timestamps_ns - timestamps_ns[last_change]).astype(np.float64) / 1.0e9, 0.0)


def _context_order_prestate(frame: pd.DataFrame) -> pd.DataFrame:
    columns = ("action_order_id", "event_pos", "spread_ticks_pre", "qty_ahead_pre",
        "opponent_depth_topn_pre", "book_imbalance_pre", "bid_depth_topn_pre", "ask_depth_topn_pre",
        "best_bid_tick_pre", "best_ask_tick_pre", "bid_prices_topn_pre", "ask_prices_topn_pre",
        "bid_qty_topn_pre", "ask_qty_topn_pre", "same_best_qty_pre", "opponent_best_qty_pre",
        "visible_display_best_bid_tick_pre", "visible_display_best_ask_tick_pre")
    source = pd.DataFrame(frame, copy=False)
    return source.loc[:, [name for name in columns if name in source]]


def _align_order_prestate(frame: pd.DataFrame, order_ids: np.ndarray) -> pd.DataFrame:
    if "action_order_id" in frame.columns:
        indexed = frame.drop_duplicates("action_order_id", keep="first").set_index(
            "action_order_id", drop=False
        )
    else:
        indexed = frame
    try:
        indexed.index = pd.Index(indexed.index.astype("int64"), name="order_id")
    except (TypeError, ValueError) as exc:
        raise ValueError("order_prestate index must contain order ids") from exc
    return indexed.reindex(order_ids)


def _order_event_offsets(
    prestates: pd.DataFrame,
    lifecycle: pd.DataFrame,
    axis: _EventAxis,
) -> np.ndarray:
    if "event_pos" in prestates:
        event_positions = _numeric(prestates["event_pos"])
    elif "submit_seq" in lifecycle and "seq" in axis.frame:
        seq_to_position = dict(
            zip(
                pd.to_numeric(axis.frame["seq"], errors="raise").astype("int64"),
                axis.positions,
                strict=True,
            )
        )
        event_positions = np.asarray(
            [seq_to_position.get(int(value), math.nan) for value in lifecycle["submit_seq"]],
            dtype=np.float64,
        )
    else:
        return np.full(len(lifecycle), -1, dtype=np.int64)
    result = np.full(len(event_positions), -1, dtype=np.int64)
    finite_positions = np.flatnonzero(np.isfinite(event_positions))
    if len(finite_positions) and len(axis.positions):
        requested = event_positions[finite_positions].astype(np.int64)
        offsets = np.searchsorted(axis.positions, requested)
        inside = offsets < len(axis.positions)
        matched = np.zeros(len(offsets), dtype=bool)
        matched[inside] = axis.positions[offsets[inside]] == requested[inside]
        result[finite_positions[matched]] = offsets[matched]
    return result


def _aligned_optional_scores(
    raw: object,
    order_ids: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    if raw is None:
        return np.zeros(len(order_ids), dtype=np.float64), np.zeros(len(order_ids), dtype=bool)
    if isinstance(raw, pd.Series):
        values = _numeric(raw.reindex(order_ids))
    else:
        values = np.asarray(raw, dtype=np.float64)
        if values.shape != order_ids.shape:
            raise ValueError("diagnostic score vector must match lifecycle order axis")
    observed = np.isfinite(values)
    if np.any(observed & ((values < 0.0) | (values > 1.0))):
        raise ValueError("diagnostic scores must be inside [0, 1]")
    return np.where(observed, values, 0.0), observed


def _prior_rms(
    microprice: np.ndarray,
    spread: np.ndarray,
    stops: np.ndarray,
    horizon: int,
    tick_size: float,
) -> np.ndarray:
    changes = np.diff(microprice) / np.maximum(spread[1:], tick_size)
    valid = np.isfinite(changes)
    squared_prefix = np.concatenate(
        ([0.0], np.cumsum(np.where(valid, changes * changes, 0.0)))
    )
    valid_prefix = np.concatenate(([0], np.cumsum(valid, dtype=np.int64)))
    starts = stops - horizon
    sums = squared_prefix[stops] - squared_prefix[starts]
    counts = valid_prefix[stops] - valid_prefix[starts]
    result = np.full(len(stops), np.nan, dtype=np.float64)
    complete = counts == horizon
    result[complete] = np.sqrt(sums[complete] / float(horizon))
    return result


def _prior_rolling_max(values: np.ndarray, stops: np.ndarray, horizon: int) -> np.ndarray:
    windows = np.lib.stride_tricks.sliding_window_view(values, horizon)
    selected = windows[stops - horizon]
    complete = np.isfinite(selected).all(axis=1)
    result = np.full(len(stops), np.nan, dtype=np.float64)
    result[complete] = np.max(selected[complete], axis=1)
    return result


def _rolling_abs_trade(prefix: np.ndarray, stops: np.ndarray, horizon: int) -> np.ndarray:
    increments = np.diff(prefix)
    absolute_prefix = np.concatenate(([0.0], np.cumsum(np.abs(increments))))
    return absolute_prefix[stops] - absolute_prefix[stops - horizon]


def _frontloaded(levels: object, quantities: object, tick_size: float, decay_ticks: float | None = None) -> tuple[float, bool]:
    if not isinstance(levels, (Sequence, np.ndarray)) or isinstance(levels, (str, bytes)):
        return 0.0, False
    if not isinstance(quantities, (Sequence, np.ndarray)) or isinstance(quantities, (str, bytes)):
        return 0.0, False
    pairs = []
    for level, quantity in zip(levels, quantities):
        try:
            level_number = float(level)
            quantity_number = float(quantity)
        except (TypeError, ValueError):
            continue
        if math.isfinite(level_number) and math.isfinite(quantity_number) and quantity_number > 0.0:
            pairs.append((level_number, quantity_number))
    if not pairs:
        return 0.0, False
    if len(pairs) == 1:
        return 1.0, True
    best = pairs[0][0]
    distances = np.asarray([abs(level - best) / tick_size for level, _ in pairs])
    sizes = np.asarray([quantity for _, quantity in pairs])
    if decay_ticks is not None:
        return float(np.dot(sizes, np.exp(-distances / decay_ticks)) / sizes.sum()), True
    maximum = max(float(np.max(distances)), 1.0)
    score = 1.0 - float(np.sum(sizes * (distances / maximum))) / (
        float(np.sum(sizes)) + EPSILON
    )
    return min(max(score, 0.0), 1.0), True


def _frontloaded_vectors(
    levels: np.ndarray,
    quantities: np.ndarray,
    tick_size: float,
    *,
    decay_ticks: float | None = None,
    reference_scores: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorize the common fixed-depth list case with an exact fallback."""

    count = len(levels)
    if reference_scores is not None and reference_scores.shape != (count,):
        raise ValueError("reference frontload output must match the order axis")
    scores = np.zeros(count, dtype=np.float64)
    observed = np.zeros(count, dtype=bool)
    widths: dict[int, list[int]] = {}
    fallback: list[int] = []
    for position, (row_levels, row_quantities) in enumerate(
        zip(levels, quantities, strict=True)
    ):
        if (
            (type(row_levels) in (list, tuple, np.ndarray) or
                isinstance(row_levels, (Sequence, np.ndarray)) and not isinstance(row_levels, (str, bytes)))
            and (type(row_quantities) in (list, tuple, np.ndarray) or
                isinstance(row_quantities, (Sequence, np.ndarray)) and not isinstance(row_quantities, (str, bytes)))
            and len(row_levels) == len(row_quantities)
            and len(row_levels) > 0
        ):
            widths.setdefault(len(row_levels), []).append(position)
        else:
            fallback.append(position)
    for width, positions_list in widths.items():
        positions = np.asarray(positions_list, dtype=np.int64)
        try:
            price_matrix = np.asarray(
                [levels[position] for position in positions_list],
                dtype=np.float64,
            ).reshape(len(positions), width)
            quantity_matrix = np.asarray(
                [quantities[position] for position in positions_list],
                dtype=np.float64,
            ).reshape(len(positions), width)
        except (TypeError, ValueError):
            fallback.extend(positions_list)
            continue
        valid = (
            np.isfinite(price_matrix)
            & np.isfinite(quantity_matrix)
            & (quantity_matrix > 0.0)
        )
        row_observed = valid.any(axis=1)
        first = np.argmax(valid, axis=1)
        best = price_matrix[np.arange(len(positions)), first]
        distances = np.abs(price_matrix - best[:, None]) / tick_size
        masked_distances = np.where(valid, distances, 0.0)
        weights = np.where(valid, quantity_matrix, 0.0)
        totals = np.sum(weights, axis=1)
        if decay_ticks is None or reference_scores is not None:
            maximum = np.maximum(np.max(masked_distances, axis=1), 1.0)
            weighted_distance = np.sum(weights * (masked_distances / maximum[:, None]), axis=1)
            batch_scores = 1.0 - weighted_distance / (totals + EPSILON)
            if reference_scores is not None:
                reference_scores[positions] = np.where(row_observed, np.clip(batch_scores, 0., 1.), 0.)
        if decay_ticks is not None:
            batch_scores = np.divide(np.sum(weights * np.exp(-masked_distances / decay_ticks), axis=1), totals, out=np.zeros(len(positions)), where=totals > 0)
        scores[positions] = np.where(
            row_observed,
            np.clip(batch_scores, 0.0, 1.0),
            0.0,
        )
        observed[positions] = row_observed
    for position in fallback:
        scores[position], observed[position] = _frontloaded(
            levels[position], quantities[position], tick_size, decay_ticks
        )
        if reference_scores is not None:
            reference_scores[position] = _frontloaded(levels[position], quantities[position], tick_size)[0]
    return scores, observed


def _marketability_vector(
    side: np.ndarray,
    ord_type: np.ndarray,
    submit_price: np.ndarray,
    opponent_best: np.ndarray,
    same_best: np.ndarray,
    tick_size: float,
    scale_ticks: float = 1.0,
) -> tuple[np.ndarray, np.ndarray]:
    result = np.zeros(len(side), dtype=np.float64)
    observed = (side != 0.0) & np.isin(ord_type, ("M", "V"))
    result[observed] = 1.0
    for kind, effective in (("L", submit_price), ("U", same_best)):
        valid = (
            (side != 0.0)
            & (ord_type == kind)
            & np.isfinite(opponent_best)
            & (opponent_best > 0.0)
            & np.isfinite(effective)
            & (effective > 0.0)
        )
        gap = np.where(
            side > 0.0,
            np.maximum(opponent_best - effective, 0.0),
            np.maximum(effective - opponent_best, 0.0),
        )
        with np.errstate(under="ignore"):
            result[valid] = np.maximum(
                np.exp(-(gap[valid] / (tick_size * scale_ticks))),
                np.nextafter(np.float64(0.0), np.float64(1.0)),
            )
        observed |= valid
    return result, observed


def _context_position(ids: Sequence[str], prefix: str) -> int:
    matches = [position for position, value in enumerate(ids) if value == prefix or value.startswith(f"{prefix}_")]
    if len(matches) != 1:
        raise ValueError(f"context result must contain exactly one {prefix} column")
    return matches[0]


def _validate_evidence_timestamps(frame: pd.DataFrame, column: str, label: str, *, window_spec=None) -> None:
    if frame.empty or column not in frame:
        return
    timestamps = to_datetime(frame[column], errors="raise")
    if timestamps.isna().any():
        raise ValueError(f"{label}.{column} contains missing timestamps")
    normalised = timestamps.dt.normalize()
    if normalised.nunique() != 1:
        raise ValueError(f"{label} must contain exactly one stock-day")
    if window_spec is None:
        start = normalised.iloc[0] + EVIDENCE_START
        end = normalised.iloc[0] + EVIDENCE_END
    else:
        date = normalised.iloc[0].date()
        start = pd.Timestamp.combine(date, window_spec.evidence_start)
        end = pd.Timestamp.combine(date, window_spec.evidence_end_exclusive)
    if bool((timestamps >= end).any()):
        raise ValueError(f"{label}.{column} must be strictly before {end.time()}")
    if bool((timestamps < start).any()):
        raise ValueError(f"{label}.{column} must be inside [{start.time()}, {end.time()})")


def _numeric(values: pd.Series | object) -> np.ndarray:
    return pd.to_numeric(values, errors="coerce").to_numpy(dtype=np.float64, copy=True)


def _numeric_column(frame: pd.DataFrame, column: str) -> np.ndarray:
    if column not in frame:
        return np.full(len(frame), np.nan, dtype=np.float64)
    return _numeric(frame[column])


def _object_column(frame: pd.DataFrame, column: str) -> np.ndarray:
    if column not in frame:
        result = np.empty(len(frame), dtype=object)
        result[:] = None
        return result
    return frame[column].to_numpy(dtype=object, copy=False)


def _require_columns(frame: pd.DataFrame, columns: Sequence[str], label: str) -> None:
    missing = sorted(set(columns).difference(frame.columns))
    if missing:
        raise KeyError(f"{label} is missing required columns: {missing}")


def _positive(value: object, label: str) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError(f"{label} must be finite and positive")
    return number
