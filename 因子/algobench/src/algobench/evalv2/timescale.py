from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml
from scipy import stats

from ..paths import (
    anchor_stock_day_path,
    anchor_stock_static_path,
    evalv2_config_path,
    evalv2_path,
    factor_registry_path,
    flags_path,
    lifecycle_path,
    panel_day_path,
    panel_day_wide_path,
    scorecard_v2_path,
)
from ..report import write_parquet
from .registry import FactorEntry, Registry
from .report import empty_scorecard, update_scorecard_l3
from .residualize import build_model_frame, match_controls, residualize_factors


PROFILE_METRICS = [
    "life_median_s",
    "life_lt_1s_share",
    "life_1_3s_share",
    "life_gt_3s_share",
    "intarr_median_s",
    "intarr_lt_1s_share",
    "intarr_1_3s_share",
    "intarr_gt_3s_share",
    "life_values_json",
    "intarr_values_json",
]
DISTANCE_COLUMNS = [
    "ts_life_ks",
    "ts_life_wasserstein",
    "ts_life_pvalue",
    "ts_life_ks_asymp_pvalue",
    "ts_life_mannwhitney_pvalue",
    "ts_life_median_high",
    "ts_life_median_base",
    "ts_life_share_lt1s_high",
    "ts_life_share_lt1s_base",
    "ts_life_share_1_3s_high",
    "ts_life_share_1_3s_base",
    "ts_life_share_gt3s_high",
    "ts_life_share_gt3s_base",
    "ts_intarr_ks",
    "ts_intarr_wasserstein",
    "ts_intarr_pvalue",
    "ts_intarr_ks_asymp_pvalue",
    "ts_intarr_mannwhitney_pvalue",
    "ts_intarr_median_high",
    "ts_intarr_median_base",
    "ts_intarr_share_lt1s_high",
    "ts_intarr_share_lt1s_base",
    "ts_intarr_share_1_3s_high",
    "ts_intarr_share_1_3s_base",
    "ts_intarr_share_gt3s_high",
    "ts_intarr_share_gt3s_base",
    "ts_shift",
    "ts_distinguishable",
    "ts_pvalue",
    "ts_evidence_used",
    "ts_n_high_orders",
    "ts_n_base_orders",
]
EVIDENCE_ALL = frozenset({"lifetime", "interarrival"})
FEATURE_EVIDENCE_BLOCKS = {
    "cancel_lifetime": frozenset({"lifetime"}),
    "interarrival_time": frozenset({"interarrival"}),
    "clock_periodicity": frozenset({"interarrival"}),
    "similar_order_chain": frozenset({"interarrival"}),
    "burst_intensity": frozenset({"interarrival"}),
    "response_latency": frozenset({"interarrival"}),
}
TIMESCALE_PROFILE_COLUMNS = [
    "factor",
    "code",
    "date",
    "row_type",
    "sample",
    "n_orders",
    "n_days",
    *PROFILE_METRICS,
    *DISTANCE_COLUMNS,
    "reason",
]


@dataclass(frozen=True)
class TimescaleResult:
    profile: pd.DataFrame
    scorecard: pd.DataFrame
    profile_path: Path
    scorecard_path: Path


def run_timescale(cfg: Any) -> TimescaleResult:
    registry = Registry.load(factor_registry_path())
    params = _load_evalv2_params()
    panel = _load_panel(cfg.output_root)
    anchors = pd.read_parquet(anchor_stock_day_path(cfg.output_root)) if anchor_stock_day_path(cfg.output_root).exists() else pd.DataFrame()
    static = pd.read_parquet(anchor_stock_static_path(cfg.output_root)) if anchor_stock_static_path(cfg.output_root).exists() else pd.DataFrame()
    orders = load_orderflow(cfg)
    profile = build_timescale_profiles(panel, anchors, static, orders, registry, params=params)
    scorecard = _load_scorecard_or_empty(cfg.output_root, registry)
    scorecard = update_scorecard_l3(scorecard, profile)
    _remove_legacy_calibration(cfg.output_root)
    profile_path = write_parquet(profile, evalv2_path(cfg.output_root, "timescale_profile.parquet"))
    scorecard_path = write_parquet(scorecard, scorecard_v2_path(cfg.output_root))
    return TimescaleResult(profile, scorecard, profile_path, scorecard_path)


def load_orderflow(cfg: Any) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    keys: list[tuple[str, str]] = []
    for stock in cfg.stocks:
        code = str(stock["code"]).zfill(6)
        for date in cfg.dates:
            life_file = lifecycle_path(cfg.output_root, code, str(date))
            if not life_file.exists():
                continue
            life = _read_lifecycle_minimal(life_file)
            if life.empty:
                continue
            flags_file = flags_path(cfg.output_root, code, str(date))
            if flags_file.exists():
                flags = _read_flags(flags_file)
                if not flags.empty:
                    life = life.merge(flags, on="order_id", how="left")
            life["code"] = code
            life["date"] = str(date)
            frames.append(life)
            keys.append((code, str(date)))
    if not frames:
        return pd.DataFrame(columns=["code", "date", "order_id", "submit_ts", "side", "submit_qty", "life_ms"])
    orders = pd.concat(frames, ignore_index=True)
    orders["code"] = orders["code"].astype(str).str.zfill(6)
    orders["date"] = orders["date"].astype(str)
    orders["submit_ts"] = pd.to_datetime(orders["submit_ts"], errors="coerce")
    if "cancel_ts" in orders:
        orders["cancel_ts"] = pd.to_datetime(orders["cancel_ts"], errors="coerce")
    out = orders.dropna(subset=["submit_ts"])
    out.attrs["stock_day_keys"] = list(dict.fromkeys(keys))
    return out


def build_timescale_profiles(
    panel: pd.DataFrame,
    anchors: pd.DataFrame,
    static: pd.DataFrame,
    orders: pd.DataFrame,
    registry: Registry,
    *,
    params: dict[str, Any] | None = None,
) -> pd.DataFrame:
    params = params or {}
    frame = build_model_frame(panel, anchors, static)
    if not frame.empty:
        frame["code"] = frame["code"].astype(str).str.zfill(6)
        frame["date"] = frame["date"].astype(str)
    factor_names = [entry.name for entry in registry.entries if entry.name in frame.columns]
    residual = residualize_factors(frame, registry, factor_names=factor_names).residual_panel if factor_names else pd.DataFrame()
    if not residual.empty:
        residual["code"] = frame["code"].astype(str).str.zfill(6)
        residual["date"] = frame["date"].astype(str)
    rows: list[dict[str, object]] = []
    rng = np.random.default_rng(int(params.get("placebo_seed", 20260709)))
    order_groups = _order_groups(orders)
    for entry in registry.entries:
        rows.extend(_factor_profile_rows(frame, residual, orders, order_groups, entry, params=params, rng=rng))
    if not rows:
        return pd.DataFrame(columns=TIMESCALE_PROFILE_COLUMNS)
    return pd.DataFrame(rows, columns=TIMESCALE_PROFILE_COLUMNS)


def timescale_profile(orders: pd.DataFrame, baseline: pd.DataFrame | None = None, *, params: dict[str, Any] | None = None) -> dict[str, object]:
    params = params or {}
    if orders.empty:
        return _empty_distribution_profile()
    clean = _normalize_orders(orders)
    if clean.empty:
        return _empty_distribution_profile()
    stat_orders = _stat_orders_sample(clean, params)
    life_s = lifetime_distribution(stat_orders)
    intarr_s = interarrival_distribution(stat_orders)
    return {
        "n_orders": int(len(clean)),
        "n_days": int(clean[["code", "date"]].drop_duplicates().shape[0]) if {"code", "date"}.issubset(clean.columns) else 1,
        "life_median_s": _median_or_na(life_s),
        "life_lt_1s_share": _share_between(life_s, 0.0, 1.0),
        "life_1_3s_share": _share_between(life_s, 1.0, 3.0),
        "life_gt_3s_share": _share_gt(life_s, 3.0),
        "intarr_median_s": _median_or_na(intarr_s),
        "intarr_lt_1s_share": _share_between(intarr_s, 0.0, 1.0),
        "intarr_1_3s_share": _share_between(intarr_s, 1.0, 3.0),
        "intarr_gt_3s_share": _share_gt(intarr_s, 3.0),
        "life_values_json": _values_json(life_s, params),
        "intarr_values_json": _values_json(intarr_s, params),
    }


def lifetime_distribution(orders: pd.DataFrame) -> np.ndarray:
    return _life_seconds(orders)


def interarrival_distribution(orders: pd.DataFrame) -> np.ndarray:
    return _interarrival_seconds(orders)


def dist_distance(high: np.ndarray, base: np.ndarray, *, log_scale: bool) -> dict[str, object]:
    high_raw = _clean_seconds(high)
    base_raw = _clean_seconds(base)
    if len(high_raw) == 0 or len(base_raw) == 0:
        return _empty_distance()
    high_cmp = np.log1p(high_raw) if log_scale else high_raw
    base_cmp = np.log1p(base_raw) if log_scale else base_raw
    ks = stats.ks_2samp(high_cmp, base_cmp)
    try:
        mw = stats.mannwhitneyu(high_cmp, base_cmp, alternative="two-sided")
        mw_p = float(mw.pvalue)
    except ValueError:
        mw_p = pd.NA
    return {
        "ks": float(ks.statistic),
        "ks_asymp_pvalue": float(ks.pvalue),
        "wasserstein": float(stats.wasserstein_distance(high_cmp, base_cmp)),
        "mannwhitney_pvalue": mw_p,
        "median_high": float(np.median(high_raw)),
        "median_base": float(np.median(base_raw)),
        "share_lt1s_high": _share_between(high_raw, 0.0, 1.0),
        "share_lt1s_base": _share_between(base_raw, 0.0, 1.0),
        "share_1_3s_high": _share_between(high_raw, 1.0, 3.0),
        "share_1_3s_base": _share_between(base_raw, 1.0, 3.0),
        "share_gt3s_high": _share_gt(high_raw, 3.0),
        "share_gt3s_base": _share_gt(base_raw, 3.0),
    }


def placebo_pvalue(
    all_orders: pd.DataFrame,
    high_orders: pd.DataFrame,
    *,
    dimension: str = "lifetime",
    observed: float | None = None,
    params: dict[str, Any] | None = None,
    rng: np.random.Generator | None = None,
) -> dict[str, object]:
    params = params or {}
    rng = rng or np.random.default_rng(20260709)
    all_norm = _normalize_orders(all_orders)
    high_norm = _normalize_orders(high_orders)
    if all_norm.empty or high_norm.empty or dimension not in EVIDENCE_ALL:
        return {"ts_pvalue": pd.NA, "placebo_metric": dimension, "placebo_n": 0, "placebo_reason": "insufficient_orders"}
    all_norm, high_norm = _cap_permutation_orders(all_norm, high_norm, params, rng)
    observed_value = _observed_ks(high_norm, _anti_join_orders(all_norm, high_norm), dimension, params) if observed is None else observed
    if pd.isna(observed_value):
        return {"ts_pvalue": pd.NA, "placebo_metric": dimension, "placebo_n": 0, "placebo_reason": "observed_na"}
    n = max(int(params.get("ts_permutation_n", params.get("ts_placebo_n", 200))), 0)
    n = min(n, 500)
    values: list[float] = []
    if _can_within_day_permute(all_norm, high_norm):
        for _ in range(n):
            sample_parts = []
            base_parts = []
            for key, part_all in all_norm.groupby(["code", "date"], sort=False):
                code, date = key
                part_high = high_norm[high_norm["code"].eq(str(code).zfill(6)) & high_norm["date"].eq(str(date))]
                if part_high.empty:
                    continue
                take = min(len(part_high), len(part_all) - 1)
                if take <= 0:
                    continue
                idx = rng.choice(part_all.index.to_numpy(), size=take, replace=False)
                sample_parts.append(part_all.loc[idx])
                base_parts.append(part_all.drop(index=idx))
            if not sample_parts or not base_parts:
                break
            sample = pd.concat(sample_parts, ignore_index=True)
            base = pd.concat(base_parts, ignore_index=True)
            stat_value = _observed_ks(sample, base, dimension, params)
            if pd.notna(stat_value):
                values.append(float(stat_value))
    if not values:
        values = _day_label_permutation_values(all_norm, high_norm, dimension, params=params, rng=rng, n=n)
    if not values:
        return {"ts_pvalue": pd.NA, "placebo_metric": dimension, "placebo_n": 0, "placebo_reason": "empty_permutation"}
    extreme = sum(v >= float(observed_value) for v in values)
    return {
        "ts_pvalue": float((extreme + 1) / (len(values) + 1)),
        "placebo_metric": dimension,
        "placebo_n": int(len(values)),
        "placebo_reason": "",
    }


def _factor_profile_rows(
    frame: pd.DataFrame,
    residual: pd.DataFrame,
    orders: pd.DataFrame,
    order_groups: dict[tuple[str, str], pd.DataFrame],
    entry: FactorEntry,
    *,
    params: dict[str, Any],
    rng: np.random.Generator,
) -> list[dict[str, object]]:
    if entry.name not in residual.columns or orders.empty:
        return [_empty_profile_row(entry.name, "factor_summary", "delta", "factor_missing" if entry.name not in residual.columns else "missing_orderflow")]
    selected = _select_stock_day_sets(frame, residual, entry, params)
    if selected["reason"]:
        return [_empty_profile_row(entry.name, "factor_summary", "delta", selected["reason"])]
    high_orders = _orders_for_keys(order_groups, selected["high_keys"])
    base_orders = _orders_for_keys(order_groups, selected["base_keys"])
    high_profile = timescale_profile(high_orders, orders, params=params)
    base_profile = timescale_profile(base_orders, orders, params=params)
    if int(high_profile.get("n_orders", 0) or 0) == 0 or int(base_profile.get("n_orders", 0) or 0) == 0:
        return [_empty_profile_row(entry.name, "factor_summary", "delta", "missing_selected_orders")]
    rows = [
        _detail_row(entry.name, "factor_summary", "high", high_profile),
        _detail_row(entry.name, "factor_summary", "base", base_profile),
    ]
    rows.append(
        _summary_row(
            entry,
            high_orders,
            base_orders,
            high_profile,
            base_profile,
            allowed_timescale_evidence(entry),
            params=params,
            rng=rng,
        )
    )
    return rows


def allowed_timescale_evidence(entry: FactorEntry) -> set[str]:
    blocked: set[str] = set()
    for feature in entry.features_used:
        blocked.update(FEATURE_EVIDENCE_BLOCKS.get(feature, frozenset()))
    return set(EVIDENCE_ALL) - blocked


def _summary_row(
    entry: FactorEntry,
    high_orders: pd.DataFrame,
    base_orders: pd.DataFrame,
    high_profile: dict[str, object],
    base_profile: dict[str, object],
    allowed: set[str],
    *,
    params: dict[str, Any],
    rng: np.random.Generator,
) -> dict[str, object]:
    row = _detail_row(entry.name, "factor_summary", "delta", {})
    row.update({"ts_n_high_orders": int(len(high_orders)), "ts_n_base_orders": int(len(base_orders))})
    if not allowed:
        row.update({"ts_evidence_used": "excluded_by_circularity", "ts_distinguishable": False, "reason": ""})
        return row
    min_each = int(params.get("ts_min_orders_each_side", 30))
    if len(high_orders) < min_each or len(base_orders) < min_each:
        row.update({"ts_evidence_used": ",".join(sorted(allowed)), "ts_distinguishable": False, "reason": "insufficient_orders"})
        return row
    high_eval, base_eval = _cap_distance_pair(high_orders, base_orders, params, rng)
    all_selected = pd.concat([high_eval, base_eval], ignore_index=True)
    p_threshold = float(params.get("ts_distinct_pvalue", 0.05))
    log_scale = bool(params.get("ts_log_scale", True))
    life_result = _dimension_summary("life", "lifetime", high_eval, base_eval, all_selected, allowed, log_scale, params, rng)
    intarr_result = _dimension_summary("intarr", "interarrival", high_eval, base_eval, all_selected, allowed, log_scale, params, rng)
    row.update(life_result)
    row.update(intarr_result)
    row["ts_shift"] = _shift_label(row.get("ts_life_median_high", pd.NA), row.get("ts_life_median_base", pd.NA))
    p_candidates = [
        row.get("ts_life_pvalue", pd.NA) if "lifetime" in allowed else pd.NA,
        row.get("ts_intarr_pvalue", pd.NA) if "interarrival" in allowed else pd.NA,
    ]
    valid_p = [float(value) for value in p_candidates if pd.notna(value)]
    row["ts_distinguishable"] = bool(valid_p and min(valid_p) <= p_threshold)
    row["ts_pvalue"] = _primary_pvalue(row, allowed)
    row["ts_evidence_used"] = ",".join(sorted(allowed))
    row["reason"] = "" if valid_p else "insufficient_distribution"
    return row


def _dimension_summary(
    prefix: str,
    dimension: str,
    high_orders: pd.DataFrame,
    base_orders: pd.DataFrame,
    all_selected: pd.DataFrame,
    allowed: set[str],
    log_scale: bool,
    params: dict[str, Any],
    rng: np.random.Generator,
) -> dict[str, object]:
    columns = {
        f"ts_{prefix}_ks": pd.NA,
        f"ts_{prefix}_wasserstein": pd.NA,
        f"ts_{prefix}_pvalue": pd.NA,
        f"ts_{prefix}_ks_asymp_pvalue": pd.NA,
        f"ts_{prefix}_mannwhitney_pvalue": pd.NA,
        f"ts_{prefix}_median_high": pd.NA,
        f"ts_{prefix}_median_base": pd.NA,
        f"ts_{prefix}_share_lt1s_high": pd.NA,
        f"ts_{prefix}_share_lt1s_base": pd.NA,
        f"ts_{prefix}_share_1_3s_high": pd.NA,
        f"ts_{prefix}_share_1_3s_base": pd.NA,
        f"ts_{prefix}_share_gt3s_high": pd.NA,
        f"ts_{prefix}_share_gt3s_base": pd.NA,
    }
    if dimension not in allowed:
        return columns
    high_values = _distribution_for_dimension(high_orders, dimension)
    base_values = _distribution_for_dimension(base_orders, dimension)
    distance = dist_distance(high_values, base_values, log_scale=log_scale)
    columns.update(
        {
            f"ts_{prefix}_ks": distance["ks"],
            f"ts_{prefix}_wasserstein": distance["wasserstein"],
            f"ts_{prefix}_ks_asymp_pvalue": distance["ks_asymp_pvalue"],
            f"ts_{prefix}_mannwhitney_pvalue": distance["mannwhitney_pvalue"],
            f"ts_{prefix}_median_high": distance["median_high"],
            f"ts_{prefix}_median_base": distance["median_base"],
            f"ts_{prefix}_share_lt1s_high": distance["share_lt1s_high"],
            f"ts_{prefix}_share_lt1s_base": distance["share_lt1s_base"],
            f"ts_{prefix}_share_1_3s_high": distance["share_1_3s_high"],
            f"ts_{prefix}_share_1_3s_base": distance["share_1_3s_base"],
            f"ts_{prefix}_share_gt3s_high": distance["share_gt3s_high"],
            f"ts_{prefix}_share_gt3s_base": distance["share_gt3s_base"],
        }
    )
    if pd.notna(columns[f"ts_{prefix}_ks"]):
        p = placebo_pvalue(all_selected, high_orders, dimension=dimension, observed=float(columns[f"ts_{prefix}_ks"]), params=params, rng=rng)
        columns[f"ts_{prefix}_pvalue"] = p["ts_pvalue"]
    return columns


def _select_stock_day_sets(frame: pd.DataFrame, residual: pd.DataFrame, entry: FactorEntry, params: dict[str, Any]) -> dict[str, object]:
    if frame.empty or residual.empty or entry.name not in residual:
        return {"high_keys": [], "base_keys": [], "reason": "factor_missing"}
    values = pd.to_numeric(residual[entry.name], errors="coerce")
    valid = frame.loc[values.notna(), ["code", "date"]].copy()
    valid["_value"] = values.loc[values.notna()].to_numpy(dtype=float)
    if valid.empty or valid["_value"].nunique() < 2:
        return {"high_keys": [], "base_keys": [], "reason": "insufficient_factor_variation"}
    q = float(params.get("ts_top_decile", 0.10))
    q = min(max(q, 0.01), 0.50)
    if entry.direction == "low_is_more":
        cutoff = valid["_value"].quantile(q)
        high = valid[valid["_value"].le(cutoff)]
    else:
        cutoff = valid["_value"].quantile(1.0 - q)
        high = valid[valid["_value"].ge(cutoff)]
    high = high.drop_duplicates(["code", "date"])
    candidates = frame.loc[~frame[["code", "date"]].apply(tuple, axis=1).isin(set(high[["code", "date"]].apply(tuple, axis=1)))].copy()
    matches = match_controls(frame.loc[high.index], candidates, k=int(params.get("match_k", 5))) if not candidates.empty else pd.DataFrame()
    if matches.empty:
        if entry.direction == "low_is_more":
            base = valid[valid["_value"].ge(valid["_value"].quantile(1.0 - q))]
        else:
            base = valid[valid["_value"].le(valid["_value"].quantile(q))]
    else:
        base = frame.loc[matches["control_index"].to_numpy(), ["code", "date"]].drop_duplicates()
    if high.empty or base.empty:
        return {"high_keys": [], "base_keys": [], "reason": "missing_matched_controls"}
    return {"high_keys": _key_tuples(high), "base_keys": _key_tuples(base), "reason": ""}


def _observed_ks(high_orders: pd.DataFrame, base_orders: pd.DataFrame, dimension: str, params: dict[str, Any]) -> object:
    result = dist_distance(
        _distribution_for_dimension(high_orders, dimension),
        _distribution_for_dimension(base_orders, dimension),
        log_scale=bool(params.get("ts_log_scale", True)),
    )
    return result["ks"]


def _cap_distance_pair(
    high_orders: pd.DataFrame,
    base_orders: pd.DataFrame,
    params: dict[str, Any],
    rng: np.random.Generator,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    max_each = int(params.get("ts_distance_max_orders_per_group", params.get("ts_permutation_max_orders_per_group", 2000)))
    if max_each <= 0:
        return high_orders, base_orders
    return _cap_by_day(high_orders, max_each, rng), _cap_by_day(base_orders, max_each, rng)


def _cap_by_day(orders: pd.DataFrame, max_each: int, rng: np.random.Generator) -> pd.DataFrame:
    if orders.empty:
        return orders
    parts = []
    for _, part in orders.groupby(["code", "date"], sort=False):
        if len(part) > max_each:
            part = part.loc[rng.choice(part.index.to_numpy(), size=max_each, replace=False)]
        parts.append(part)
    return pd.concat(parts, ignore_index=True) if parts else orders.iloc[0:0].copy()


def _cap_permutation_orders(
    all_orders: pd.DataFrame,
    high_orders: pd.DataFrame,
    params: dict[str, Any],
    rng: np.random.Generator,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    max_each = int(params.get("ts_permutation_max_orders_per_group", 2000))
    if max_each <= 0:
        return all_orders, high_orders
    high_ids = _identity_set(high_orders)
    all_parts = []
    high_parts = []
    for _, part_all in all_orders.groupby(["code", "date"], sort=False):
        is_high = _identity_mask(part_all, high_ids)
        part_high = part_all.loc[is_high]
        part_base = part_all.loc[~is_high]
        if len(part_high) > max_each:
            part_high = part_high.loc[rng.choice(part_high.index.to_numpy(), size=max_each, replace=False)]
        if len(part_base) > max_each:
            part_base = part_base.loc[rng.choice(part_base.index.to_numpy(), size=max_each, replace=False)]
        if not part_high.empty:
            high_parts.append(part_high)
        all_parts.extend([part_high, part_base])
    capped_all = pd.concat([part for part in all_parts if not part.empty], ignore_index=True) if all_parts else all_orders.iloc[0:0].copy()
    capped_high = pd.concat(high_parts, ignore_index=True) if high_parts else high_orders.iloc[0:0].copy()
    return capped_all, capped_high


def _can_within_day_permute(all_orders: pd.DataFrame, high_orders: pd.DataFrame) -> bool:
    high_ids = _identity_set(high_orders)
    for _, part_all in all_orders.groupby(["code", "date"], sort=False):
        count_high = int(_identity_mask(part_all, high_ids).sum())
        if 0 < count_high < len(part_all):
            return True
    return False


def _day_label_permutation_values(
    all_orders: pd.DataFrame,
    high_orders: pd.DataFrame,
    dimension: str,
    *,
    params: dict[str, Any],
    rng: np.random.Generator,
    n: int,
) -> list[float]:
    keys = _key_tuples(all_orders)
    high_keys = set(_key_tuples(high_orders))
    if len(keys) < 4 or not high_keys:
        return []
    take = min(len(high_keys), len(keys) - 1)
    day_values = {
        key: _distribution_for_dimension(part, dimension)
        for key, part in all_orders.groupby(["code", "date"], sort=False)
    }
    values: list[float] = []
    key_arr = np.array(keys, dtype=object)
    for _ in range(n):
        shuffled = rng.permutation(key_arr)
        hi = [tuple(x) for x in shuffled[:take]]
        ba = [tuple(x) for x in shuffled[take:]]
        high_arr = _concat_arrays(day_values, hi)
        base_arr = _concat_arrays(day_values, ba)
        result = dist_distance(high_arr, base_arr, log_scale=bool(params.get("ts_log_scale", True)))
        if pd.notna(result["ks"]):
            values.append(float(result["ks"]))
    return values


def _identity_set(orders: pd.DataFrame) -> set[tuple[str, str, str]]:
    if orders.empty or "order_id" not in orders:
        return set()
    return set(_identity_key(orders).tolist())


def _identity_mask(orders: pd.DataFrame, identities: set[str]) -> pd.Series:
    if not identities or "order_id" not in orders:
        return pd.Series(False, index=orders.index)
    return _identity_key(orders).isin(identities)


def _identity_key(orders: pd.DataFrame) -> pd.Series:
    return (
        orders["code"].astype(str).str.zfill(6)
        + "|"
        + orders["date"].astype(str)
        + "|"
        + orders["order_id"].astype(str)
    )


def _concat_arrays(day_values: dict[tuple[str, str], np.ndarray], keys: list[tuple[str, str]]) -> np.ndarray:
    arrays = [day_values[key] for key in keys if key in day_values and len(day_values[key])]
    return np.concatenate(arrays) if arrays else np.array([], dtype=float)


def _distribution_for_dimension(orders: pd.DataFrame, dimension: str) -> np.ndarray:
    if dimension == "lifetime":
        return lifetime_distribution(orders)
    if dimension == "interarrival":
        return interarrival_distribution(orders)
    return np.array([], dtype=float)


def _primary_pvalue(row: dict[str, object], allowed: set[str]) -> object:
    candidates = []
    if "lifetime" in allowed:
        candidates.append(row.get("ts_life_pvalue", pd.NA))
    if "interarrival" in allowed:
        candidates.append(row.get("ts_intarr_pvalue", pd.NA))
    valid = [float(value) for value in candidates if pd.notna(value)]
    return float(min(valid)) if valid else pd.NA


def _shift_label(high: object, base: object) -> object:
    if pd.isna(high) or pd.isna(base):
        return pd.NA
    high_f = float(high)
    base_f = float(base)
    scale = max(abs(base_f), 1e-9)
    if abs(high_f - base_f) / scale <= 0.05:
        return "similar"
    return "shorter" if high_f < base_f else "longer"


def _aggregate_profiles_for_keys(day_profiles: dict[tuple[str, str], dict[str, object]], keys: list[tuple[str, str]]) -> dict[str, object]:
    profiles = [day_profiles[key] for key in keys if key in day_profiles]
    if not profiles:
        return _empty_distribution_profile()
    out: dict[str, object] = {
        "n_orders": int(sum(int(profile.get("n_orders", 0) or 0) for profile in profiles)),
        "n_days": int(sum(int(profile.get("n_days", 0) or 0) for profile in profiles)),
    }
    weights = np.array([max(float(profile.get("n_orders", 0) or 0), 1.0) for profile in profiles], dtype=float)
    for metric in PROFILE_METRICS:
        if metric.endswith("_json"):
            out[metric] = "[]"
            continue
        values = np.array([float(profile[metric]) for profile in profiles if pd.notna(profile.get(metric, pd.NA))], dtype=float)
        if len(values) == 0:
            out[metric] = pd.NA
            continue
        metric_weights = np.array(
            [weights[i] for i, profile in enumerate(profiles) if pd.notna(profile.get(metric, pd.NA))],
            dtype=float,
        )
        out[metric] = float(np.average(values, weights=metric_weights))
    return out


def _normalize_orders(orders: pd.DataFrame) -> pd.DataFrame:
    clean = orders.copy()
    if clean.empty:
        return clean
    if "code" not in clean:
        clean["code"] = ""
    if "date" not in clean:
        clean["date"] = pd.to_datetime(clean["submit_ts"], errors="coerce").dt.strftime("%Y-%m-%d")
    clean["code"] = clean["code"].astype(str).str.zfill(6)
    clean["date"] = clean["date"].astype(str)
    clean["submit_ts"] = pd.to_datetime(clean["submit_ts"], errors="coerce")
    return clean.dropna(subset=["submit_ts"])


def _stat_orders_sample(orders: pd.DataFrame, params: dict[str, Any]) -> pd.DataFrame:
    max_orders = int(params.get("ts_profile_max_orders", 20_000))
    if max_orders <= 0 or len(orders) <= max_orders:
        return orders
    return orders.sort_values("submit_ts", kind="mergesort").head(max_orders).copy()


def _interarrival_seconds(orders: pd.DataFrame) -> np.ndarray:
    if orders.empty:
        return np.array([], dtype=float)
    group_cols = [col for col in ["code", "date", "side"] if col in orders.columns]
    vals = []
    for _, part in orders.sort_values("submit_ts").groupby(group_cols or ["date"], sort=False):
        delta = part["submit_ts"].diff().dt.total_seconds().dropna()
        delta = delta[delta >= 0]
        if not delta.empty:
            vals.append(delta.to_numpy(dtype=float))
    return np.concatenate(vals) if vals else np.array([], dtype=float)


def _life_seconds(orders: pd.DataFrame) -> np.ndarray:
    if "life_ms" in orders:
        life = pd.to_numeric(orders["life_ms"], errors="coerce") / 1000.0
    elif "life_s" in orders:
        life = pd.to_numeric(orders["life_s"], errors="coerce")
    elif {"submit_ts", "cancel_ts"}.issubset(orders.columns):
        life = (pd.to_datetime(orders["cancel_ts"], errors="coerce") - pd.to_datetime(orders["submit_ts"], errors="coerce")).dt.total_seconds()
    else:
        return np.array([], dtype=float)
    life = life.dropna()
    life = life[life >= 0]
    return life.to_numpy(dtype=float)


def _clean_seconds(values: np.ndarray) -> np.ndarray:
    arr = np.asarray(values, dtype=float)
    arr = arr[np.isfinite(arr)]
    return arr[arr >= 0]


def _empty_distance() -> dict[str, object]:
    return {
        "ks": pd.NA,
        "ks_asymp_pvalue": pd.NA,
        "wasserstein": pd.NA,
        "mannwhitney_pvalue": pd.NA,
        "median_high": pd.NA,
        "median_base": pd.NA,
        "share_lt1s_high": pd.NA,
        "share_lt1s_base": pd.NA,
        "share_1_3s_high": pd.NA,
        "share_1_3s_base": pd.NA,
        "share_gt3s_high": pd.NA,
        "share_gt3s_base": pd.NA,
    }


def _empty_distribution_profile() -> dict[str, object]:
    return {metric: pd.NA for metric in PROFILE_METRICS} | {
        "n_orders": 0,
        "n_days": 0,
        "life_values_json": "[]",
        "intarr_values_json": "[]",
    }


def _median_or_na(values: np.ndarray) -> object:
    clean = _clean_seconds(values)
    return float(np.median(clean)) if len(clean) else pd.NA


def _share_between(values: np.ndarray, left: float, right: float) -> object:
    clean = _clean_seconds(values)
    if len(clean) == 0:
        return pd.NA
    return float(np.mean((clean >= left) & (clean < right)))


def _share_gt(values: np.ndarray, threshold: float) -> object:
    clean = _clean_seconds(values)
    if len(clean) == 0:
        return pd.NA
    return float(np.mean(clean > threshold))


def _values_json(values: np.ndarray, params: dict[str, Any]) -> str:
    clean = _clean_seconds(values)
    if len(clean) == 0:
        return "[]"
    max_values = int(params.get("ts_distribution_max_points", 20_000))
    if max_values > 0 and len(clean) > max_values:
        clean = clean[:max_values]
    return json.dumps([float(x) for x in clean], ensure_ascii=True)


def _order_groups(orders: pd.DataFrame) -> dict[tuple[str, str], pd.DataFrame]:
    if orders.empty:
        return {}
    return {(str(code).zfill(6), str(date)): part for (code, date), part in orders.groupby(["code", "date"], sort=False)}


def _orders_for_keys(orders: pd.DataFrame | dict[tuple[str, str], pd.DataFrame], keys: list[tuple[str, str]]) -> pd.DataFrame:
    if not keys:
        if isinstance(orders, dict):
            return pd.DataFrame()
        return orders.iloc[0:0].copy()
    if isinstance(orders, dict):
        parts = [orders[key] for key in keys if key in orders]
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    if orders.empty:
        return orders.iloc[0:0].copy()
    keyset = set((str(code).zfill(6), str(date)) for code, date in keys)
    mask = pd.MultiIndex.from_frame(orders[["code", "date"]]).isin(keyset)
    return orders.loc[mask].copy()


def _anti_join_orders(all_orders: pd.DataFrame, high_orders: pd.DataFrame) -> pd.DataFrame:
    if all_orders.empty or high_orders.empty:
        return all_orders.iloc[0:0].copy()
    if "order_id" in all_orders.columns and "order_id" in high_orders.columns:
        ids = set(high_orders["order_id"].astype(str))
        return all_orders.loc[~all_orders["order_id"].astype(str).isin(ids)].copy()
    return all_orders.drop(index=high_orders.index.intersection(all_orders.index), errors="ignore")


def _key_tuples(frame: pd.DataFrame) -> list[tuple[str, str]]:
    if frame.empty or not {"code", "date"}.issubset(frame.columns):
        return []
    keys = frame[["code", "date"]].drop_duplicates()
    return [(str(row.code).zfill(6), str(row.date)) for row in keys.itertuples(index=False)]


def _detail_row(factor: str, row_type: str, sample: str, profile: dict[str, object]) -> dict[str, object]:
    row = {col: pd.NA for col in TIMESCALE_PROFILE_COLUMNS}
    row.update({"factor": factor, "row_type": row_type, "sample": sample, "reason": ""})
    for col in ["n_orders", "n_days", *PROFILE_METRICS]:
        if col in profile:
            row[col] = profile[col]
    return row


def _empty_profile_row(factor: str, row_type: str, sample: str, reason: str) -> dict[str, object]:
    row = _detail_row(factor, row_type, sample, {})
    row.update({"reason": reason, "ts_evidence_used": pd.NA, "ts_distinguishable": False})
    return row


def _read_lifecycle_minimal(path: Path) -> pd.DataFrame:
    cols = ["order_id", "code", "side", "submit_ts", "submit_qty", "cancel_ts", "life_ms", "life_s"]
    try:
        return pd.read_parquet(path, columns=cols)
    except Exception:
        df = pd.read_parquet(path)
        present = [col for col in cols if col in df.columns]
        return df[present].copy()


def _read_flags(path: Path) -> pd.DataFrame:
    try:
        flags = pd.read_parquet(path)
    except Exception:
        return pd.DataFrame()
    return flags.copy() if "order_id" in flags else pd.DataFrame()


def _load_panel(output_root: Path) -> pd.DataFrame:
    wide = panel_day_wide_path(output_root)
    deep = panel_day_path(output_root)
    if deep.exists():
        return pd.read_parquet(deep)
    if wide.exists():
        return pd.read_parquet(wide)
    return pd.DataFrame(columns=["code", "date"])


def _load_scorecard_or_empty(output_root: Path, registry: Registry) -> pd.DataFrame:
    path = scorecard_v2_path(output_root)
    return pd.read_parquet(path) if path.exists() else empty_scorecard(registry)


def _load_evalv2_params() -> dict[str, Any]:
    path = evalv2_config_path()
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}


def _remove_legacy_calibration(output_root: Path) -> None:
    path = evalv2_path(output_root, "timescale_" + "anchor_" + "calib" + "ration.parquet")
    if path.exists():
        path.unlink()
