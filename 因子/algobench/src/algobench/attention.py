"""Unsigned stock-day attention shares from EE and strategic-run traces."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .config import BenchConfig
from .methods.m1_ee import EEMethod
from .methods.m3_ccp import CCPMethod
from .paths import ensure_reuse_paths


TRACE_NAMES = (
    "ee",
    "fast_cancel_500ms",
    "fast_cancel_1s",
    "fast_cancel_2s",
    "fast_cancel_10s",
    "cancel_any",
    "taker",
    "sruns",
    "core_union",
)
FAST_CANCEL_THRESHOLD_TRACES = (
    "fast_cancel_500ms",
    "fast_cancel_1s",
    "fast_cancel_2s",
    "fast_cancel_10s",
)
WEIGHT_NAMES = ("count", "qty", "amount")
ATTENTION_FACTOR_COLUMNS = tuple(
    f"attn__{trace}_{weight}_share" for trace in TRACE_NAMES for weight in WEIGHT_NAMES
)

_REGISTRY_SPEC = {
    "orientation": "higher_is_more_attention",
    "use_trade_direction": False,
    "traces": {
        "ee": "EEMethod.flag_ee",
        "fast_cancel_500ms": "0 <= lifecycle.cancel_ts - lifecycle.submit_ts < 0.5s",
        "fast_cancel_1s": "EEMethod.flag_ee_step1",
        "fast_cancel_2s": "0 <= lifecycle.cancel_ts - lifecycle.submit_ts < 2.0s",
        "fast_cancel_10s": "0 <= lifecycle.cancel_ts - lifecycle.submit_ts < 10.0s",
        "cancel_any": "lifecycle.cancel_ts >= lifecycle.submit_ts",
        "taker": "lifecycle.is_taker",
        "sruns": "CCPMethod.flag_ccp_sruns",
        "core_union": "flag_ee OR flag_ccp_sruns",
    },
    "weights": {
        "count": "1",
        "qty": "submit_qty",
        "amount": "submit_qty * effective_price",
    },
}


@dataclass(frozen=True)
class AttentionStockDayResult:
    row: pd.DataFrame
    order_flags: pd.DataFrame


def factor_registry_hash() -> str:
    payload = json.dumps(_REGISTRY_SPEC, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def build_attention_stock_day(
    events: pd.DataFrame,
    *,
    code: str,
    date: str,
    cfg: BenchConfig,
    benchmark_sresp: bool = False,
) -> AttentionStockDayResult:
    """Build the twenty-seven unsigned PLAN 13 attention factors for one stock-day."""
    if events.empty:
        return _non_ok_result(code, date, cfg, status="empty", error="no events")

    try:
        ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
        from lowlat.events import standardize_events
        from lowlat.lifecycle import build_lifecycle

        ev = standardize_events(events)
        life = build_lifecycle(ev)
        if life.empty:
            return _non_ok_result(code, date, cfg, status="empty", error="no submitted orders")

        order_channels = (
            ev.loc[ev["etype"].eq("order"), ["order_id", "channel_no"]]
            .drop_duplicates("order_id", keep="first")
            .rename(columns={"channel_no": "submit_channel"})
        )
        life = life.merge(order_channels, on="order_id", how="left", validate="one_to_one")
        life["submit_channel"] = (
            pd.to_numeric(life["submit_channel"], errors="coerce").fillna(0).astype("int64")
        )

        ee_flags = EEMethod(cfg.method_params("m1_ee")).order_flags(ev, life)
        ccp_method = CCPMethod(cfg.method_params("m3_ccp"))
        sruns_flags = ccp_method.order_flags(ev, life)
        if benchmark_sresp:
            # Task 3 measures the optional detector's full L1 reconstruction
            # before deciding whether to register attn__sresp_* factors.
            ccp_method._sresp_events(ev, life)
        flags = life[["order_id"]].merge(ee_flags, on="order_id", how="left", validate="one_to_one")
        flags = flags.merge(sruns_flags, on="order_id", how="left", validate="one_to_one")
        for column in ["flag_ee_step1", "flag_ee_step2", "flag_ee", "flag_ccp_sruns"]:
            flags[column] = flags[column].fillna(False).astype(bool)
        flags["flag_fast_cancel_1s"] = flags["flag_ee_step1"]
        flags["flag_core_union"] = flags["flag_ee"] | flags["flag_ccp_sruns"]

        working = life.merge(flags, on="order_id", how="left", validate="one_to_one")
        threshold_values = tuple(
            float(value) for value in cfg.raw["attention"]["fast_cancel_thresholds_s"]
        )
        if len(threshold_values) != len(FAST_CANCEL_THRESHOLD_TRACES):
            raise ValueError(
                "attention.fast_cancel_thresholds_s must define exactly "
                f"{len(FAST_CANCEL_THRESHOLD_TRACES)} thresholds"
            )
        thresholds = dict(zip(FAST_CANCEL_THRESHOLD_TRACES, threshold_values, strict=True))
        cancel_lag_s = (working["cancel_ts"] - working["submit_ts"]).dt.total_seconds()
        cancelled = working["cancel_ts"].notna() & cancel_lag_s.ge(0)
        masks = {
            "ee": working["flag_ee"],
            "fast_cancel_500ms": cancelled
            & cancel_lag_s.lt(thresholds["fast_cancel_500ms"]),
            "fast_cancel_1s": working["flag_ee_step1"],
            "fast_cancel_2s": cancelled & cancel_lag_s.lt(thresholds["fast_cancel_2s"]),
            "fast_cancel_10s": cancelled & cancel_lag_s.lt(thresholds["fast_cancel_10s"]),
            "cancel_any": cancelled,
            "taker": working["is_taker"].astype(bool),
            "sruns": working["flag_ccp_sruns"],
            "core_union": working["flag_core_union"],
        }
        for trace, mask in masks.items():
            flags[f"flag_{trace}"] = mask.astype(bool).to_numpy()

        price_scale = float(cfg.raw["runtime"]["price_scale"])
        submit_price_tick = pd.to_numeric(working["submit_price_tick"], errors="coerce")
        # Limit orders (submit_price_tick > 0) are the common case and fully
        # vectorizable; only the rare fallback rows need the row-wise trade lookup.
        vectorized_ok = submit_price_tick.notna() & submit_price_tick.gt(0) & (price_scale > 0)
        effective_price = pd.Series(float("nan"), index=working.index, dtype="float64")
        effective_price.loc[vectorized_ok] = submit_price_tick.loc[vectorized_ok] / price_scale
        fallback_index = working.index[~vectorized_ok]
        if len(fallback_index):
            effective_price.loc[fallback_index] = working.loc[fallback_index].apply(
                lambda row: _effective_price(row, price_scale=price_scale), axis=1
            )
        working["effective_price"] = effective_price
        working["submit_qty"] = pd.to_numeric(working["submit_qty"], errors="coerce")
        working["amount_weight"] = working["submit_qty"] * working["effective_price"]

        count_weight = pd.Series(1.0, index=working.index)
        qty_weight = working["submit_qty"].where(working["submit_qty"].gt(0))
        amount_weight = working["amount_weight"].where(working["amount_weight"].gt(0))
        weights = {"count": count_weight, "qty": qty_weight, "amount": amount_weight}

        row = _base_row(code, date, cfg)
        row.update(
            {
                "factor_status": "ok",
                "factor_error": "",
                "order_count": int(len(working)),
                "submit_qty_total": float(working["submit_qty"].where(working["submit_qty"].gt(0)).sum()),
                "amount_weight_total": float(amount_weight.sum()),
                "amount_weight_coverage": _safe_ratio(
                    working.loc[amount_weight.notna(), "submit_qty"].sum(),
                    working["submit_qty"].where(working["submit_qty"].gt(0)).sum(),
                ),
                **{f"{trace}_order_count": int(mask.sum()) for trace, mask in masks.items()},
            }
        )
        for trace, mask in masks.items():
            for weight_name, weight in weights.items():
                row[f"attn__{trace}_{weight_name}_share"] = _weighted_share(mask, weight)

        return AttentionStockDayResult(pd.DataFrame([row]), flags)
    except Exception as exc:  # stock-day failures are data, not control-flow failures
        return _non_ok_result(code, date, cfg, status="error", error=f"{type(exc).__name__}: {exc}")


def _effective_price(row: pd.Series, *, price_scale: float) -> float:
    submit_price_tick = pd.to_numeric(row.get("submit_price_tick"), errors="coerce")
    if pd.notna(submit_price_tick) and float(submit_price_tick) > 0 and price_scale > 0:
        return float(submit_price_tick) / price_scale
    trades = row.get("trades")
    if isinstance(trades, list) and trades:
        ordered = sorted(trades, key=lambda item: int(item.get("event_pos", 0)))
        first_price_tick = pd.to_numeric(ordered[0].get("price_tick"), errors="coerce")
        if pd.notna(first_price_tick) and float(first_price_tick) > 0 and price_scale > 0:
            return float(first_price_tick) / price_scale
    return float("nan")


def _weighted_share(mask: pd.Series, weight: pd.Series) -> float:
    valid = pd.to_numeric(weight, errors="coerce").where(lambda values: values.gt(0))
    denominator = float(valid.sum())
    if not np.isfinite(denominator) or denominator <= 0:
        return float("nan")
    numerator = float(valid.where(mask.astype(bool), 0.0).sum())
    return numerator / denominator


def _safe_ratio(numerator: object, denominator: object) -> float:
    denominator_value = float(denominator)
    if not np.isfinite(denominator_value) or denominator_value <= 0:
        return float("nan")
    return float(numerator) / denominator_value


def _base_row(code: str, date: str, cfg: BenchConfig) -> dict[str, object]:
    return {
        "code": str(code).zfill(6),
        "date": str(date),
        "config_hash": cfg.config_hash,
        "factor_registry_hash": factor_registry_hash(),
    }


def _non_ok_result(
    code: str,
    date: str,
    cfg: BenchConfig,
    *,
    status: str,
    error: str,
) -> AttentionStockDayResult:
    row = _base_row(code, date, cfg)
    row.update(
        {
            "factor_status": status,
            "factor_error": error,
            "order_count": 0,
            "submit_qty_total": 0.0,
            "amount_weight_total": 0.0,
            "amount_weight_coverage": float("nan"),
            **{f"{trace}_order_count": 0 for trace in TRACE_NAMES},
        }
    )
    row.update({column: float("nan") for column in ATTENTION_FACTOR_COLUMNS})
    return AttentionStockDayResult(pd.DataFrame([row]), pd.DataFrame())
