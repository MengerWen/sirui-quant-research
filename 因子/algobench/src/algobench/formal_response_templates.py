"""Frozen response-template contracts for the final 29-member R family."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from types import MappingProxyType
from typing import Callable, Mapping, Sequence

import numpy as np
import pandas as pd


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


def build_response_event_table(event_prestate: pd.DataFrame) -> pd.DataFrame:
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
        result = pd.DataFrame(columns=tuple(RESPONSE_EVENT_SCHEMA["fields"]))
        result.attrs.update(_response_event_attrs())
        return result
    ordered = event_prestate.sort_values(
        ["event_pos", "seq", "event_leg", "action_order_id"], kind="mergesort"
    )
    if ordered.duplicated(["seq", "event_leg", "action_order_id"]).any():
        raise ValueError("event_prestate contains duplicate response action legs")
    unique = ordered.drop_duplicates(["seq"], keep="first").reset_index(drop=True)
    if len(unique) < 2:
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
    normalized_move = np.full(len(unique), np.nan, dtype=np.float64)
    valid_move = np.isfinite(microprice[1:]) & np.isfinite(microprice[:-1])
    normalized_move[1:] = np.where(
        valid_move,
        np.abs(microprice[1:] - microprice[:-1]) / np.maximum(spread[:-1], 1.0),
        np.nan,
    )
    grouped_triggers = {
        int(seq): tuple(
            dict.fromkeys(
                int(value)
                for value in pd.to_numeric(group["action_order_id"], errors="coerce").dropna()
            )
        )
        for seq, group in ordered.groupby("seq", sort=False)
    }
    rows: list[dict[str, object]] = []

    def emit(position: int, side: str, predicate: str, branch: str) -> None:
        rows.append(
            {
                "event_id": f"{int(sequence[position])}:{side}:{predicate}",
                "seq": int(sequence[position]),
                "ts_ns": int(timestamp_ns[position]),
                "event_type": str(unique.iloc[position]["etype"]),
                "predicate_id": predicate,
                "branch": branch,
                "response_side": side,
                "trigger_order_ids": grouped_triggers.get(int(sequence[position]), ()),
                "prestate": _event_state_payload(unique.iloc[position]),
                "poststate": _event_state_payload(unique.iloc[position + 1]),
                "observable": True,
                "unobservable_reason": "",
            }
        )

    for position in range(len(unique) - 1):
        trigger_row = unique.iloc[position]
        if (
            str(trigger_row["etype"]) == "order"
            and str(trigger_row["ord_type"]).upper() == "L"
            and str(trigger_row["action_side"]) in {"B", "S"}
            and (_finite_number(trigger_row["qty"]) or 0.0) > 0.0
            and _finite_number(trigger_row["price_tick"]) is not None
        ):
            emit(
                position,
                str(trigger_row["action_side"]),
                "surviving_old_order_qty_ahead_strict_increase_v1",
                "matched",
            )
        bid_delta = _finite_difference(bid[position + 1], bid[position])
        ask_delta = _finite_difference(ask[position + 1], ask[position])
        if bid_delta is not None and ask_delta is not None:
            if bid_delta != 0.0 and ask_delta == 0.0:
                emit(position, "B", "own_bbo_single_side_tick_change_v1", "aggressive" if bid_delta > 0 else "retreat")
                emit(position, "S", "opponent_bbo_single_side_tick_change_v1", "toward" if bid_delta > 0 else "away")
            if ask_delta != 0.0 and bid_delta == 0.0:
                emit(position, "S", "own_bbo_single_side_tick_change_v1", "aggressive" if ask_delta < 0 else "retreat")
                emit(position, "B", "opponent_bbo_single_side_tick_change_v1", "toward" if ask_delta < 0 else "away")
        if np.isfinite(spread[position]) and np.isfinite(spread[position + 1]):
            if spread[position + 1] < spread[position]:
                for side in ("B", "S"):
                    emit(position, side, "complete_bbo_spread_strict_narrowing_v1", "matched")
            elif spread[position + 1] > spread[position]:
                for side in ("B", "S"):
                    emit(position, side, "complete_bbo_spread_strict_widening_v1", "matched")
        if (
            np.isfinite(imbalance[position]) and np.isfinite(imbalance[position + 1])
            and abs(imbalance[position]) <= 1.0 and abs(imbalance[position + 1]) <= 1.0
            and imbalance[position] * imbalance[position + 1] < 0.0
        ):
            for side, sign in (("B", 1.0), ("S", -1.0)):
                emit(position, side, "observable_top5_imbalance_strict_sign_flip_v1", "aligned" if sign * imbalance[position + 1] > 0 else "opposed")
        if str(unique.iloc[position]["etype"]) == "trade":
            direction = trade_sign[position]
            quantity = _finite_number(unique.iloc[position]["qty"])
            count = _finite_number(unique.iloc[position]["recent_trade_count_pre"])
            recent_qty = _finite_number(unique.iloc[position]["recent_trade_qty_pre"])
            consumed_before = ask_depth[position] if direction > 0 else bid_depth[position]
            consumed_after = ask_depth[position + 1] if direction > 0 else bid_depth[position + 1]
            best_visible = ask_qty[position] if direction > 0 else bid_qty[position]
            normal = (
                recent_qty / count
                if recent_qty is not None and count is not None and recent_qty > 0 and count > 0
                else max(best_visible, 1.0) if np.isfinite(best_visible) else 1.0
            )
            depth_depleted = (
                np.isfinite(consumed_before) and np.isfinite(consumed_after)
                and consumed_before - consumed_after >= 1.0
            )
            if direction in {-1.0, 1.0} and quantity is not None and (
                quantity >= normal or depth_depleted
            ):
                for side, sign in (("B", 1.0), ("S", -1.0)):
                    emit(position, side, "trade_normal_qty_or_same_side_top5_depletion_v1", "aligned" if sign * direction > 0 else "opposed")
        for state, prefix in (
            (ofi8, "ofi8_online_state_increment"),
            (ofi32, "ofi32_online_state_increment"),
            (tradeflow8, "tradeflow8_event_position_state_increment"),
            (trend8, "microprice_trend8_online_state_increment"),
            (trend32, "microprice_trend32_online_state_increment"),
        ):
            delta = _finite_difference(state[position + 1], state[position])
            if delta is None or not _strict_float_change(state[position], state[position + 1]):
                continue
            for side, sign in (("B", 1.0), ("S", -1.0)):
                aligned = sign * delta > 0.0
                suffix = "aligned_v1" if aligned else "opposed_v1"
                emit(position, side, f"{prefix}_{suffix}", "aligned" if aligned else "opposed")
        if position >= 32 and position >= 3:
            short = normalized_move[position - 2 : position + 2]
            normal = normalized_move[position - 31 : position + 1]
            if len(short) == 4 and len(normal) == 32 and np.isfinite(short).all() and np.isfinite(normal).all():
                if math.sqrt(float(np.mean(short * short))) > math.sqrt(float(np.mean(normal * normal))):
                    for side in ("B", "S"):
                        emit(position, side, "microprice_sigma4_strict_gt_sigma32_complete32_v1", "matched")
        jump = _finite_difference(microprice[position + 1], microprice[position])
        if jump is not None and abs(jump) >= 1.0:
            for side, sign in (("B", 1.0), ("S", -1.0)):
                emit(position, side, "adjacent_observable_microprice_jump_ge_one_tick_v1", "aligned" if sign * jump > 0 else "opposed")
    result = pd.DataFrame(rows, columns=tuple(RESPONSE_EVENT_SCHEMA["fields"]))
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


def build_response_action_table(
    lifecycle: pd.DataFrame,
    order_prestate: pd.DataFrame,
    pair_edges: pd.DataFrame,
    *,
    theta_wall_seconds: float,
    theta_events: float,
    theta_qty: float,
) -> pd.DataFrame:
    """Build the single-action stream used by all 21 declarative templates."""

    required_lifecycle = {
        "order_id", "submit_seq", "submit_ts", "side", "ord_type",
        "effective_price_tick_pre", "terminal_seq", "cancel_events",
    }
    missing = sorted(required_lifecycle.difference(lifecycle.columns))
    if missing:
        raise KeyError(f"lifecycle missing response columns: {missing}")
    order_rows = {
        int(row.order_id): row for row in lifecycle.itertuples(index=False)
    }
    prestates = {
        int(row.action_order_id): row
        for row in order_prestate.itertuples(index=False)
        if str(getattr(row, "event_leg", "order")) == "order"
    }
    rows: list[dict[str, object]] = []
    for old in lifecycle.itertuples(index=False):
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
        chase = response_price_action_strength(directed, direction="chase")
        retreat = response_price_action_strength(directed, direction="retreat")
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
            new_is_market=str(getattr(new, "ord_type", "")).upper() == "M",
        )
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
                "observable": observed,
                "unobservable_reason": "|".join(reasons),
                "old_submit_seq": int(old.submit_seq),
                "old_terminal_seq": _optional_int(getattr(old, "terminal_seq", None)),
                "old_effective_price": old_price,
                "new_effective_price": new_price,
                "new_qty_ahead": _finite_number(getattr(new_pre, "qty_ahead_pre", None)) if new_pre is not None else None,
                "opponent_bbo_action_pre": opponent_bbo,
                "new_is_market": str(getattr(new, "ord_type", "")).upper() == "M",
            }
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


def score_response_factor_bank(
    lifecycle: pd.DataFrame,
    events: pd.DataFrame,
    actions: pd.DataFrame,
    *,
    theta_wall_seconds: float,
    theta_events: float,
) -> tuple[dict[str, pd.Series], dict[str, object]]:
    """Apply the shared causal join and max reducer to every template."""

    order_ids = pd.to_numeric(lifecycle["order_id"], errors="raise").astype("int64")
    axis = pd.Index(order_ids.to_numpy(), name="order_id")
    results = {
        spec.factor_id: np.zeros(len(axis), dtype=np.float64)
        for spec in RESPONSE_TEMPLATE_SPECS
    }
    id_to_position = {int(value): position for position, value in enumerate(axis)}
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
    for action in actions.itertuples(index=False):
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
        for factor_id, key in best.items():
            position = id_to_position[action_order_id]
            score = key[0]
            if score > results[factor_id][position]:
                results[factor_id][position] = score
                nonzero[factor_id] += 1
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
