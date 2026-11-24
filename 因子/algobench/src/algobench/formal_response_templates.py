"""Frozen response-template contracts for the final 29-member R family."""

from __future__ import annotations

from .formal_text import normalized_text

from dataclasses import dataclass
import hashlib
import json
import math
from types import MappingProxyType
from typing import Callable, Mapping, Sequence

import numpy as np
import pandas as pd

try:
    from numba import njit
except ImportError:  # pragma: no cover - optional developer dependency
    njit = None


RESPONSE_ACCELERATION_AVAILABLE = njit is not None
RESPONSE_EVENT_SCHEMA_VERSION = "response_event_v1"
RESPONSE_ACTION_SCHEMA_VERSION = "response_action_v1"
RESPONSE_ACTION_CONTRACT_VERSION = "response_action_contract_v1"
RESPONSE_SCORE_VERSION = "score_v1"
RESPONSE_WINDOW_START = "09:30:00"
RESPONSE_WINDOW_END_EXCLUSIVE = "09:35:00"
RESPONSE_HARD_GATE_SECONDS = 3.11
RESPONSE_RESIDUAL_QUANTITY_GATE = 0.10
THETA_PRICE_TICKS = 5.7707801635558535
THETA_MARKETABILITY_TICKS = 2.8853900817779268


@dataclass(frozen=True)
class ResponseValue:
    observed: bool
    value: float = 0.0
    reason: str = ""

    def __post_init__(self) -> None:
        value = float(self.value)
        if self.observed:
            if self.reason or not math.isfinite(value) or not 0.0 <= value <= 1.0:
                raise ValueError("observed response values must be finite in [0, 1]")
        elif not self.reason or value != 0.0:
            raise ValueError("unobservable response values require a reason and zero payload")
        object.__setattr__(self, "value", value)

    @classmethod
    def observed_value(cls, value: float) -> "ResponseValue":
        return cls(True, min(max(float(value), 0.0), 1.0), "")

    @classmethod
    def unobservable(cls, reason: str) -> "ResponseValue":
        return cls(False, 0.0, str(reason).strip())


@dataclass(frozen=True)
class ResponseTemplateSpec:
    factor_id: str
    specification_id: str
    event_predicate_id: str
    branch_to_action_profile: Mapping[str, str]
    ownership: str
    template_join_gate: str | None = None

    def __post_init__(self) -> None:
        branches = {
            str(key).strip(): str(value).strip()
            for key, value in self.branch_to_action_profile.items()
        }
        if (
            not self.factor_id.endswith(("_eventmatch_c", "_targetrepair_c"))
            or not self.specification_id.endswith("_v1")
            or self.event_predicate_id not in RESPONSE_EVENT_PREDICATE_IDS
            or not branches
            or any(not key or value not in RESPONSE_ACTION_PROFILE_IDS for key, value in branches.items())
            or self.ownership not in {"new", "old_or_new"}
        ):
            raise ValueError(f"invalid response template: {self.factor_id}")
        object.__setattr__(self, "branch_to_action_profile", MappingProxyType(branches))


@dataclass(frozen=True)
class _EncodedResponseEvents:
    event_arrays: tuple[np.ndarray, ...]
    event_specifications: np.ndarray
    event_profiles: np.ndarray
    event_sides: np.ndarray
    trigger_offsets: np.ndarray
    trigger_values: np.ndarray
    event_types: np.ndarray | None = None
    event_branches: np.ndarray | None = None
    grouped_event_indices: dict[tuple[int, int, int], np.ndarray] | None = None

    def __len__(self) -> int:
        return len(self.event_sides)


@dataclass(frozen=True)
class _EncodedResponseActions:
    action_arrays: tuple[np.ndarray, ...]
    audit_columns: Mapping[str, np.ndarray] | None = None

    def __len__(self) -> int:
        return len(self.action_arrays[0])


RESPONSE_EVENT_PREDICATE_IDS = frozenset(
    {
        "own_bbo_single_side_tick_change_v1",
        "opponent_bbo_single_side_tick_change_v1",
        "surviving_old_order_qty_ahead_strict_increase_v1",
        "trade_normal_qty_or_same_side_top5_depletion_v1",
        "complete_bbo_spread_strict_narrowing_v1",
        "complete_bbo_spread_strict_widening_v1",
        "observable_top5_imbalance_strict_sign_flip_v1",
        "ofi8_online_state_increment_aligned_v1",
        "ofi8_online_state_increment_opposed_v1",
        "ofi32_online_state_increment_aligned_v1",
        "ofi32_online_state_increment_opposed_v1",
        "tradeflow8_event_position_state_increment_aligned_v1",
        "tradeflow8_event_position_state_increment_opposed_v1",
        "microprice_trend8_online_state_increment_aligned_v1",
        "microprice_trend8_online_state_increment_opposed_v1",
        "microprice_trend32_online_state_increment_aligned_v1",
        "microprice_trend32_online_state_increment_opposed_v1",
        "microprice_sigma4_strict_gt_sigma32_complete32_v1",
        "adjacent_observable_microprice_jump_ge_one_tick_v1",
    }
)
RESPONSE_ACTION_PROFILE_IDS = frozenset(
    {
        "chase",
        "priority",
        "active_priority",
        "retreat",
        "target_repair_own",
        "target_repair_opp",
    }
)


def _spec(
    factor_id: str,
    predicate: str,
    branches: Mapping[str, str],
    ownership: str,
    *,
    gate: str | None = None,
) -> ResponseTemplateSpec:
    return ResponseTemplateSpec(
        factor_id=factor_id,
        specification_id=f"{factor_id.removesuffix('_c')}_v1",
        event_predicate_id=predicate,
        branch_to_action_profile=branches,
        ownership=ownership,
        template_join_gate=gate,
    )


RESPONSE_TEMPLATE_SPECS = (
    _spec("f42_bq_own_eventmatch_c", "own_bbo_single_side_tick_change_v1", {"aggressive": "chase", "retreat": "retreat"}, "old_or_new"),
    _spec("f42_bq_opp_eventmatch_c", "opponent_bbo_single_side_tick_change_v1", {"away": "chase", "toward": "retreat"}, "old_or_new"),
    _spec("f43_qdformal_eventmatch_c", "surviving_old_order_qty_ahead_strict_increase_v1", {"matched": "priority"}, "new"),
    _spec("f44_deplete_eventmatch_c", "trade_normal_qty_or_same_side_top5_depletion_v1", {"aligned": "active_priority", "opposed": "retreat"}, "old_or_new"),
    _spec("f45_spread_nar_eventmatch_c", "complete_bbo_spread_strict_narrowing_v1", {"matched": "active_priority"}, "new"),
    _spec("f45_spread_wid_eventmatch_c", "complete_bbo_spread_strict_widening_v1", {"matched": "retreat"}, "old_or_new"),
    _spec("f46_imbflip_eventmatch_c", "observable_top5_imbalance_strict_sign_flip_v1", {"aligned": "chase", "opposed": "retreat"}, "old_or_new"),
    _spec("f47_voljump_eventmatch_c", "microprice_sigma4_strict_gt_sigma32_complete32_v1", {"matched": "retreat"}, "old_or_new"),
    _spec("f66_algo_ofi8_align_eventmatch_c", "ofi8_online_state_increment_aligned_v1", {"aligned": "active_priority"}, "new"),
    _spec("f67_algo_ofi8_oppose_eventmatch_c", "ofi8_online_state_increment_opposed_v1", {"opposed": "retreat"}, "old_or_new"),
    _spec("f68_algo_ofi32_align_eventmatch_c", "ofi32_online_state_increment_aligned_v1", {"aligned": "active_priority"}, "new"),
    _spec("f69_algo_ofi32_oppose_eventmatch_c", "ofi32_online_state_increment_opposed_v1", {"opposed": "retreat"}, "old_or_new"),
    _spec("f70_algo_tradeflow8_align_eventmatch_c", "tradeflow8_event_position_state_increment_aligned_v1", {"aligned": "active_priority"}, "new"),
    _spec("f71_algo_tradeflow8_oppose_eventmatch_c", "tradeflow8_event_position_state_increment_opposed_v1", {"opposed": "retreat"}, "old_or_new"),
    _spec("f76_algo_trend8_align_eventmatch_c", "microprice_trend8_online_state_increment_aligned_v1", {"aligned": "chase"}, "new"),
    _spec("f77_algo_trend8_oppose_eventmatch_c", "microprice_trend8_online_state_increment_opposed_v1", {"opposed": "retreat"}, "old_or_new"),
    _spec("f78_algo_trend32_align_eventmatch_c", "microprice_trend32_online_state_increment_aligned_v1", {"aligned": "chase"}, "new"),
    _spec("f79_algo_trend32_oppose_eventmatch_c", "microprice_trend32_online_state_increment_opposed_v1", {"opposed": "retreat"}, "old_or_new"),
    _spec("f81_algo_recent_jump_eventmatch_c", "adjacent_observable_microprice_jump_ge_one_tick_v1", {"aligned": "chase", "opposed": "retreat"}, "old_or_new"),
    _spec("f42_bq_own_targetrepair_c", "own_bbo_single_side_tick_change_v1", {"aggressive": "target_repair_own", "retreat": "target_repair_own"}, "new", gate="target_changed_at_least_one_tick_v1"),
    _spec("f42_bq_opp_targetrepair_c", "opponent_bbo_single_side_tick_change_v1", {"away": "target_repair_opp", "toward": "target_repair_opp"}, "new", gate="target_changed_at_least_one_tick_v1"),
)
RESPONSE_TEMPLATE_BY_LOGIC = MappingProxyType(
    {spec.factor_id.removesuffix("_c"): spec for spec in RESPONSE_TEMPLATE_SPECS}
)


def _canonical_hash(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


RESPONSE_EVENT_SCHEMA = MappingProxyType(
    {
        "specification_id": RESPONSE_EVENT_SCHEMA_VERSION,
        "fields": (
            "event_id", "seq", "ts_ns", "event_type", "predicate_id", "branch",
            "response_side", "trigger_order_ids", "prestate", "poststate", "observable",
            "unobservable_reason",
        ),
        "top_n": 5,
        "epsilon": 1e-12,
    }
)
RESPONSE_ACTION_SCHEMA = MappingProxyType(
    {
        "specification_id": RESPONSE_ACTION_SCHEMA_VERSION,
        "fields": (
            "action_id", "action_order_id", "old_order_id", "side", "seq", "ts_ns",
            "action_kind", "profile_values", "pair_quality", "observable",
            "unobservable_reason",
        ),
    }
)
RESPONSE_ACTION_CONTRACT = MappingProxyType(
    {
        "specification_id": RESPONSE_ACTION_CONTRACT_VERSION,
        "functions": (
            "response_price_action_strength",
            "response_shrink_strength",
            "response_queue_improvement_strength",
            "response_marketability_gain",
            "response_pair_quality",
        ),
        "hard_gate_seconds": RESPONSE_HARD_GATE_SECONDS,
        "residual_quantity_gate": RESPONSE_RESIDUAL_QUANTITY_GATE,
        "theta_price_ticks": THETA_PRICE_TICKS,
        "theta_marketability_ticks": THETA_MARKETABILITY_TICKS,
    }
)
RESPONSE_EVENT_SCHEMA_HASH = _canonical_hash(dict(RESPONSE_EVENT_SCHEMA))
RESPONSE_ACTION_SCHEMA_HASH = _canonical_hash(dict(RESPONSE_ACTION_SCHEMA))
RESPONSE_ACTION_CONTRACT_HASH = _canonical_hash(dict(RESPONSE_ACTION_CONTRACT))
RESPONSE_SCORE_SCHEMA_HASH = _canonical_hash(
    {
        "specification_id": RESPONSE_SCORE_VERSION,
        "templates": [
            {
                "factor_id": spec.factor_id,
                "specification_id": spec.specification_id,
                "event_predicate_id": spec.event_predicate_id,
                "branch_to_action_profile": dict(spec.branch_to_action_profile),
                "template_join_gate": spec.template_join_gate,
                "ownership": spec.ownership,
                "projections": ["buy", "sell"],
            }
            for spec in RESPONSE_TEMPLATE_SPECS
        ],
    }
)
RESPONSE_REGISTRY_HASH = _canonical_hash(
    {
        "event_schema_hash": RESPONSE_EVENT_SCHEMA_HASH,
        "action_schema_hash": RESPONSE_ACTION_SCHEMA_HASH,
        "action_contract_hash": RESPONSE_ACTION_CONTRACT_HASH,
        "score_schema_hash": RESPONSE_SCORE_SCHEMA_HASH,
    }
)


def _number(value: object, reason: str) -> float | ResponseValue:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return ResponseValue.unobservable(reason)
    return result if math.isfinite(result) else ResponseValue.unobservable(reason)


def response_price_action_strength(
    directed_price_change_ticks: object, *, direction: str,
    theta_price_ticks: float = THETA_PRICE_TICKS,
) -> ResponseValue:
    value = _number(directed_price_change_ticks, "missing_directed_price_change_ticks")
    if isinstance(value, ResponseValue):
        return value
    if direction not in {"chase", "retreat"}:
        raise ValueError("response price direction must be chase or retreat")
    theta = float(theta_price_ticks)
    if not math.isfinite(theta) or theta <= 0.0:
        raise ValueError("theta_price_ticks must be positive")
    directed = value if direction == "chase" else -value
    return ResponseValue.observed_value(1.0 - math.exp(-max(directed, 0.0) / theta))


def response_shrink_strength(cancel_increment: object, remaining_before: object) -> ResponseValue:
    cancelled = _number(cancel_increment, "missing_cancel_increment")
    remaining = _number(remaining_before, "missing_cancel_remaining_before")
    if isinstance(cancelled, ResponseValue):
        return cancelled
    if isinstance(remaining, ResponseValue):
        return remaining
    if cancelled < 0.0 or remaining <= 0.0:
        return ResponseValue.unobservable("invalid_cancel_quantity")
    return ResponseValue.observed_value(cancelled / remaining)


def response_queue_improvement_strength(old_ahead: object, new_ahead: object) -> ResponseValue:
    old = _number(old_ahead, "missing_old_queue_ahead")
    new = _number(new_ahead, "missing_new_queue_ahead")
    if isinstance(old, ResponseValue):
        return old
    if isinstance(new, ResponseValue):
        return new
    if old < 0.0 or new < 0.0:
        return ResponseValue.unobservable("invalid_queue_ahead")
    return ResponseValue.observed_value((old - new) / max(old, 1.0))


def _marketability(price: float, opponent_bbo: float, side_sign: int, theta: float) -> float:
    gap = side_sign * (opponent_bbo - price)
    return math.exp(-max(gap, 0.0) / theta)


def response_marketability_gain(
    old_effective_price: object,
    new_effective_price: object,
    opponent_bbo_action_pre: object,
    *,
    side_sign: int,
    new_is_market: bool = False,
    theta_marketability_ticks: float = THETA_MARKETABILITY_TICKS,
) -> ResponseValue:
    if side_sign not in {-1, 1}:
        return ResponseValue.unobservable("invalid_side")
    old = _number(old_effective_price, "missing_old_effective_price")
    if isinstance(old, ResponseValue):
        return old
    theta = float(theta_marketability_ticks)
    if not math.isfinite(theta) or theta <= 0.0:
        raise ValueError("theta_marketability_ticks must be positive")
    bbo = _number(opponent_bbo_action_pre, "missing_opponent_bbo")
    if isinstance(bbo, ResponseValue):
        return bbo
    old_m = _marketability(old, bbo, side_sign, theta)
    if new_is_market:
        new_m = 1.0
    else:
        new = _number(new_effective_price, "missing_new_effective_price")
        if isinstance(new, ResponseValue):
            return new
        new_m = _marketability(new, bbo, side_sign, theta)
    return ResponseValue.observed_value(new_m - old_m)


def symmetric_ratio_distance(left: object, right: object) -> float:
    a = float(left)
    b = float(right)
    if not math.isfinite(a) or not math.isfinite(b) or a <= 0.0 or b <= 0.0:
        return math.inf
    return max(a, b) / min(a, b) - 1.0


def response_pair_quality(
    pair_wall_seconds: object,
    pair_event_distance: object,
    replacement_qty: object,
    cancel_remaining_before: object,
    *,
    theta_wall_seconds: float,
    theta_events: float,
    theta_qty: float,
) -> ResponseValue:
    values = (
        _number(pair_wall_seconds, "missing_pair_wall_seconds"),
        _number(pair_event_distance, "missing_pair_event_distance"),
        _number(replacement_qty, "missing_replacement_qty"),
        _number(cancel_remaining_before, "missing_cancel_remaining_before"),
    )
    for value in values:
        if isinstance(value, ResponseValue):
            return value
    wall, events, replacement, remaining = (float(value) for value in values)
    if wall < 0.0 or wall > RESPONSE_HARD_GATE_SECONDS or events < 0.0:
        return ResponseValue.observed_value(0.0)
    if replacement <= 0.0 or remaining <= 0.0:
        return ResponseValue.unobservable("invalid_pair_quantity")
    if symmetric_ratio_distance(replacement, remaining) > RESPONSE_RESIDUAL_QUANTITY_GATE:
        return ResponseValue.observed_value(0.0)
    scales = (float(theta_wall_seconds), float(theta_events), float(theta_qty))
    if any(not math.isfinite(value) or value <= 0.0 for value in scales):
        raise ValueError("response pair scales must be positive")
    residual = abs(math.log(replacement / remaining))
    value = math.sqrt(
        math.exp(-wall / scales[0]) * math.exp(-events / scales[1])
    ) * math.exp(-residual / scales[2])
    return ResponseValue.observed_value(value)


def response_target_repair_strength(
    old_price: object, new_price: object, target_price: object, tick: object
) -> ResponseValue:
    values = (
        _number(old_price, "missing_old_effective_price"),
        _number(new_price, "missing_new_effective_price"),
        _number(target_price, "missing_target_price"),
        _number(tick, "missing_tick"),
    )
    for value in values:
        if isinstance(value, ResponseValue):
            return value
    old, new, target, tick_value = (float(value) for value in values)
    if tick_value <= 0.0:
        return ResponseValue.unobservable("invalid_tick")
    old_error = abs(old - target)
    if old_error < tick_value:
        return ResponseValue.observed_value(0.0)
    new_error = abs(new - target)
    return ResponseValue.observed_value(
        (old_error - new_error) / max(old_error, tick_value)
    )


def response_event_action_kernel(
    event_ts_ns: int,
    action_ts_ns: int,
    event_seq: int,
    action_seq: int,
    *,
    theta_wall_seconds: float,
    theta_events: float,
) -> float:
    if action_seq <= event_seq:
        return 0.0
    delta_ns = int(action_ts_ns) - int(event_ts_ns)
    if delta_ns < 0 or delta_ns > round(RESPONSE_HARD_GATE_SECONDS * 1e9):
        return 0.0
    delta_seconds = delta_ns / 1e9
    delta_events = int(action_seq) - int(event_seq)
    return math.sqrt(
        math.exp(-delta_seconds / float(theta_wall_seconds))
        * math.exp(-delta_events / float(theta_events))
    )


def observed_max(values: Sequence[ResponseValue]) -> ResponseValue:
    unavailable = sorted({value.reason for value in values if not value.observed})
    if unavailable:
        return ResponseValue.unobservable("|".join(unavailable))
    return ResponseValue.observed_value(max((value.value for value in values), default=0.0))


def evaluate_columnar_exact(
    function: Callable[..., ResponseValue],
    columns: Sequence[Sequence[object]],
    *,
    kwargs: Mapping[str, object] | None = None,
) -> tuple[np.ndarray, np.ndarray, tuple[str, ...]]:
    if not columns:
        raise ValueError("columnar response evaluation requires input columns")
    length = len(columns[0])
    if any(len(column) != length for column in columns):
        raise ValueError("response input columns must have equal length")
    results = [
        function(*(column[position] for column in columns), **dict(kwargs or {}))
        for position in range(length)
    ]
    return (
        np.asarray([value.value for value in results], dtype=np.float64),
        np.asarray([value.observed for value in results], dtype=bool),
        tuple(value.reason for value in results),
    )


def _empty_encoded_response_events() -> _EncodedResponseEvents:
    empty_float = np.empty(0, dtype=np.float64)
    empty_int = np.empty(0, dtype=np.int64)
    return _EncodedResponseEvents(
        event_arrays=(
            empty_int,
            empty_int.copy(),
            empty_float,
            empty_float.copy(),
            empty_float.copy(),
            empty_float.copy(),
            np.empty(0, dtype=np.int8),
            empty_float.copy(),
            empty_float.copy(),
        ),
        event_specifications=np.empty((0, 0), dtype=np.int16),
        event_profiles=np.empty((0, 0), dtype=np.int8),
        event_sides=np.empty(0, dtype=np.int8),
        trigger_offsets=np.zeros(1, dtype=np.int64),
        trigger_values=empty_int.copy(),
        event_types=np.empty(0, dtype=object),
    )


def _encoded_response_source_rows(frame):
    keys = ('seq', 'event_pos', 'action_order_id')
    if any(frame[name].dtype != np.dtype(np.int64) for name in keys):
        return None
    seq, positions, orders = (frame[name].to_numpy(copy=False) for name in keys)
    if np.any(seq[1:] < seq[:-1]) or np.any(positions[1:] < positions[:-1]):
        return None
    right = np.flatnonzero(seq[1:] == seq[:-1]) + 1
    if not len(right):
        ends = np.arange(len(seq) + 1, dtype=np.int64)
        return frame, ends[:-1], ends[1:], orders
    left = right - 1
    if (np.any(right[1:] == right[:-1] + 1) or not np.array_equal(positions[left], positions[right])
            or isinstance(frame['event_leg'].dtype, pd.CategoricalDtype)):
        return None
    leg_order = pd.Index(('cancel', 'order', 'trade_ask', 'trade_bid'))
    first_leg, second_leg = np.split(leg_order.get_indexer(frame['event_leg'].iloc[np.r_[left, right]]), 2)
    if np.any(first_leg < 0) or np.any(second_leg < 0):
        return None
    same_leg = first_leg == second_leg
    same_order = orders[left] == orders[right]
    if np.any(same_leg & same_order):
        raise ValueError("event_prestate contains duplicate response action legs")
    swap = (first_leg > second_leg) | (same_leg & (orders[left] > orders[right]))
    selected = np.ones(len(seq), dtype=bool)
    selected[right] = False
    first_rows = np.flatnonzero(selected)
    groups = np.searchsorted(first_rows, left)
    first_rows[groups[swap]] = right[swap]
    order = np.arange(len(seq), dtype=np.int64)
    order[left[swap]], order[right[swap]] = right[swap], left[swap]
    selected[:] = True
    selected[right[same_order]] = False
    lengths = np.ones(len(first_rows), dtype=np.int64)
    lengths[groups[~same_order]] = 2
    ends = np.empty(len(lengths) + 1, dtype=np.int64)
    ends[0] = 0
    np.cumsum(lengths, out=ends[1:])
    return frame.iloc[first_rows], ends[:-1], ends[1:], orders[order[selected]]


def build_response_event_table(
    event_prestate: pd.DataFrame, *, encoded_only: bool = False
) -> pd.DataFrame | _EncodedResponseEvents:
    """Materialize every frozen side-specific predicate from one causal event stream."""

    if not isinstance(event_prestate, pd.DataFrame):
        raise TypeError("event_prestate must be a DataFrame")
    if int(event_prestate.attrs.get("top_n", -1)) != 5:
        raise ValueError("response_event_v1 requires event_prestate top_n=5")
    required = {
        "seq", "ts", "event_pos", "etype", "event_leg", "action_order_id",
        "action_side", "ord_type", "price_tick", "qty", "best_bid_tick_pre",
        "best_ask_tick_pre", "best_bid_qty_pre", "best_ask_qty_pre",
        "bid_depth_topn_pre", "ask_depth_topn_pre", "spread_ticks_pre",
        "book_imbalance_pre", "microprice_tick_pre", "last_trade_direction_pre",
        "recent_trade_count_pre", "recent_trade_qty_pre",
    }
    missing = sorted(required.difference(event_prestate.columns))
    if missing:
        raise KeyError(f"event_prestate missing response columns: {missing}")
    if event_prestate.empty:
        if encoded_only:
            return _empty_encoded_response_events()
        result = pd.DataFrame(columns=tuple(RESPONSE_EVENT_SCHEMA["fields"]))
        result.attrs.update(_response_event_attrs())
        return result
    encoded_sources = _encoded_response_source_rows(event_prestate) if encoded_only else None
    if encoded_sources is None:
        ordered = event_prestate.loc[:, [name for name in event_prestate.columns if name in required]].sort_values(
            ["event_pos", "seq", "event_leg", "action_order_id"], kind="mergesort"
        )
        if ordered.duplicated(["seq", "event_leg", "action_order_id"]).any():
            raise ValueError("event_prestate contains duplicate response action legs")
        unique = ordered.drop_duplicates(["seq"], keep="first").reset_index(drop=True)
    else:
        unique, source_trigger_starts, source_trigger_stops, trigger_pair_values = encoded_sources
    if len(unique) < 2:
        if encoded_only:
            return _empty_encoded_response_events()
        result = pd.DataFrame(columns=tuple(RESPONSE_EVENT_SCHEMA["fields"]))
        result.attrs.update(_response_event_attrs())
        return result
    sequence = pd.to_numeric(unique["seq"], errors="raise").to_numpy(dtype=np.int64)
    if np.any(sequence[1:] <= sequence[:-1]):
        raise ValueError("response events require strictly increasing seq")
    timestamp_ns = pd.to_datetime(unique["ts"], errors="raise").astype("int64").to_numpy()
    numeric = lambda name: pd.to_numeric(unique[name], errors="coerce").to_numpy(dtype=np.float64)
    bid = numeric("best_bid_tick_pre")
    ask = numeric("best_ask_tick_pre")
    bid_qty = numeric("best_bid_qty_pre")
    ask_qty = numeric("best_ask_qty_pre")
    bid_depth = numeric("bid_depth_topn_pre")
    ask_depth = numeric("ask_depth_topn_pre")
    spread = numeric("spread_ticks_pre")
    imbalance = numeric("book_imbalance_pre")
    microprice = numeric("microprice_tick_pre")
    ofi_increment = _ofi_increment(bid, ask, bid_qty, ask_qty)
    trade_sign = _trade_sign(unique)
    ofi8 = _online_ofi_state(ofi_increment, bid_depth, ask_depth, 8)
    ofi32 = _online_ofi_state(ofi_increment, bid_depth, ask_depth, 32)
    tradeflow8 = _online_tradeflow_state(trade_sign, 8)
    trend8 = _online_trend_state(microprice, spread, 8)
    trend32 = _online_trend_state(microprice, spread, 32)
    event_type = unique["etype"].astype(str).to_numpy()
    order_type = normalized_text(unique["ord_type"].astype(str)).to_numpy()
    action_side = unique["action_side"].astype(str).to_numpy()
    price_tick = numeric("price_tick")
    quantity = numeric("qty")
    recent_trade_count = numeric("recent_trade_count_pre")
    recent_trade_quantity = numeric("recent_trade_qty_pre")
    normalized_move = np.full(len(unique), np.nan, dtype=np.float64)
    valid_move = np.isfinite(microprice[1:]) & np.isfinite(microprice[:-1])
    normalized_move[1:] = np.where(
        valid_move,
        np.abs(microprice[1:] - microprice[:-1]) / np.maximum(spread[:-1], 1.0),
        np.nan,
    )
    if encoded_only and encoded_sources is None:
        trigger_pairs = ordered.loc[:, ["seq", "action_order_id"]].copy()
        trigger_pairs["action_order_id"] = pd.to_numeric(
            trigger_pairs["action_order_id"], errors="coerce"
        )
        trigger_pairs = trigger_pairs.dropna(
            subset=["action_order_id"]
        ).drop_duplicates(["seq", "action_order_id"], keep="first")
        trigger_pair_sequences = pd.to_numeric(
            trigger_pairs["seq"], errors="raise"
        ).to_numpy(dtype=np.int64)
        trigger_pair_values = trigger_pairs["action_order_id"].to_numpy(
            dtype=np.int64
        )
        source_trigger_starts = np.searchsorted(
            trigger_pair_sequences, sequence, side="left"
        )
        source_trigger_stops = np.searchsorted(
            trigger_pair_sequences, sequence, side="right"
        )
    elif not encoded_only:
        grouped_triggers = {
            int(seq): tuple(
                dict.fromkeys(
                    int(value)
                    for value in pd.to_numeric(
                        group["action_order_id"], errors="coerce"
                    ).dropna()
                )
            )
            for seq, group in ordered.groupby("seq", sort=False)
        }
        trigger_payload_array = np.empty(len(unique), dtype=object)
        trigger_payload_array[:] = [
            grouped_triggers.get(int(value), ()) for value in sequence
        ]
    pieces: list[pd.DataFrame] = []
    encoded_pieces: list[
        tuple[np.ndarray, int, tuple[tuple[int, int], ...], str]
    ] = []
    if not encoded_only:
        state_columns = (
            "best_bid_tick_pre", "best_ask_tick_pre", "best_bid_qty_pre",
            "best_ask_qty_pre", "bid_depth_topn_pre", "ask_depth_topn_pre",
            "spread_ticks_pre", "book_imbalance_pre", "microprice_tick_pre",
            "action_side", "ord_type", "price_tick", "qty",
        )
        state_frame = unique.loc[:, state_columns].astype(object)
        state_payloads = state_frame.where(pd.notna(state_frame), None).to_dict(
            "records"
        )
        state_payload_array = np.empty(len(state_payloads), dtype=object)
        state_payload_array[:] = state_payloads

    def emit_many(
        selected: np.ndarray,
        side: str,
        predicate: str,
        branch: str,
    ) -> None:
        positions = np.flatnonzero(selected)
        if len(positions) == 0:
            return
        if encoded_only:
            assignments = _RESPONSE_EVENT_ASSIGNMENTS.get((predicate, branch), ())
            encoded_pieces.append(
                (positions, 0 if side == "B" else 1, assignments, branch)
            )
            return
        event_ids = np.char.add(
            np.char.add(sequence[positions].astype(str), f":{side}:"),
            predicate,
        )
        pieces.append(
            pd.DataFrame(
                {
                    "event_id": event_ids,
                    "seq": sequence[positions],
                    "ts_ns": timestamp_ns[positions],
                    "event_type": event_type[positions],
                    "predicate_id": predicate,
                    "branch": branch,
                    "response_side": side,
                    "trigger_order_ids": trigger_payload_array[positions],
                    "prestate": state_payload_array[positions],
                    "poststate": state_payload_array[positions + 1],
                    "observable": True,
                    "unobservable_reason": "",
                }
            )
        )

    eligible = np.arange(len(unique)) < len(unique) - 1
    priority = (
        eligible
        & (event_type == "order")
        & (order_type == "L")
        & np.isfinite(quantity)
        & (quantity > 0.0)
        & np.isfinite(price_tick)
    )
    emit_many(
        priority & (action_side == "B"),
        "B",
        "surviving_old_order_qty_ahead_strict_increase_v1",
        "matched",
    )
    emit_many(
        priority & (action_side == "S"),
        "S",
        "surviving_old_order_qty_ahead_strict_increase_v1",
        "matched",
    )

    bid_delta = np.full(len(unique), np.nan, dtype=np.float64)
    ask_delta = np.full(len(unique), np.nan, dtype=np.float64)
    quote_valid = (
        np.isfinite(bid[:-1])
        & np.isfinite(bid[1:])
        & np.isfinite(ask[:-1])
        & np.isfinite(ask[1:])
    )
    bid_delta[:-1] = np.where(quote_valid, bid[1:] - bid[:-1], np.nan)
    ask_delta[:-1] = np.where(quote_valid, ask[1:] - ask[:-1], np.nan)
    for selected, side, predicate, branch in (
        ((bid_delta > 0.0) & (ask_delta == 0.0), "B", "own_bbo_single_side_tick_change_v1", "aggressive"),
        ((bid_delta < 0.0) & (ask_delta == 0.0), "B", "own_bbo_single_side_tick_change_v1", "retreat"),
        ((bid_delta > 0.0) & (ask_delta == 0.0), "S", "opponent_bbo_single_side_tick_change_v1", "toward"),
        ((bid_delta < 0.0) & (ask_delta == 0.0), "S", "opponent_bbo_single_side_tick_change_v1", "away"),
        ((ask_delta < 0.0) & (bid_delta == 0.0), "S", "own_bbo_single_side_tick_change_v1", "aggressive"),
        ((ask_delta > 0.0) & (bid_delta == 0.0), "S", "own_bbo_single_side_tick_change_v1", "retreat"),
        ((ask_delta < 0.0) & (bid_delta == 0.0), "B", "opponent_bbo_single_side_tick_change_v1", "toward"),
        ((ask_delta > 0.0) & (bid_delta == 0.0), "B", "opponent_bbo_single_side_tick_change_v1", "away"),
    ):
        emit_many(selected, side, predicate, branch)

    spread_change_valid = eligible & np.isfinite(spread) & np.isfinite(
        np.roll(spread, -1)
    )
    spread_next = np.roll(spread, -1)
    for side in ("B", "S"):
        emit_many(
            spread_change_valid & (spread_next < spread),
            side,
            "complete_bbo_spread_strict_narrowing_v1",
            "matched",
        )
        emit_many(
            spread_change_valid & (spread_next > spread),
            side,
            "complete_bbo_spread_strict_widening_v1",
            "matched",
        )

    imbalance_next = np.roll(imbalance, -1)
    imbalance_flip = (
        eligible
        & np.isfinite(imbalance)
        & np.isfinite(imbalance_next)
        & (np.abs(imbalance) <= 1.0)
        & (np.abs(imbalance_next) <= 1.0)
        & (imbalance * imbalance_next < 0.0)
    )
    emit_many(imbalance_flip & (imbalance_next > 0.0), "B", "observable_top5_imbalance_strict_sign_flip_v1", "aligned")
    emit_many(imbalance_flip & (imbalance_next < 0.0), "B", "observable_top5_imbalance_strict_sign_flip_v1", "opposed")
    emit_many(imbalance_flip & (imbalance_next < 0.0), "S", "observable_top5_imbalance_strict_sign_flip_v1", "aligned")
    emit_many(imbalance_flip & (imbalance_next > 0.0), "S", "observable_top5_imbalance_strict_sign_flip_v1", "opposed")

    buy_trade = trade_sign > 0.0
    consumed_before = np.where(buy_trade, ask_depth, bid_depth)
    consumed_after = np.where(buy_trade, np.roll(ask_depth, -1), np.roll(bid_depth, -1))
    best_visible = np.where(buy_trade, ask_qty, bid_qty)
    recent_valid = (
        np.isfinite(recent_trade_quantity)
        & np.isfinite(recent_trade_count)
        & (recent_trade_quantity > 0.0)
        & (recent_trade_count > 0.0)
    )
    recent_average = np.full(len(unique), np.nan, dtype=np.float64)
    np.divide(
        recent_trade_quantity,
        recent_trade_count,
        out=recent_average,
        where=recent_valid,
    )
    recent_normal = np.where(
        recent_valid,
        recent_average,
        np.where(np.isfinite(best_visible), np.maximum(best_visible, 1.0), 1.0),
    )
    trade_event = (
        eligible
        & (event_type == "trade")
        & np.isfinite(quantity)
        & ((trade_sign == 1.0) | (trade_sign == -1.0))
        & (
            (quantity >= recent_normal)
            | (
                np.isfinite(consumed_before)
                & np.isfinite(consumed_after)
                & (consumed_before - consumed_after >= 1.0)
            )
        )
    )
    emit_many(trade_event & (trade_sign > 0.0), "B", "trade_normal_qty_or_same_side_top5_depletion_v1", "aligned")
    emit_many(trade_event & (trade_sign < 0.0), "B", "trade_normal_qty_or_same_side_top5_depletion_v1", "opposed")
    emit_many(trade_event & (trade_sign < 0.0), "S", "trade_normal_qty_or_same_side_top5_depletion_v1", "aligned")
    emit_many(trade_event & (trade_sign > 0.0), "S", "trade_normal_qty_or_same_side_top5_depletion_v1", "opposed")

    for state, prefix in (
        (ofi8, "ofi8_online_state_increment"),
        (ofi32, "ofi32_online_state_increment"),
        (tradeflow8, "tradeflow8_event_position_state_increment"),
        (trend8, "microprice_trend8_online_state_increment"),
        (trend32, "microprice_trend32_online_state_increment"),
    ):
        state_next = np.roll(state, -1)
        delta = state_next - state
        changed = (
            eligible
            & np.isfinite(state)
            & np.isfinite(state_next)
            & (np.abs(delta) > 1e-12 * np.maximum(1.0, np.abs(state)))
        )
        emit_many(changed & (delta > 0.0), "B", f"{prefix}_aligned_v1", "aligned")
        emit_many(changed & (delta < 0.0), "B", f"{prefix}_opposed_v1", "opposed")
        emit_many(changed & (delta < 0.0), "S", f"{prefix}_aligned_v1", "aligned")
        emit_many(changed & (delta > 0.0), "S", f"{prefix}_opposed_v1", "opposed")

    sigma_jump = _response_sigma_jump(normalized_move)
    for side in ("B", "S"):
        emit_many(
            sigma_jump,
            side,
            "microprice_sigma4_strict_gt_sigma32_complete32_v1",
            "matched",
        )

    microprice_next = np.roll(microprice, -1)
    jump = microprice_next - microprice
    jump_event = (
        eligible
        & np.isfinite(microprice)
        & np.isfinite(microprice_next)
        & (np.abs(jump) >= 1.0)
    )
    emit_many(jump_event & (jump > 0.0), "B", "adjacent_observable_microprice_jump_ge_one_tick_v1", "aligned")
    emit_many(jump_event & (jump < 0.0), "B", "adjacent_observable_microprice_jump_ge_one_tick_v1", "opposed")
    emit_many(jump_event & (jump < 0.0), "S", "adjacent_observable_microprice_jump_ge_one_tick_v1", "aligned")
    emit_many(jump_event & (jump > 0.0), "S", "adjacent_observable_microprice_jump_ge_one_tick_v1", "opposed")
    if encoded_only:
        if not encoded_pieces:
            return _empty_encoded_response_events()
        source_positions = np.concatenate(
            [piece[0] for piece in encoded_pieces]
        ).astype(np.int64, copy=False)
        event_sides = np.concatenate(
            [
                np.full(len(piece[0]), piece[1], dtype=np.int8)
                for piece in encoded_pieces
            ]
        )
        slots = _RESPONSE_EVENT_MAX_SLOTS
        event_specifications = np.full(
            (len(source_positions), slots), -1, dtype=np.int16
        )
        event_profiles = np.zeros(
            (len(source_positions), slots), dtype=np.int8
        )
        event_branches = np.concatenate([np.full(len(piece[0]), piece[3], dtype=object) for piece in encoded_pieces])
        stable_positions = np.arange(len(source_positions), dtype=np.int64)
        event_order = np.lexsort(
            (
                stable_positions,
                sequence[source_positions],
                timestamp_ns[source_positions],
                event_sides,
            )
        )
        sorted_positions = np.empty_like(event_order)
        sorted_positions[event_order] = stable_positions
        by_slot: dict[tuple[int, int, int, int], list[np.ndarray]] = {}
        cursor = 0
        for positions, side, assignments, _ in encoded_pieces:
            stop = cursor + len(positions)
            rows = sorted_positions[cursor:stop]
            for slot, (specification, profile) in enumerate(assignments):
                event_specifications[rows, slot] = specification
                event_profiles[rows, slot] = profile
                by_slot.setdefault((slot, specification, profile, side), []).append(rows)
            cursor = stop
        grouped: dict[tuple[int, int, int], list[np.ndarray]] = {}
        for key in sorted(by_slot):
            _, specification, profile, side = key
            parts = by_slot[key]
            rows = parts[0] if len(parts) == 1 else np.concatenate(parts)
            grouped.setdefault((specification, profile, side), []).append(np.sort(rows, kind='stable'))
        grouped_indices = {key: parts[0] if len(parts) == 1 else np.concatenate(parts)
                           for key, parts in grouped.items()}
        source_positions = source_positions[event_order]
        event_sides = event_sides[event_order]
        trigger_starts = source_trigger_starts[source_positions]
        trigger_lengths = (
            source_trigger_stops[source_positions] - trigger_starts
        )
        trigger_offsets = np.empty(len(source_positions) + 1, dtype=np.int64)
        trigger_offsets[0] = 0
        np.cumsum(trigger_lengths, out=trigger_offsets[1:])
        if trigger_offsets[-1]:
            repeated_starts = np.repeat(trigger_starts, trigger_lengths)
            repeated_offsets = np.repeat(
                trigger_offsets[:-1], trigger_lengths
            )
            within_group = np.arange(
                int(trigger_offsets[-1]), dtype=np.int64
            ) - repeated_offsets
            trigger_values = trigger_pair_values[
                repeated_starts + within_group
            ]
        else:
            trigger_values = np.empty(0, dtype=np.int64)
        trigger_side = np.where(
            action_side[source_positions] == "B",
            0,
            np.where(action_side[source_positions] == "S", 1, -1),
        ).astype(np.int8)
        return _EncodedResponseEvents(
            event_arrays=(
                timestamp_ns[source_positions],
                sequence[source_positions],
                bid[source_positions],
                ask[source_positions],
                bid[source_positions + 1],
                ask[source_positions + 1],
                trigger_side,
                price_tick[source_positions],
                quantity[source_positions],
            ),
            event_specifications=event_specifications,
            event_profiles=event_profiles,
            event_sides=event_sides,
            trigger_offsets=trigger_offsets,
            trigger_values=trigger_values,
            event_types=event_type[source_positions],
            event_branches=event_branches[event_order],
            grouped_event_indices=grouped_indices,
        )
    result = (
        pd.concat(pieces, ignore_index=True)
        if pieces
        else pd.DataFrame(columns=tuple(RESPONSE_EVENT_SCHEMA["fields"]))
    )
    result = result.loc[:, tuple(RESPONSE_EVENT_SCHEMA["fields"])]
    result.attrs.update(_response_event_attrs())
    return result


def _response_event_attrs() -> dict[str, object]:
    return {
        "specification_id": RESPONSE_EVENT_SCHEMA_VERSION,
        "schema_hash": RESPONSE_EVENT_SCHEMA_HASH,
        "top_n": 5,
    }


def _event_state_payload(row: pd.Series) -> dict[str, object]:
    return {
        name: (None if pd.isna(row.get(name)) else row.get(name))
        for name in (
            "best_bid_tick_pre", "best_ask_tick_pre", "best_bid_qty_pre",
            "best_ask_qty_pre", "bid_depth_topn_pre", "ask_depth_topn_pre",
            "spread_ticks_pre", "book_imbalance_pre", "microprice_tick_pre",
            "action_side", "ord_type", "price_tick", "qty",
        )
    }


def _finite_number(value: object) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _finite_difference(after: object, before: object) -> float | None:
    left = _finite_number(after)
    right = _finite_number(before)
    return None if left is None or right is None else left - right


def _strict_float_change(before: object, after: object) -> bool:
    left = _finite_number(before)
    right = _finite_number(after)
    return (
        left is not None and right is not None
        and abs(right - left) > 1e-12 * max(1.0, abs(left))
    )


def _ofi_increment(
    bid: np.ndarray, ask: np.ndarray, bid_qty: np.ndarray, ask_qty: np.ndarray
) -> np.ndarray:
    result = np.full(len(bid), np.nan, dtype=np.float64)
    if len(result) < 2:
        return result
    valid = np.isfinite(bid[1:]) & np.isfinite(bid[:-1]) & np.isfinite(ask[1:]) & np.isfinite(ask[:-1]) & np.isfinite(bid_qty[1:]) & np.isfinite(bid_qty[:-1]) & np.isfinite(ask_qty[1:]) & np.isfinite(ask_qty[:-1])
    contribution = (bid[1:] >= bid[:-1]) * bid_qty[1:] - (bid[1:] <= bid[:-1]) * bid_qty[:-1] - (ask[1:] <= ask[:-1]) * ask_qty[1:] + (ask[1:] >= ask[:-1]) * ask_qty[:-1]
    result[1:] = np.where(valid, contribution, np.nan)
    return result


def _online_ofi_state(
    increment: np.ndarray, bid_depth: np.ndarray, ask_depth: np.ndarray, horizon: int
) -> np.ndarray:
    result = np.full(len(increment), np.nan, dtype=np.float64)
    for stop in range(horizon, len(increment)):
        window = increment[stop - horizon + 1 : stop + 1]
        depth = bid_depth[stop] + ask_depth[stop]
        if len(window) == horizon and np.isfinite(window).all() and math.isfinite(depth) and depth >= 0:
            raw = float(np.sum(window))
            result[stop] = raw / (abs(raw) + depth + 1e-12)
    return result


def _trade_sign(frame: pd.DataFrame) -> np.ndarray:
    result = np.zeros(len(frame), dtype=np.float64)
    directions = pd.to_numeric(frame["last_trade_direction_pre"], errors="coerce").to_numpy(dtype=np.float64)
    event_type = frame["etype"].astype(str).to_numpy()
    if len(frame) > 1:
        result[:-1] = np.where(event_type[:-1] == "trade", np.sign(directions[1:]), 0.0)
    return result


def _online_tradeflow_state(sign: np.ndarray, horizon: int) -> np.ndarray:
    result = np.full(len(sign), np.nan, dtype=np.float64)
    for stop in range(horizon, len(sign)):
        window = sign[stop - horizon : stop]
        denominator = float(np.sum(np.abs(window)))
        result[stop] = float(np.sum(window)) / (denominator + 1e-12)
    return result


def _online_trend_state(
    microprice: np.ndarray, spread: np.ndarray, horizon: int
) -> np.ndarray:
    result = np.full(len(microprice), np.nan, dtype=np.float64)
    for stop in range(horizon, len(microprice)):
        if np.isfinite(microprice[stop]) and np.isfinite(microprice[stop - horizon]) and np.isfinite(spread[stop]):
            result[stop] = math.tanh(
                (microprice[stop] - microprice[stop - horizon]) / max(spread[stop], 1.0)
            )
    return result


def _response_sigma_jump(normalized_move: np.ndarray) -> np.ndarray:
    result = np.zeros(len(normalized_move), dtype=np.bool_)
    for position in range(32, len(normalized_move) - 1):
        short_sum = 0.0
        normal_sum = 0.0
        valid = True
        for index in range(position - 31, position + 1):
            value = float(normalized_move[index])
            if not math.isfinite(value):
                valid = False
                break
            normal_sum += value * value
        if not valid:
            continue
        for index in range(position - 2, position + 2):
            value = float(normalized_move[index])
            if not math.isfinite(value):
                valid = False
                break
            short_sum += value * value
        if valid and math.sqrt(short_sum / 4.0) > math.sqrt(
            normal_sum / 32.0
        ):
            result[position] = True
    return result


if njit is not None:
    _online_ofi_state = njit(cache=True)(_online_ofi_state)
    _online_tradeflow_state = njit(cache=True)(_online_tradeflow_state)
    _online_trend_state = njit(cache=True)(_online_trend_state)
    _response_sigma_jump = njit(cache=True)(_response_sigma_jump)


def build_response_action_table(
    lifecycle: pd.DataFrame,
    order_prestate: pd.DataFrame,
    pair_edges: pd.DataFrame,
    *,
    theta_wall_seconds: float,
    theta_events: float,
    theta_qty: float,
    theta_price_ticks: float = THETA_PRICE_TICKS,
    theta_marketability_ticks: float = THETA_MARKETABILITY_TICKS,
    raw_units_per_tick: float = 1.0,
    encoded_only: bool = False,
    input_options=None,
) -> pd.DataFrame | _EncodedResponseActions:
    """Build the single-action stream used by all 21 declarative templates."""

    if encoded_only:
        from .formal_response_actions import encoded_response_actions
        encoded = encoded_response_actions(lifecycle, order_prestate, pair_edges,
            theta_wall_seconds=theta_wall_seconds, theta_events=theta_events, theta_qty=theta_qty, input_options=input_options,
            theta_price_ticks=theta_price_ticks, theta_marketability_ticks=theta_marketability_ticks, raw_units_per_tick=raw_units_per_tick)
        if encoded is not None:
            return encoded
    return _build_response_action_table_reference(lifecycle, order_prestate, pair_edges,
        theta_wall_seconds=theta_wall_seconds, theta_events=theta_events, theta_qty=theta_qty,
        encoded_only=encoded_only, input_options=input_options,
        theta_price_ticks=theta_price_ticks, theta_marketability_ticks=theta_marketability_ticks, raw_units_per_tick=raw_units_per_tick)


def _build_response_action_table_reference(lifecycle, order_prestate, pair_edges, *,
        theta_wall_seconds, theta_events, theta_qty, encoded_only=False, input_options=None,
        theta_price_ticks=THETA_PRICE_TICKS, theta_marketability_ticks=THETA_MARKETABILITY_TICKS, raw_units_per_tick=1.0):

    if not math.isfinite(raw_units_per_tick) or raw_units_per_tick <= 0:
        raise ValueError('response actions require positive quote tick units')

    required_lifecycle = {
        "order_id", "submit_seq", "submit_ts", "side", "ord_type",
        "effective_price_tick_pre", "terminal_seq", "cancel_events",
    }
    missing = sorted(required_lifecycle.difference(lifecycle.columns))
    if missing:
        raise KeyError(f"lifecycle missing response columns: {missing}")
    if input_options is not None and input_options.public_order_behavior:
        required_lifecycle.update(('visible_has_add','visible_initial_quantity'))
    lifecycle_rows = lifecycle.loc[:, [name for name in lifecycle.columns
        if name in required_lifecycle and name != "submit_ts"]]
    prestate_rows = order_prestate.loc[:, [name for name in order_prestate.columns
        if name in {"action_order_id", "event_leg", "best_ask_tick_pre", "best_bid_tick_pre", "qty_ahead_pre"}]]
    order_rows = {
        int(row.order_id): row for row in lifecycle_rows.itertuples(index=False)
    }
    prestates = {
        int(row.action_order_id): row
        for row in prestate_rows.itertuples(index=False)
        if str(getattr(row, "event_leg", "order")) == "order"
    }
    rows: list[dict[str, object]] = []
    for old in lifecycle_rows.itertuples(index=False):
        for offset, cancel in enumerate(getattr(old, "cancel_events", ()) or ()):
            if not isinstance(cancel, Mapping):
                continue
            shrink = response_shrink_strength(
                cancel.get("qty"), cancel.get("remaining_before")
            )
            rows.append(
                {
                    "action_id": f"cancel:{int(old.order_id)}:{int(cancel.get('seq'))}:{offset}",
                    "action_order_id": int(old.order_id),
                    "old_order_id": int(old.order_id),
                    "side": str(old.side),
                    "seq": int(cancel.get("seq")),
                    "ts_ns": int(pd.Timestamp(cancel.get("ts")).value),
                    "action_kind": "cancel",
                    "profile_values": {
                        "retreat": shrink.value if shrink.observed else None,
                    },
                    "channel_shrink": shrink.value if shrink.observed else None,
                    "pair_quality": 1.0,
                    "observable": shrink.observed,
                    "unobservable_reason": shrink.reason,
                    "old_submit_seq": int(old.submit_seq),
                    "old_terminal_seq": _optional_int(getattr(old, "terminal_seq", None)),
                    "old_effective_price": _finite_number(
                        getattr(old, "effective_price_tick_pre", None)
                    ),
                    "new_effective_price": None,
                    "new_qty_ahead": None,
                    "opponent_bbo_action_pre": None,
                    "new_is_market": False,
                }
            )
    for edge in pair_edges.itertuples(index=False):
        old = order_rows.get(int(edge.cancel_order_id))
        new = order_rows.get(int(edge.replacement_order_id))
        new_pre = prestates.get(int(edge.replacement_order_id))
        if old is None or new is None:
            continue
        wall = abs(float(getattr(edge, "abs_delta_t_seconds", getattr(edge, "delta_t_seconds", math.nan))))
        events = abs(float(getattr(edge, "abs_delta_event_count", getattr(edge, "delta_event_count", math.nan))))
        pair = response_pair_quality(
            wall,
            events,
            getattr(edge, "replacement_submit_qty", None),
            getattr(edge, "cancel_remaining_before", None),
            theta_wall_seconds=theta_wall_seconds,
            theta_events=theta_events,
            theta_qty=theta_qty,
        )
        directed = getattr(edge, "directed_price_change_ticks", None)
        chase = response_price_action_strength(directed, direction="chase", theta_price_ticks=theta_price_ticks)
        retreat = response_price_action_strength(directed, direction="retreat", theta_price_ticks=theta_price_ticks)
        visible_pure = str(getattr(new, 'ord_type', '')).upper() == 'V'
        from .visible_candidate_policy import active_policy
        visibility = active_policy()
        public = input_options is not None and input_options.public_order_behavior
        if public:
            visible_pure = not bool(new.visible_has_add)
        if visible_pure and not public:
            chase = retreat = ResponseValue.observed_value(0.0)
        old_price = _finite_number(getattr(old, "effective_price_tick_pre", None))
        new_price = _finite_number(getattr(new, "effective_price_tick_pre", None))
        side = str(edge.side)
        opponent_bbo = _finite_number(
            getattr(new_pre, "best_ask_tick_pre" if side == "B" else "best_bid_tick_pre", None)
        ) if new_pre is not None else None
        active = response_marketability_gain(
            old_price,
            new_price,
            opponent_bbo,
            side_sign=1 if side == "B" else -1,
            new_is_market=(str(getattr(new, "ord_type", "")).upper() in ("M", "V")
                or (public and new.visible_initial_quantity > 0)),
            theta_marketability_ticks=theta_marketability_ticks*raw_units_per_tick,
        )
        if visible_pure and public:
            if input_options.response_variant == 'act':
                chase = ResponseValue.observed_value(float(np.clip(active.value, 0., 1.))) if active.observed else active
            retreat = ResponseValue.observed_value(0.0)
        if visibility is not None and getattr(visibility, 'version', 2) == 1:
            new_m, old_m = visibility.v1_marketability([int(edge.replacement_order_id), int(edge.cancel_order_id)])
            active = ResponseValue.observed_value(new_m-old_m)
        active_priority = observed_max((chase, active))
        observed = pair.observed and chase.observed and retreat.observed and active_priority.observed
        reasons = sorted(
            {
                value.reason
                for value in (pair, chase, retreat, active_priority)
                if not value.observed
            }
        )
        rows.append(
            {
                "action_id": f"replace:{int(edge.cancel_order_id)}:{int(edge.replacement_order_id)}:{int(edge.replacement_submit_seq)}",
                "action_order_id": int(edge.replacement_order_id),
                "old_order_id": int(edge.cancel_order_id),
                "side": side,
                "seq": int(edge.replacement_submit_seq),
                "ts_ns": int(pd.Timestamp(edge.replacement_submit_ts).value),
                "action_kind": "replace",
                "profile_values": {
                    "chase": chase.value if chase.observed else None,
                    "priority": chase.value if chase.observed else None,
                    "active_priority": active_priority.value if active_priority.observed else None,
                    "retreat": retreat.value if retreat.observed else None,
                },
                "pair_quality": pair.value if pair.observed else None,
                "channel_active": active.value if active.observed else None,
                "pair_wall_seconds": wall,
                "pair_event_distance": events,
                "replacement_quantity": getattr(edge, "replacement_submit_qty", None),
                "remaining_quantity": getattr(edge, "cancel_remaining_before", None),
                "residual_log_quantity_distance": getattr(edge, "abs_log_qty_ratio_residual", None),
                "observable": observed,
                "unobservable_reason": "|".join(reasons),
                "old_submit_seq": int(old.submit_seq),
                "old_terminal_seq": _optional_int(getattr(old, "terminal_seq", None)),
                "old_effective_price": old_price,
                "new_effective_price": new_price,
                "new_qty_ahead": (0.0 if public else None) if visible_pure else (_finite_number(getattr(new_pre, "qty_ahead_pre", None)) if new_pre is not None else None),
                "opponent_bbo_action_pre": opponent_bbo,
                "new_is_market": (visible_pure and input_options.public_definition == 'v3' if public else
                    str(getattr(new, "ord_type", "")).upper() in ("M", "V")),
            }
        )
    if encoded_only:
        position_by_order = {
            int(order_id): position
            for position, order_id in enumerate(
                pd.to_numeric(lifecycle["order_id"], errors="raise").to_numpy(
                    dtype=np.int64
                )
            )
        }
        count = len(rows)
        profiles = [
            row["profile_values"]
            if isinstance(row["profile_values"], Mapping)
            else {}
            for row in rows
        ]

        def integers(name: str, *, missing: int = -1) -> np.ndarray:
            return np.fromiter(
                (
                    missing
                    if (value := _optional_int(row.get(name))) is None
                    else value
                    for row in rows
                ),
                dtype=np.int64,
                count=count,
            )

        def numbers(name: str) -> np.ndarray:
            return np.fromiter(
                (
                    math.nan
                    if (value := _finite_number(row.get(name))) is None
                    else value
                    for row in rows
                ),
                dtype=np.float64,
                count=count,
            )

        def strengths(name: str) -> np.ndarray:
            return np.fromiter(
                (
                    math.nan
                    if (value := _finite_number(profile.get(name))) is None
                    else value
                    for profile in profiles
                ),
                dtype=np.float64,
                count=count,
            )

        action_order_ids = integers("action_order_id")
        return _EncodedResponseActions(
            (
                np.fromiter(
                    (
                        position_by_order.get(int(value), -1)
                        for value in action_order_ids
                    ),
                    dtype=np.int64,
                    count=count,
                ),
                action_order_ids,
                integers("old_order_id"),
                np.fromiter(
                    (
                        0
                        if str(row.get("side")) == "B"
                        else 1
                        if str(row.get("side")) == "S"
                        else -1
                        for row in rows
                    ),
                    dtype=np.int8,
                    count=count,
                ),
                integers("seq"),
                integers("ts_ns"),
                np.fromiter(
                    (row.get("action_kind") == "replace" for row in rows),
                    dtype=np.bool_,
                    count=count,
                ),
                numbers("pair_quality"),
                integers("old_submit_seq"),
                integers("old_terminal_seq"),
                numbers("old_effective_price"),
                numbers("new_effective_price"),
                numbers("new_qty_ahead"),
                np.fromiter(
                    (bool(row.get("new_is_market", False)) for row in rows),
                    dtype=np.bool_,
                    count=count,
                ),
                strengths("chase"),
                strengths("active_priority"),
                strengths("retreat"),
            ),
            audit_columns={
                **{name: numbers(name) for name in ("pair_wall_seconds", "pair_event_distance",
                    "replacement_quantity", "remaining_quantity", "residual_log_quantity_distance")},
                "channel_active": numbers("channel_active"), "channel_shrink": numbers("channel_shrink"),
                "unobservable_reason": np.asarray([row["unobservable_reason"] for row in rows], dtype=object),
            },
        )
    result = pd.DataFrame(rows)
    if result.empty:
        result = pd.DataFrame(columns=tuple(RESPONSE_ACTION_SCHEMA["fields"]))
    result.attrs.update(
        {
            "specification_id": RESPONSE_ACTION_SCHEMA_VERSION,
            "schema_hash": RESPONSE_ACTION_SCHEMA_HASH,
        }
    )
    return result


def _score_response_factor_bank_reference(
    lifecycle: pd.DataFrame,
    events: pd.DataFrame,
    actions: pd.DataFrame,
    *,
    theta_wall_seconds: float,
    theta_events: float,
    evidence_sink: Callable[[pd.DataFrame], None] | None = None,
    evidence_as_arrow: bool = False,
) -> tuple[dict[str, pd.Series], dict[str, object]]:
    """Apply the shared causal join and max reducer to every template."""

    order_ids = pd.to_numeric(lifecycle["order_id"], errors="raise").astype("int64")
    axis = pd.Index(order_ids.to_numpy(), name="order_id")
    results = {
        spec.factor_id: np.zeros(len(axis), dtype=np.float64)
        for spec in RESPONSE_TEMPLATE_SPECS
    }
    id_to_position = {int(value): position for position, value in enumerate(axis)}
    trace = _empty_response_trace(len(axis)) if evidence_sink is not None else None
    events = pd.concat([events.loc[events["response_side"].astype(str).eq(side)].sort_values(
        ["ts_ns", "seq"], kind="mergesort") for side in ("B", "S")], ignore_index=True)
    events["trace_event_index"] = np.arange(len(events))
    specification_positions = {spec.factor_id: i for i, spec in enumerate(RESPONSE_TEMPLATE_SPECS)}
    global_keys = {}
    event_rows_by_side: dict[str, tuple[list[object], np.ndarray]] = {}
    for side in ("B", "S"):
        side_rows = list(
            events.loc[events["response_side"].astype(str).eq(side)]
            .sort_values(["ts_ns", "seq"], kind="mergesort")
            .itertuples(index=False)
        )
        event_rows_by_side[side] = (
            side_rows,
            np.asarray([int(row.ts_ns) for row in side_rows], dtype=np.int64),
        )
    specs_by_event: dict[tuple[str, str], tuple[ResponseTemplateSpec, ...]] = {}
    for predicate_id in RESPONSE_EVENT_PREDICATE_IDS:
        branches = {
            branch
            for spec in RESPONSE_TEMPLATE_SPECS
            if spec.event_predicate_id == predicate_id
            for branch in spec.branch_to_action_profile
        }
        for branch in branches:
            specs_by_event[(predicate_id, branch)] = tuple(
                spec
                for spec in RESPONSE_TEMPLATE_SPECS
                if spec.event_predicate_id == predicate_id
                and branch in spec.branch_to_action_profile
            )
    nonzero = {spec.factor_id: 0 for spec in RESPONSE_TEMPLATE_SPECS}
    candidate_count = {spec.factor_id: 0 for spec in RESPONSE_TEMPLATE_SPECS}
    for action_index, action in enumerate(actions.itertuples(index=False)):
        action_order_id = int(action.action_order_id)
        old_order_id = int(action.old_order_id)
        if action_order_id not in id_to_position:
            continue
        side = str(action.side)
        profiles = dict(action.profile_values) if isinstance(action.profile_values, Mapping) else {}
        pair_quality = _finite_number(action.pair_quality)
        if pair_quality is None:
            continue
        best: dict[str, tuple[float, int, int, int]] = {}
        best_evidence = {}
        event_rows, event_timestamps = event_rows_by_side.get(
            side, ([], np.asarray([], dtype=np.int64))
        )
        action_ts_ns = int(action.ts_ns)
        start = int(
            np.searchsorted(
                event_timestamps,
                action_ts_ns - round(RESPONSE_HARD_GATE_SECONDS * 1e9),
                side="left",
            )
        )
        stop = int(np.searchsorted(event_timestamps, action_ts_ns, side="right"))
        for event in event_rows[start:stop]:
            kernel = response_event_action_kernel(
                int(event.ts_ns), int(action.ts_ns), int(event.seq), int(action.seq),
                theta_wall_seconds=theta_wall_seconds,
                theta_events=theta_events,
            )
            if kernel <= 0.0:
                continue
            triggers = {int(value) for value in event.trigger_order_ids}
            if triggers.intersection({old_order_id, action_order_id}):
                continue
            if int(action.old_submit_seq) >= int(event.seq):
                continue
            terminal = _optional_int(action.old_terminal_seq)
            if terminal is not None and terminal <= int(event.seq):
                continue
            if not _old_order_passive_at_event(action, event):
                continue
            relevant_specs = specs_by_event.get(
                (str(event.predicate_id), str(event.branch)), ()
            )
            for spec in relevant_specs:
                profile_id = spec.branch_to_action_profile.get(str(event.branch))
                if profile_id is None:  # pragma: no cover - indexed above
                    raise RuntimeError("response template event index is inconsistent")
                if spec.ownership == "new" and str(action.action_kind) != "replace":
                    continue
                strength = _profile_strength(
                    profile_id, spec, event, action, profiles
                )
                if not strength.observed or strength.value <= 0.0:
                    continue
                candidate_count[spec.factor_id] += 1
                score = min(max(kernel * pair_quality * strength.value, 0.0), 1.0)
                key = (score, int(event.seq), -int(action.seq), -action_order_id)
                if spec.factor_id not in best or key > best[spec.factor_id]:
                    best[spec.factor_id] = key
                    best_evidence[spec.factor_id] = (int(event.trace_event_index), _PROFILE_CODE[profile_id], strength.value)
        for factor_id, key in best.items():
            position = id_to_position[action_order_id]
            score = key[0]
            if score > results[factor_id][position] or (trace is not None and score > 0
                    and key > global_keys.get((factor_id, position), (-1, -1, 0, 0))):
                if results[factor_id][position] == 0.0:
                    nonzero[factor_id] += 1
                results[factor_id][position] = score
                if trace is not None:
                    index = specification_positions[factor_id]
                    event_index, profile, strength = best_evidence[factor_id]
                    trace[0][index, position] = event_index
                    trace[1][index, position] = action_index
                    trace[2][index, position] = profile
                    trace[3][index, position] = strength
                    global_keys[factor_id, position] = key
    if evidence_sink is not None:
        from .formal_response_audit import gather_response_winners
        evidence_sink(gather_response_winners(lifecycle, events, actions, trace,
            np.stack([results[spec.factor_id] for spec in RESPONSE_TEMPLATE_SPECS]), as_arrow=evidence_as_arrow))
    series = {
        factor_id: pd.Series(values, index=axis, name=factor_id, dtype="float64")
        for factor_id, values in results.items()
    }
    telemetry = {
        "schema_version": "response_factor_bank_telemetry_v1",
        "response_registry_hash": RESPONSE_REGISTRY_HASH,
        "event_count": int(len(events)),
        "action_count": int(len(actions)),
        "candidate_count": candidate_count,
        "nonzero_order_count": nonzero,
    }
    return series, telemetry


_PROFILE_CODE = MappingProxyType(
    {
        "chase": 1,
        "priority": 2,
        "active_priority": 3,
        "retreat": 4,
        "target_repair_own": 5,
        "target_repair_opp": 6,
    }
)
_RESPONSE_EVENT_ASSIGNMENTS = MappingProxyType({
    (specification.event_predicate_id, branch): tuple(
        (index, _PROFILE_CODE[candidate.branch_to_action_profile[branch]])
        for index, candidate in enumerate(RESPONSE_TEMPLATE_SPECS)
        if candidate.event_predicate_id == specification.event_predicate_id
        and branch in candidate.branch_to_action_profile
    )
    for specification in RESPONSE_TEMPLATE_SPECS
    for branch in specification.branch_to_action_profile
})
_RESPONSE_EVENT_MAX_SLOTS = max(map(len, _RESPONSE_EVENT_ASSIGNMENTS.values()))


def _bounded_search(
    values: np.ndarray,
    start: int,
    stop: int,
    target: int,
    right: bool,
) -> int:
    left = start
    upper = stop
    while left < upper:
        middle = (left + upper) // 2
        if values[middle] < target or (right and values[middle] == target):
            left = middle + 1
        else:
            upper = middle
    return left


def _score_response_factor_bank_kernel(
    event_arrays: tuple[np.ndarray, ...],
    action_arrays: tuple[np.ndarray, ...],
    side_offsets: np.ndarray,
    trigger_offsets: np.ndarray,
    trigger_ids: np.ndarray,
    event_specifications: np.ndarray,
    event_profiles: np.ndarray,
    spec_new_only: np.ndarray,
    order_count: int,
    theta_wall_seconds: float,
    theta_events: float,
    winner_trace=None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    (
        event_ts,
        event_seq,
        event_pre_bid,
        event_pre_ask,
        event_post_bid,
        event_post_ask,
        event_trigger_side,
        event_trigger_price,
        event_trigger_qty,
    ) = event_arrays
    (
        action_position,
        action_order_id,
        action_old_order_id,
        action_side,
        action_seq,
        action_ts,
        action_is_replace,
        action_pair_quality,
        action_old_submit_seq,
        action_terminal_seq,
        action_old_price,
        action_new_price,
        action_new_ahead,
        action_new_is_market,
        action_chase,
        action_active_priority,
        action_retreat,
    ) = action_arrays
    specification_count = len(spec_new_only)
    results = np.zeros((specification_count, order_count), dtype=np.float64)
    candidate_count = np.zeros(specification_count, dtype=np.int64)
    nonzero_count = np.zeros(specification_count, dtype=np.int64)
    best_score = np.empty(specification_count, dtype=np.float64)
    best_sequence = np.empty(specification_count, dtype=np.int64)
    best_event = np.full(specification_count, -1, dtype=np.int64)
    best_profile = np.zeros(specification_count, dtype=np.int8)
    best_strength = np.zeros(specification_count, dtype=np.float64)
    hard_gate_ns = 3_110_000_000

    for action_index in range(len(action_position)):
        position = int(action_position[action_index])
        side = int(action_side[action_index])
        if position < 0 or side < 0 or side > 1:
            continue
        pair_quality = float(action_pair_quality[action_index])
        if not math.isfinite(pair_quality):
            continue
        for specification in range(specification_count):
            best_score[specification] = -1.0
            best_sequence[specification] = np.iinfo(np.int64).min
            best_event[specification] = -1

        side_start = int(side_offsets[side])
        side_stop = int(side_offsets[side + 1])
        timestamp = int(action_ts[action_index])
        start = _bounded_search(
            event_ts,
            side_start,
            side_stop,
            timestamp - hard_gate_ns,
            False,
        )
        stop = _bounded_search(
            event_ts,
            side_start,
            side_stop,
            timestamp,
            True,
        )
        for event_index in range(start, stop):
            sequence = int(event_seq[event_index])
            if int(action_seq[action_index]) <= sequence:
                continue
            delta_ns = timestamp - int(event_ts[event_index])
            if delta_ns < 0 or delta_ns > hard_gate_ns:
                continue
            triggered = False
            for trigger_index in range(
                int(trigger_offsets[event_index]),
                int(trigger_offsets[event_index + 1]),
            ):
                trigger = int(trigger_ids[trigger_index])
                if trigger in {
                    int(action_old_order_id[action_index]),
                    int(action_order_id[action_index]),
                }:
                    triggered = True
                    break
            if triggered or int(action_old_submit_seq[action_index]) >= sequence:
                continue
            terminal = int(action_terminal_seq[action_index])
            if terminal >= 0 and terminal <= sequence:
                continue
            old_price = float(action_old_price[action_index])
            opponent = (
                float(event_pre_ask[event_index])
                if side == 0
                else float(event_pre_bid[event_index])
            )
            if (
                not math.isfinite(old_price)
                or not math.isfinite(opponent)
                or (side == 0 and old_price >= opponent)
                or (side == 1 and old_price <= opponent)
            ):
                continue
            kernel = math.sqrt(
                math.exp(-(delta_ns / 1e9) / theta_wall_seconds)
                * math.exp(
                    -(int(action_seq[action_index]) - sequence) / theta_events
                )
            )
            if kernel <= 0.0:
                continue

            for slot in range(event_specifications.shape[1]):
                specification = int(event_specifications[event_index, slot])
                if specification < 0:
                    continue
                if spec_new_only[specification] and not action_is_replace[action_index]:
                    continue
                profile = int(event_profiles[event_index, slot])
                strength = math.nan
                if profile == 1:
                    strength = float(action_chase[action_index])
                elif profile == 3:
                    strength = float(action_active_priority[action_index])
                elif profile == 4:
                    strength = float(action_retreat[action_index])
                elif profile == 2:
                    trigger_side = int(event_trigger_side[event_index])
                    trigger_price = float(event_trigger_price[event_index])
                    trigger_qty = float(event_trigger_qty[event_index])
                    new_ahead = float(action_new_ahead[action_index])
                    chase = float(action_chase[action_index])
                    moves_ahead = (
                        side == 0
                        and trigger_side == 0
                        and trigger_price > old_price
                    ) or (
                        side == 1
                        and trigger_side == 1
                        and trigger_price < old_price
                    )
                    if (
                        action_is_replace[action_index]
                        and moves_ahead
                        and math.isfinite(trigger_price)
                        and math.isfinite(trigger_qty)
                        and math.isfinite(new_ahead)
                        and math.isfinite(chase)
                        and new_ahead >= 0.0
                        and trigger_qty >= 0.0
                    ):
                        old_ahead = new_ahead + trigger_qty
                        queue = (old_ahead - new_ahead) / max(old_ahead, 1.0)
                        strength = max(chase, min(max(queue, 0.0), 1.0))
                    elif action_is_replace[action_index] and not moves_ahead:
                        strength = 0.0
                elif profile == 5 or profile == 6:
                    new_price = float(action_new_price[action_index])
                    if (
                        action_is_replace[action_index]
                        and not action_new_is_market[action_index]
                        and math.isfinite(new_price)
                    ):
                        if profile == 5:
                            before = (
                                float(event_pre_bid[event_index])
                                if side == 0
                                else float(event_pre_ask[event_index])
                            )
                            after = (
                                float(event_post_bid[event_index])
                                if side == 0
                                else float(event_post_ask[event_index])
                            )
                        else:
                            before = (
                                float(event_pre_ask[event_index])
                                if side == 0
                                else float(event_pre_bid[event_index])
                            )
                            after = (
                                float(event_post_ask[event_index])
                                if side == 0
                                else float(event_post_bid[event_index])
                            )
                        if math.isfinite(before) and math.isfinite(after):
                            target = after + (old_price - before)
                            old_error = abs(old_price - target)
                            if old_error < 1.0:
                                strength = 0.0
                            else:
                                strength = min(
                                    max(
                                        (old_error - abs(new_price - target))
                                        / max(old_error, 1.0),
                                        0.0,
                                    ),
                                    1.0,
                                )
                if not math.isfinite(strength) or strength <= 0.0:
                    continue
                candidate_count[specification] += 1
                score = min(max(kernel * pair_quality * strength, 0.0), 1.0)
                if score > best_score[specification] or (
                    score == best_score[specification]
                    and sequence > best_sequence[specification]
                ):
                    best_score[specification] = score
                    best_sequence[specification] = sequence
                    best_event[specification] = event_index
                    best_profile[specification] = profile
                    best_strength[specification] = strength

        for specification in range(specification_count):
            score = best_score[specification]
            replace_winner = score > results[specification, position]
            if winner_trace is not None and score > 0 and score == results[specification, position]:
                previous_event = winner_trace[0][specification, position]
                previous_action = winner_trace[1][specification, position]
                replace_winner = _response_trace_precedes(best_event[specification], action_index,
                    previous_event, previous_action, event_seq, action_seq, action_order_id)
            if score >= 0.0 and replace_winner:
                if results[specification, position] == 0.0:
                    nonzero_count[specification] += 1
                results[specification, position] = score
                if winner_trace is not None:
                    winner_trace[0][specification, position] = best_event[specification]
                    winner_trace[1][specification, position] = action_index
                    winner_trace[2][specification, position] = best_profile[specification]
                    winner_trace[3][specification, position] = best_strength[specification]
    return results, candidate_count, nonzero_count


_RESPONSE_INDEX_BLOCK_SIZE = 64


def _response_trace_precedes(event, action, previous_event, previous_action, event_seq, action_seq, action_order_id):
    if previous_event < 0:
        return True
    if event_seq[event] != event_seq[previous_event]:
        return event_seq[event] > event_seq[previous_event]
    if action_seq[action] != action_seq[previous_action]:
        return action_seq[action] < action_seq[previous_action]
    return action_order_id[action] < action_order_id[previous_action]


def _response_group_bounds(
    group_timestamps: np.ndarray,
    group_sequences: np.ndarray,
    start: int,
    stop: int,
    action_timestamp: int,
    action_sequence: int,
    old_submit_sequence: int,
    terminal_sequence: int,
) -> tuple[int, int]:
    lower = _bounded_search(
        group_timestamps,
        start,
        stop,
        action_timestamp - 3_110_000_000,
        False,
    )
    lower = max(
        lower,
        _bounded_search(
            group_sequences,
            start,
            stop,
            old_submit_sequence,
            True,
        ),
    )
    upper = _bounded_search(
        group_timestamps,
        start,
        stop,
        action_timestamp,
        True,
    )
    upper = min(
        upper,
        _bounded_search(
            group_sequences,
            start,
            stop,
            action_sequence,
            False,
        ),
    )
    if terminal_sequence >= 0:
        upper = min(
            upper,
            _bounded_search(
                group_sequences,
                start,
                stop,
                terminal_sequence,
                False,
            ),
        )
    return lower, max(lower, upper)


def _response_price_passes(side: int, opponent: float, old_price: float) -> bool:
    if not math.isfinite(opponent) or not math.isfinite(old_price):
        return False
    return opponent > old_price if side == 0 else opponent < old_price


def _response_event_is_triggered(
    event_index: int,
    old_order_id: int,
    action_order_id: int,
    trigger_offsets: np.ndarray,
    trigger_ids: np.ndarray,
) -> bool:
    for position in range(
        int(trigger_offsets[event_index]),
        int(trigger_offsets[event_index + 1]),
    ):
        trigger = int(trigger_ids[position])
        if trigger == old_order_id or trigger == action_order_id:
            return True
    return False


def _response_count_passive_events(
    group_event_indices: np.ndarray,
    event_opponent: np.ndarray,
    group_start: int,
    group_stop: int,
    lower: int,
    upper: int,
    side: int,
    old_price: float,
    group_block_start: int,
    block_sorted_prices: np.ndarray,
    block_valid_counts: np.ndarray,
) -> int:
    if not math.isfinite(old_price):
        return 0
    count = 0
    cursor = lower
    block_size = _RESPONSE_INDEX_BLOCK_SIZE
    while cursor < upper and (cursor - group_start) % block_size != 0:
        event_index = int(group_event_indices[cursor])
        if _response_price_passes(
            side, float(event_opponent[event_index]), old_price
        ):
            count += 1
        cursor += 1
    while cursor + block_size <= upper:
        block = group_block_start + (cursor - group_start) // block_size
        valid = int(block_valid_counts[block])
        if side == 0:
            split = _bounded_search(
                block_sorted_prices[block], 0, valid, old_price, True
            )
            count += valid - split
        else:
            count += _bounded_search(
                block_sorted_prices[block], 0, valid, old_price, False
            )
        cursor += block_size
    while cursor < upper:
        event_index = int(group_event_indices[cursor])
        if _response_price_passes(
            side, float(event_opponent[event_index]), old_price
        ):
            count += 1
        cursor += 1
    return count


def _response_latest_passive_event(
    group_event_indices: np.ndarray,
    event_opponent: np.ndarray,
    group_start: int,
    group_stop: int,
    lower: int,
    upper: int,
    side: int,
    old_price: float,
    group_block_start: int,
    block_sorted_prices: np.ndarray,
    block_valid_counts: np.ndarray,
    old_order_id: int,
    action_order_id: int,
    trigger_offsets: np.ndarray,
    trigger_ids: np.ndarray,
) -> int:
    if not math.isfinite(old_price):
        return -1
    block_size = _RESPONSE_INDEX_BLOCK_SIZE
    cursor = upper
    while cursor > lower:
        local_block = (cursor - 1 - group_start) // block_size
        block_start = group_start + local_block * block_size
        scan_start = max(lower, block_start)
        block_stop = min(group_stop, block_start + block_size)
        could_match = True
        if scan_start == block_start and cursor == block_stop:
            block = group_block_start + local_block
            valid = int(block_valid_counts[block])
            could_match = valid > 0 and (
                float(block_sorted_prices[block, valid - 1]) > old_price
                if side == 0
                else float(block_sorted_prices[block, 0]) < old_price
            )
        if could_match:
            for position in range(cursor - 1, scan_start - 1, -1):
                event_index = int(group_event_indices[position])
                if _response_price_passes(
                    side, float(event_opponent[event_index]), old_price
                ) and not _response_event_is_triggered(
                    event_index,
                    old_order_id,
                    action_order_id,
                    trigger_offsets,
                    trigger_ids,
                ):
                    return event_index
        cursor = scan_start
    return -1


def _score_response_factor_bank_indexed_kernel(
    event_arrays: tuple[np.ndarray, ...],
    action_arrays: tuple[np.ndarray, ...],
    trigger_offsets: np.ndarray,
    trigger_ids: np.ndarray,
    event_specifications: np.ndarray,
    event_profiles: np.ndarray,
    event_sides: np.ndarray,
    event_opponent: np.ndarray,
    spec_new_only: np.ndarray,
    group_offsets: np.ndarray,
    group_event_indices: np.ndarray,
    group_timestamps: np.ndarray,
    group_sequences: np.ndarray,
    group_specifications: np.ndarray,
    group_profiles: np.ndarray,
    group_sides: np.ndarray,
    group_block_offsets: np.ndarray,
    block_sorted_prices: np.ndarray,
    block_valid_counts: np.ndarray,
    trigger_unique_ids: np.ndarray,
    trigger_id_offsets: np.ndarray,
    trigger_event_indices_by_id: np.ndarray,
    order_count: int,
    theta_wall_seconds: float,
    theta_events: float,
    winner_trace=None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    (
        event_ts,
        event_seq,
        event_pre_bid,
        event_pre_ask,
        event_post_bid,
        event_post_ask,
        event_trigger_side,
        event_trigger_price,
        event_trigger_qty,
    ) = event_arrays
    (
        action_position,
        action_order_id,
        action_old_order_id,
        action_side,
        action_seq,
        action_ts,
        action_is_replace,
        action_pair_quality,
        action_old_submit_seq,
        action_terminal_seq,
        action_old_price,
        action_new_price,
        action_new_ahead,
        action_new_is_market,
        action_chase,
        action_active_priority,
        action_retreat,
    ) = action_arrays
    specification_count = len(spec_new_only)
    results = np.zeros((specification_count, order_count), dtype=np.float64)
    candidate_count = np.zeros(specification_count, dtype=np.int64)
    nonzero_count = np.zeros(specification_count, dtype=np.int64)
    best_score = np.empty(specification_count, dtype=np.float64)
    best_event = np.full(specification_count, -1, dtype=np.int64)
    best_profile = np.zeros(specification_count, dtype=np.int8)
    best_strength = np.zeros(specification_count, dtype=np.float64)

    for action_index in range(len(action_position)):
        position = int(action_position[action_index])
        side = int(action_side[action_index])
        if position < 0 or side < 0 or side > 1:
            continue
        pair_quality = float(action_pair_quality[action_index])
        if not math.isfinite(pair_quality):
            continue
        replace = bool(action_is_replace[action_index])
        old_order_id = int(action_old_order_id[action_index])
        new_order_id = int(action_order_id[action_index])
        timestamp = int(action_ts[action_index])
        sequence = int(action_seq[action_index])
        submit_sequence = int(action_old_submit_seq[action_index])
        terminal_sequence = int(action_terminal_seq[action_index])
        old_price = float(action_old_price[action_index])
        for specification in range(specification_count):
            best_score[specification] = -1.0
            best_event[specification] = -1

        for group in range(len(group_specifications)):
            if int(group_sides[group]) != side:
                continue
            specification = int(group_specifications[group])
            profile = int(group_profiles[group])
            if spec_new_only[specification] and not replace:
                continue
            start = int(group_offsets[group])
            stop = int(group_offsets[group + 1])
            lower, upper = _response_group_bounds(
                group_timestamps,
                group_sequences,
                start,
                stop,
                timestamp,
                sequence,
                submit_sequence,
                terminal_sequence,
            )
            if lower >= upper:
                continue

            if profile == 1 or profile == 3 or profile == 4:
                strength = (
                    float(action_chase[action_index])
                    if profile == 1
                    else float(action_active_priority[action_index])
                    if profile == 3
                    else float(action_retreat[action_index])
                )
                if not math.isfinite(strength) or strength <= 0.0:
                    continue
                candidate_count[specification] += _response_count_passive_events(
                    group_event_indices,
                    event_opponent,
                    start,
                    stop,
                    lower,
                    upper,
                    side,
                    old_price,
                    int(group_block_offsets[group]),
                    block_sorted_prices,
                    block_valid_counts,
                )
                event_index = _response_latest_passive_event(
                    group_event_indices,
                    event_opponent,
                    start,
                    stop,
                    lower,
                    upper,
                    side,
                    old_price,
                    int(group_block_offsets[group]),
                    block_sorted_prices,
                    block_valid_counts,
                    old_order_id,
                    new_order_id,
                    trigger_offsets,
                    trigger_ids,
                )
                if event_index >= 0:
                    delta_ns = timestamp - int(event_ts[event_index])
                    kernel = math.sqrt(
                        math.exp(-(delta_ns / 1e9) / theta_wall_seconds)
                        * math.exp(
                            -(sequence - int(event_seq[event_index]))
                            / theta_events
                        )
                    )
                    score = min(
                        max(kernel * pair_quality * strength, 0.0), 1.0
                    )
                    if score > best_score[specification] or (score == best_score[specification]
                        and int(event_seq[event_index]) > int(event_seq[best_event[specification]])):
                        best_score[specification] = score
                        best_event[specification] = event_index
                        best_profile[specification] = profile
                        best_strength[specification] = strength
                continue

            for group_position in range(lower, upper):
                event_index = int(group_event_indices[group_position])
                if not _response_price_passes(
                    side, float(event_opponent[event_index]), old_price
                ) or _response_event_is_triggered(
                    event_index,
                    old_order_id,
                    new_order_id,
                    trigger_offsets,
                    trigger_ids,
                ):
                    continue
                strength = math.nan
                if profile == 2:
                    if not replace:
                        strength = 0.0
                    else:
                        trigger_side = int(event_trigger_side[event_index])
                        trigger_price = float(event_trigger_price[event_index])
                        trigger_qty = float(event_trigger_qty[event_index])
                        new_ahead = float(action_new_ahead[action_index])
                        chase = float(action_chase[action_index])
                        if (
                            math.isfinite(trigger_price)
                            and math.isfinite(trigger_qty)
                            and math.isfinite(new_ahead)
                            and math.isfinite(chase)
                            and new_ahead >= 0.0
                            and trigger_qty >= 0.0
                        ):
                            moves_ahead = (
                                side == 0
                                and trigger_side == 0
                                and trigger_price > old_price
                            ) or (
                                side == 1
                                and trigger_side == 1
                                and trigger_price < old_price
                            )
                            if moves_ahead:
                                old_ahead = new_ahead + trigger_qty
                                queue = (old_ahead - new_ahead) / max(
                                    old_ahead, 1.0
                                )
                                strength = max(
                                    chase, min(max(queue, 0.0), 1.0)
                                )
                            else:
                                strength = 0.0
                elif profile == 5 or profile == 6:
                    new_price = float(action_new_price[action_index])
                    if (
                        replace
                        and not action_new_is_market[action_index]
                        and math.isfinite(new_price)
                    ):
                        if profile == 5:
                            before = (
                                float(event_pre_bid[event_index])
                                if side == 0
                                else float(event_pre_ask[event_index])
                            )
                            after = (
                                float(event_post_bid[event_index])
                                if side == 0
                                else float(event_post_ask[event_index])
                            )
                        else:
                            before = (
                                float(event_pre_ask[event_index])
                                if side == 0
                                else float(event_pre_bid[event_index])
                            )
                            after = (
                                float(event_post_ask[event_index])
                                if side == 0
                                else float(event_post_bid[event_index])
                            )
                        if math.isfinite(before) and math.isfinite(after):
                            target = after + (old_price - before)
                            old_error = abs(old_price - target)
                            if old_error < 1.0:
                                strength = 0.0
                            else:
                                strength = min(
                                    max(
                                        (
                                            old_error
                                            - abs(new_price - target)
                                        )
                                        / max(old_error, 1.0),
                                        0.0,
                                    ),
                                    1.0,
                                )
                if not math.isfinite(strength) or strength <= 0.0:
                    continue
                candidate_count[specification] += 1
                delta_ns = timestamp - int(event_ts[event_index])
                kernel = math.sqrt(
                    math.exp(-(delta_ns / 1e9) / theta_wall_seconds)
                    * math.exp(
                        -(sequence - int(event_seq[event_index])) / theta_events
                    )
                )
                score = min(max(kernel * pair_quality * strength, 0.0), 1.0)
                if score > best_score[specification] or (score == best_score[specification]
                    and int(event_seq[event_index]) > int(event_seq[best_event[specification]])):
                    best_score[specification] = score
                    best_event[specification] = event_index
                    best_profile[specification] = profile
                    best_strength[specification] = strength

        # Full blocks count trigger events. Remove them once per event and
        # specification after all constant-profile group queries are complete.
        for identifier_number in range(2):
            identifier = old_order_id if identifier_number == 0 else new_order_id
            if identifier_number == 1 and identifier == old_order_id:
                continue
            identifier_position = _bounded_search(
                trigger_unique_ids,
                0,
                len(trigger_unique_ids),
                identifier,
                False,
            )
            if (
                identifier_position >= len(trigger_unique_ids)
                or int(trigger_unique_ids[identifier_position]) != identifier
            ):
                continue
            for occurrence in range(
                int(trigger_id_offsets[identifier_position]),
                int(trigger_id_offsets[identifier_position + 1]),
            ):
                event_index = int(trigger_event_indices_by_id[occurrence])
                if identifier_number == 1:
                    duplicate = False
                    for trigger_position in range(
                        int(trigger_offsets[event_index]),
                        int(trigger_offsets[event_index + 1]),
                    ):
                        if int(trigger_ids[trigger_position]) == old_order_id:
                            duplicate = True
                            break
                    if duplicate:
                        continue
                event_sequence = int(event_seq[event_index])
                delta_ns = timestamp - int(event_ts[event_index])
                if (
                    int(event_sides[event_index]) != side
                    or delta_ns < 0
                    or delta_ns > 3_110_000_000
                    or event_sequence <= submit_sequence
                    or event_sequence >= sequence
                    or (
                        terminal_sequence >= 0
                        and event_sequence >= terminal_sequence
                    )
                    or not _response_price_passes(
                        side, float(event_opponent[event_index]), old_price
                    )
                ):
                    continue
                for slot in range(event_specifications.shape[1]):
                    specification = int(event_specifications[event_index, slot])
                    if specification < 0:
                        continue
                    profile = int(event_profiles[event_index, slot])
                    if profile != 1 and profile != 3 and profile != 4:
                        continue
                    if spec_new_only[specification] and not replace:
                        continue
                    strength = (
                        float(action_chase[action_index])
                        if profile == 1
                        else float(action_active_priority[action_index])
                        if profile == 3
                        else float(action_retreat[action_index])
                    )
                    if math.isfinite(strength) and strength > 0.0:
                        candidate_count[specification] -= 1

        for specification in range(specification_count):
            score = best_score[specification]
            replace_winner = score > results[specification, position]
            if winner_trace is not None and score > 0 and score == results[specification, position]:
                previous_event = winner_trace[0][specification, position]
                previous_action = winner_trace[1][specification, position]
                replace_winner = _response_trace_precedes(best_event[specification], action_index,
                    previous_event, previous_action, event_seq, action_seq, action_order_id)
            if score >= 0.0 and replace_winner:
                if results[specification, position] == 0.0:
                    nonzero_count[specification] += 1
                results[specification, position] = score
                if winner_trace is not None:
                    winner_trace[0][specification, position] = best_event[specification]
                    winner_trace[1][specification, position] = action_index
                    winner_trace[2][specification, position] = best_profile[specification]
                    winner_trace[3][specification, position] = best_strength[specification]
    return results, candidate_count, nonzero_count


if njit is not None:
    _response_trace_precedes = njit(cache=True)(_response_trace_precedes)
    _bounded_search = njit(cache=True)(_bounded_search)
    _score_response_factor_bank_kernel = njit(cache=True)(
        _score_response_factor_bank_kernel
    )
    _response_group_bounds = njit(cache=True)(_response_group_bounds)
    _response_price_passes = njit(cache=True)(_response_price_passes)
    _response_event_is_triggered = njit(cache=True)(_response_event_is_triggered)
    _response_count_passive_events = njit(cache=True)(
        _response_count_passive_events
    )
    _response_latest_passive_event = njit(cache=True)(
        _response_latest_passive_event
    )
    _score_response_factor_bank_indexed_kernel = njit(cache=True)(
        _score_response_factor_bank_indexed_kernel
    )


def _state_array(frame: pd.DataFrame, column: str, key: str) -> np.ndarray:
    return np.asarray(
        [
            (
                float(value)
                if (value := _finite_number(state.get(key))) is not None
                else math.nan
            )
            for state in frame[column]
        ],
        dtype=np.float64,
    )


def _prepare_response_event_arrays(
    events: pd.DataFrame | _EncodedResponseEvents,
) -> tuple[
    tuple[np.ndarray, ...],
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    dict[tuple[int, int, int], np.ndarray],
]:
    group_values = None
    if isinstance(events, _EncodedResponseEvents):
        event_arrays = events.event_arrays
        event_specifications = events.event_specifications
        event_profiles = events.event_profiles
        event_sides = events.event_sides
        trigger_offsets = events.trigger_offsets
        trigger_values = events.trigger_values
        group_values = events.grouped_event_indices
        side_offsets = np.asarray(
            [
                0,
                np.count_nonzero(event_sides == 0),
                len(event_sides),
            ],
            dtype=np.int64,
        )
    else:
        event_parts = [
            events.loc[events["response_side"].astype(str).eq(side)].sort_values(
                ["ts_ns", "seq"], kind="mergesort"
            )
            for side in ("B", "S")
        ]
        side_offsets = np.asarray(
            [0, len(event_parts[0]), len(event_parts[0]) + len(event_parts[1])],
            dtype=np.int64,
        )
        ordered_events = pd.concat(event_parts, ignore_index=True)
        event_sides = np.empty(len(ordered_events), dtype=np.int8)
        event_sides[: side_offsets[1]] = 0
        event_sides[side_offsets[1] :] = 1
        specifications_by_event: dict[
            tuple[str, str], list[tuple[int, int]]
        ] = {}
        for index, specification in enumerate(RESPONSE_TEMPLATE_SPECS):
            for branch, profile in specification.branch_to_action_profile.items():
                specifications_by_event.setdefault(
                    (specification.event_predicate_id, branch), []
                ).append((index, int(_PROFILE_CODE[profile])))
        slots = max(
            (len(values) for values in specifications_by_event.values()),
            default=0,
        )
        event_specifications = np.full(
            (len(ordered_events), slots), -1, dtype=np.int16
        )
        event_profiles = np.zeros((len(ordered_events), slots), dtype=np.int8)
        predicate_values = ordered_events.get(
            "predicate_id", pd.Series(dtype=object)
        ).astype(str).to_numpy()
        branch_values = ordered_events.get(
            "branch", pd.Series(dtype=object)
        ).astype(str).to_numpy()
        for event_key, specifications in specifications_by_event.items():
            positions = np.flatnonzero(
                (predicate_values == event_key[0])
                & (branch_values == event_key[1])
            )
            for slot, (specification, profile) in enumerate(specifications):
                event_specifications[positions, slot] = specification
                event_profiles[positions, slot] = profile
        raw_triggers = list(
            ordered_events.get(
                "trigger_order_ids", pd.Series([()] * len(ordered_events))
            )
        )
        trigger_lengths = np.fromiter(
            (len(value) for value in raw_triggers),
            dtype=np.int64,
            count=len(raw_triggers),
        )
        trigger_offsets = np.empty(len(raw_triggers) + 1, dtype=np.int64)
        trigger_offsets[0] = 0
        np.cumsum(trigger_lengths, out=trigger_offsets[1:])
        trigger_values = np.fromiter(
            (int(value) for raw in raw_triggers for value in raw),
            dtype=np.int64,
            count=int(trigger_offsets[-1]),
        )
        prestate_frame = pd.DataFrame.from_records(
            ordered_events.get("prestate", pd.Series(dtype=object)).tolist()
        )
        poststate_frame = pd.DataFrame.from_records(
            ordered_events.get("poststate", pd.Series(dtype=object)).tolist()
        )

        def state_array(frame: pd.DataFrame, key: str) -> np.ndarray:
            return pd.to_numeric(
                frame.get(key, pd.Series(index=frame.index, dtype=float)),
                errors="coerce",
            ).to_numpy(dtype=np.float64)

        prestate_side = prestate_frame.get(
            "action_side",
            pd.Series(index=prestate_frame.index, dtype=object),
        ).astype(str).to_numpy()
        event_arrays = (
            pd.to_numeric(ordered_events["ts_ns"], errors="raise").to_numpy(
                dtype=np.int64
            ),
            pd.to_numeric(ordered_events["seq"], errors="raise").to_numpy(
                dtype=np.int64
            ),
            state_array(prestate_frame, "best_bid_tick_pre"),
            state_array(prestate_frame, "best_ask_tick_pre"),
            state_array(poststate_frame, "best_bid_tick_pre"),
            state_array(poststate_frame, "best_ask_tick_pre"),
            np.where(
                prestate_side == "B",
                0,
                np.where(prestate_side == "S", 1, -1),
            ).astype(np.int8),
            state_array(prestate_frame, "price_tick"),
            state_array(prestate_frame, "qty"),
        )
    if group_values is None:
        group_pieces: dict[tuple[int, int, int], list[np.ndarray]] = {}
        for slot in range(event_specifications.shape[1]):
            valid = event_specifications[:, slot] >= 0
            for side in (0, 1):
                selected = np.flatnonzero(valid & (event_sides == side))
                if len(selected) == 0:
                    continue
                specifications = event_specifications[selected, slot]
                profiles = event_profiles[selected, slot]
                for specification in np.unique(specifications):
                    matching = specifications == specification
                    for profile in np.unique(profiles[matching]):
                        positions = selected[matching & (profiles == profile)]
                        group_pieces.setdefault((int(specification), int(profile), side), []).append(positions)
        group_values = {key: parts[0] if len(parts) == 1 else np.concatenate(parts)
                        for key, parts in group_pieces.items()}
    return (
        event_arrays,
        event_specifications,
        event_profiles,
        event_sides,
        side_offsets,
        trigger_offsets,
        trigger_values,
        group_values,
    )


def _empty_response_trace(order_count):
    shape = (len(RESPONSE_TEMPLATE_SPECS), order_count)
    return (np.full(shape, -1, dtype=np.int64), np.full(shape, -1, dtype=np.int64),
            np.zeros(shape, dtype=np.int8), np.zeros(shape, dtype=np.float64))


def score_response_factor_bank(
    lifecycle: pd.DataFrame,
    events: pd.DataFrame | _EncodedResponseEvents,
    actions: pd.DataFrame | _EncodedResponseActions,
    *,
    theta_wall_seconds: float,
    theta_events: float,
    evidence_sink: Callable[[pd.DataFrame], None] | None = None,
    evidence_as_arrow: bool = False,
) -> tuple[dict[str, pd.Series], dict[str, object]]:
    """Apply all 21 templates with one encoded causal range scan."""

    if njit is None:
        if isinstance(events, _EncodedResponseEvents) or isinstance(
            actions, _EncodedResponseActions
        ):
            raise RuntimeError("encoded response scoring requires numba")
        return _score_response_factor_bank_reference(
            lifecycle,
            events,
            actions,
            theta_wall_seconds=theta_wall_seconds,
            theta_events=theta_events,
            evidence_sink=evidence_sink,
            evidence_as_arrow=evidence_as_arrow,
        )
    order_ids = pd.to_numeric(lifecycle["order_id"], errors="raise").to_numpy(
        dtype=np.int64
    )
    axis = pd.Index(order_ids, name="order_id")
    (
        event_arrays,
        event_specifications,
        event_profiles,
        event_sides,
        side_offsets,
        trigger_offsets_array,
        trigger_values_array,
        group_values,
    ) = _prepare_response_event_arrays(events)
    trigger_lengths = np.diff(trigger_offsets_array)

    if isinstance(actions, _EncodedResponseActions):
        action_arrays = actions.action_arrays
    else:
        position_by_order = {
            int(order_id): position
            for position, order_id in enumerate(order_ids)
        }
        profile_values = actions.get(
            "profile_values", pd.Series([{}] * len(actions))
        )
        profiles = [
            value if isinstance(value, Mapping) else {}
            for value in profile_values
        ]
        profile_frame = pd.DataFrame.from_records(profiles)
        action_order_ids = pd.to_numeric(
            actions.get("action_order_id", pd.Series(dtype=np.int64)), errors="raise"
        ).to_numpy(dtype=np.int64)
        terminal = np.asarray(
            [
                -1 if (value := _optional_int(raw)) is None else value
                for raw in actions.get("old_terminal_seq", pd.Series(dtype=object))
            ],
            dtype=np.int64,
        )

        action_arrays = (
            np.asarray([position_by_order.get(int(value), -1) for value in action_order_ids], dtype=np.int64),
            action_order_ids,
            pd.to_numeric(actions.get("old_order_id", pd.Series(dtype=np.int64)), errors="raise").to_numpy(dtype=np.int64),
            np.asarray([0 if str(value) == "B" else 1 if str(value) == "S" else -1 for value in actions.get("side", pd.Series(dtype=object))], dtype=np.int8),
            pd.to_numeric(actions.get("seq", pd.Series(dtype=np.int64)), errors="raise").to_numpy(dtype=np.int64),
            pd.to_numeric(actions.get("ts_ns", pd.Series(dtype=np.int64)), errors="raise").to_numpy(dtype=np.int64),
            actions.get("action_kind", pd.Series(dtype=object)).astype(str).eq("replace").to_numpy(dtype=bool),
            pd.to_numeric(actions.get("pair_quality", pd.Series(dtype=float)), errors="coerce").to_numpy(dtype=np.float64),
            pd.to_numeric(actions.get("old_submit_seq", pd.Series(dtype=float)), errors="coerce").fillna(-1).to_numpy(dtype=np.int64),
            terminal,
            pd.to_numeric(actions.get("old_effective_price", pd.Series(dtype=float)), errors="coerce").to_numpy(dtype=np.float64),
            pd.to_numeric(actions.get("new_effective_price", pd.Series(dtype=float)), errors="coerce").to_numpy(dtype=np.float64),
            pd.to_numeric(actions.get("new_qty_ahead", pd.Series(dtype=float)), errors="coerce").to_numpy(dtype=np.float64),
            actions.get("new_is_market", pd.Series(dtype=bool)).fillna(False).to_numpy(dtype=bool),
            pd.to_numeric(profile_frame.get("chase", pd.Series(index=profile_frame.index, dtype=float)), errors="coerce").to_numpy(dtype=np.float64),
            pd.to_numeric(profile_frame.get("active_priority", pd.Series(index=profile_frame.index, dtype=float)), errors="coerce").to_numpy(dtype=np.float64),
            pd.to_numeric(profile_frame.get("retreat", pd.Series(index=profile_frame.index, dtype=float)), errors="coerce").to_numpy(dtype=np.float64),
        )
    event_opponent = np.where(
        event_sides == 0,
        event_arrays[3],
        event_arrays[2],
    ).astype(np.float64, copy=False)

    group_keys = sorted(group_values)
    group_offsets = [0]
    group_block_offsets = [0]
    group_event_values: list[np.ndarray] = []
    block_sorted_values: list[np.ndarray] = []
    block_valid_values: list[np.ndarray] = []
    monotone_groups = True
    for key in group_keys:
        indices = np.unique(group_values[key])
        timestamps = event_arrays[0][indices]
        sequences = event_arrays[1][indices]
        if (
            np.any(np.diff(timestamps) < 0)
            or np.any(np.diff(sequences) < 0)
        ):
            monotone_groups = False
        group_event_values.append(indices)
        group_offsets.append(group_offsets[-1] + len(indices))
        block_count = (
            len(indices) + _RESPONSE_INDEX_BLOCK_SIZE - 1
        ) // _RESPONSE_INDEX_BLOCK_SIZE
        if block_count:
            padded_prices = np.full(
                block_count * _RESPONSE_INDEX_BLOCK_SIZE,
                np.inf,
                dtype=np.float64,
            )
            prices = event_opponent[indices]
            padded_prices[: len(prices)] = np.where(
                np.isfinite(prices), prices, np.inf
            )
            price_blocks = padded_prices.reshape(
                block_count, _RESPONSE_INDEX_BLOCK_SIZE
            )
            price_blocks.sort(axis=1)
            block_sorted_values.append(price_blocks)
            block_valid_values.append(
                np.count_nonzero(np.isfinite(price_blocks), axis=1).astype(np.int16)
            )
        group_block_offsets.append(group_block_offsets[-1] + block_count)

    trigger_event_occurrences = np.repeat(
        np.arange(len(event_sides), dtype=np.int64), trigger_lengths
    )
    if len(trigger_values_array):
        pair_order = np.lexsort(
            (trigger_event_occurrences, trigger_values_array)
        )
        pair_ids = trigger_values_array[pair_order]
        pair_events = trigger_event_occurrences[pair_order]
        keep = np.ones(len(pair_ids), dtype=bool)
        keep[1:] = (pair_ids[1:] != pair_ids[:-1]) | (
            pair_events[1:] != pair_events[:-1]
        )
        pair_ids = pair_ids[keep]
        trigger_event_values_array = pair_events[keep]
        trigger_unique_values_array, first_positions = np.unique(
            pair_ids, return_index=True
        )
        trigger_id_offsets_array = np.append(
            first_positions, len(pair_ids)
        ).astype(np.int64, copy=False)
    else:
        trigger_unique_values_array = np.empty(0, dtype=np.int64)
        trigger_id_offsets_array = np.zeros(1, dtype=np.int64)
        trigger_event_values_array = np.empty(0, dtype=np.int64)

    group_event_indices = np.concatenate(group_event_values) if group_event_values else np.empty(0, dtype=np.int64)
    block_sorted_prices = np.concatenate(block_sorted_values) if block_sorted_values else np.empty((0, _RESPONSE_INDEX_BLOCK_SIZE), dtype=np.float64)
    block_valid_counts = np.concatenate(block_valid_values) if block_valid_values else np.empty(0, dtype=np.int16)
    spec_new_only = np.asarray(
        [specification.ownership == "new" for specification in RESPONSE_TEMPLATE_SPECS],
        dtype=bool,
    )
    winner_trace = _empty_response_trace(len(axis)) if evidence_sink is not None else None
    raw_results, candidate_counts, nonzero_counts = (
        (
            _score_response_factor_bank_indexed_kernel(
                event_arrays,
                action_arrays,
                trigger_offsets_array,
                trigger_values_array,
                event_specifications,
                event_profiles,
                event_sides,
                event_opponent,
                spec_new_only,
                np.asarray(group_offsets, dtype=np.int64),
                group_event_indices,
                event_arrays[0][group_event_indices],
                event_arrays[1][group_event_indices],
                np.asarray([value[0] for value in group_keys], dtype=np.int16),
                np.asarray([value[1] for value in group_keys], dtype=np.int8),
                np.asarray([value[2] for value in group_keys], dtype=np.int8),
                np.asarray(group_block_offsets, dtype=np.int64),
                block_sorted_prices,
                block_valid_counts,
                trigger_unique_values_array,
                trigger_id_offsets_array,
                trigger_event_values_array,
                len(axis),
                float(theta_wall_seconds),
                float(theta_events),
                winner_trace,
            )
            if monotone_groups
            else _score_response_factor_bank_kernel(
                event_arrays,
                action_arrays,
                side_offsets,
                trigger_offsets_array,
                trigger_values_array,
                event_specifications,
                event_profiles,
                spec_new_only,
                len(axis),
                float(theta_wall_seconds),
                float(theta_events),
                winner_trace,
            )
        )
    )
    if evidence_sink is not None:
        from .formal_response_audit import gather_response_winners
        evidence_sink(gather_response_winners(lifecycle, events, actions, winner_trace, raw_results, as_arrow=evidence_as_arrow))
    series = {
        specification.factor_id: pd.Series(
            raw_results[index],
            index=axis,
            name=specification.factor_id,
            dtype="float64",
        )
        for index, specification in enumerate(RESPONSE_TEMPLATE_SPECS)
    }
    telemetry = {
        "schema_version": "response_factor_bank_telemetry_v1",
        "response_registry_hash": RESPONSE_REGISTRY_HASH,
        "event_count": int(len(events)),
        "action_count": int(len(actions)),
        "candidate_count": {
            specification.factor_id: int(candidate_counts[index])
            for index, specification in enumerate(RESPONSE_TEMPLATE_SPECS)
        },
        "nonzero_order_count": {
            specification.factor_id: int(nonzero_counts[index])
            for index, specification in enumerate(RESPONSE_TEMPLATE_SPECS)
        },
    }
    return series, telemetry


_RESPONSE_KERNEL_PREWARMED = False


def prewarm_response_factor_bank_kernel() -> None:
    """Compile/load the indexed kernel before Linux compute workers fork."""

    global _RESPONSE_KERNEL_PREWARMED
    if njit is None or _RESPONSE_KERNEL_PREWARMED:
        return
    dummy = np.ones(40, dtype=np.float64)
    _online_ofi_state(dummy, dummy, dummy, 8)
    _online_tradeflow_state(dummy, 8)
    _online_trend_state(dummy, dummy, 8)
    _response_sigma_jump(dummy)
    lifecycle = pd.DataFrame({"order_id": [2]})
    events = pd.DataFrame(
        {
            "seq": [2],
            "ts_ns": [100_000_000],
            "predicate_id": ["own_bbo_single_side_tick_change_v1"],
            "branch": ["aggressive"],
            "response_side": ["B"],
            "trigger_order_ids": [()],
            "prestate": [
                {
                    "best_bid_tick_pre": 100.0,
                    "best_ask_tick_pre": 102.0,
                    "action_side": "B",
                    "price_tick": 101.0,
                    "qty": 10.0,
                }
            ],
            "poststate": [
                {
                    "best_bid_tick_pre": 101.0,
                    "best_ask_tick_pre": 102.0,
                }
            ],
        }
    )
    actions = pd.DataFrame(
        {
            "action_order_id": [2],
            "old_order_id": [1],
            "side": ["B"],
            "seq": [3],
            "ts_ns": [200_000_000],
            "action_kind": ["replace"],
            "profile_values": [
                {
                    "chase": 0.8,
                    "priority": 0.8,
                    "active_priority": 0.7,
                    "retreat": 0.6,
                }
            ],
            "pair_quality": [0.9],
            "old_submit_seq": [1],
            "old_terminal_seq": [10],
            "old_effective_price": [100.0],
            "new_effective_price": [101.0],
            "new_qty_ahead": [0.0],
            "new_is_market": [False],
        }
    )
    score_response_factor_bank(
        lifecycle,
        events,
        actions,
        theta_wall_seconds=1.0,
        theta_events=10.0,
        evidence_sink=lambda frame: None,
    )
    _RESPONSE_KERNEL_PREWARMED = True


def _profile_strength(
    profile_id: str,
    spec: ResponseTemplateSpec,
    event: object,
    action: object,
    profiles: Mapping[str, object],
) -> ResponseValue:
    if profile_id == "priority":
        if str(action.action_kind) != "replace":
            return ResponseValue.observed_value(0.0)
        prestate = event.prestate if isinstance(event.prestate, Mapping) else {}
        trigger_side = str(prestate.get("action_side", ""))
        trigger_price = _finite_number(prestate.get("price_tick"))
        trigger_qty = _finite_number(prestate.get("qty"))
        old_price = _finite_number(action.old_effective_price)
        new_ahead = _finite_number(action.new_qty_ahead)
        if None in {trigger_price, trigger_qty, old_price, new_ahead}:
            return ResponseValue.unobservable("missing_priority_join_state")
        moves_ahead = (
            trigger_side == "B" and str(action.side) == "B" and trigger_price > old_price
        ) or (
            trigger_side == "S" and str(action.side) == "S" and trigger_price < old_price
        )
        if not moves_ahead:
            return ResponseValue.observed_value(0.0)
        queue = response_queue_improvement_strength(
            float(new_ahead) + float(trigger_qty), new_ahead
        )
        chase = _finite_number(profiles.get("chase"))
        if chase is None:
            return ResponseValue.unobservable("unobservable_action_profile:chase")
        return observed_max((ResponseValue.observed_value(chase), queue))
    if profile_id in {"target_repair_own", "target_repair_opp"}:
        if str(action.action_kind) != "replace" or bool(action.new_is_market):
            return ResponseValue.unobservable("missing_effective_price")
        prestate = event.prestate if isinstance(event.prestate, Mapping) else {}
        poststate = event.poststate if isinstance(event.poststate, Mapping) else {}
        side = str(action.side)
        own_name = "best_bid_tick_pre" if side == "B" else "best_ask_tick_pre"
        opp_name = "best_ask_tick_pre" if side == "B" else "best_bid_tick_pre"
        reference_name = own_name if profile_id.endswith("own") else opp_name
        before = _finite_number(prestate.get(reference_name))
        after = _finite_number(poststate.get(reference_name))
        old = _finite_number(action.old_effective_price)
        new = _finite_number(action.new_effective_price)
        if None in {before, after, old, new}:
            return ResponseValue.unobservable("missing_target_repair_price")
        target = float(after) + (float(old) - float(before))
        return response_target_repair_strength(old, new, target, 1.0)
    value = _finite_number(profiles.get(profile_id))
    return (
        ResponseValue.observed_value(value)
        if value is not None
        else ResponseValue.unobservable(f"unobservable_action_profile:{profile_id}")
    )


def _optional_int(value: object) -> int | None:
    if value is None or pd.isna(value):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _old_order_passive_at_event(action: object, event: object) -> bool:
    old_price = _finite_number(action.old_effective_price)
    prestate = event.prestate if isinstance(event.prestate, Mapping) else {}
    if old_price is None:
        return False
    if str(action.side) == "B":
        opponent = _finite_number(prestate.get("best_ask_tick_pre"))
        return opponent is not None and old_price < opponent
    if str(action.side) == "S":
        opponent = _finite_number(prestate.get("best_bid_tick_pre"))
        return opponent is not None and old_price > opponent
    return False


if len(RESPONSE_TEMPLATE_SPECS) != 21 or len(RESPONSE_TEMPLATE_BY_LOGIC) != 21:
    raise RuntimeError("response template registry must contain exactly 21 unique factors")
