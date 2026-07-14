from __future__ import annotations

from typing import Any

import pandas as pd

from .registry import Registry


def contamination_table(panel: pd.DataFrame, registry: Registry, *, params: dict[str, Any] | None = None) -> pd.DataFrame:
    params = params or {}
    rows = []
    if panel.empty or "date" not in panel:
        return _empty(registry, "panel_empty")
    frame = panel.copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    event_start = pd.Timestamp("2024-09-24")
    event_end = pd.Timestamp("2024-10-31")
    baseline_days = int(params.get("contamination_baseline_days", 40))
    baseline_start = event_start - pd.offsets.BDay(baseline_days)
    event = frame[frame["date"].between(event_start, event_end)]
    base = frame[frame["date"].between(baseline_start, event_start - pd.Timedelta(days=1))]
    if event.empty or base.empty:
        return _empty(registry, "insufficient_0924_window")
    liquidity_col = _first_available(frame, ["lite__message_count", "lite__event_count", "ccp__mess", "kx__otr_day"])
    if not liquidity_col:
        return _empty(registry, "missing_liquidity_proxy")
    liq_growth = _mean_ratio(event[liquidity_col], base[liquidity_col])
    for entry in registry.entries:
        if entry.name not in frame:
            rows.append({"name": entry.name, "contamination_ratio": pd.NA, "contamination_reason": "factor_missing"})
            continue
        factor_growth = _mean_ratio(event[entry.name], base[entry.name])
        ratio = pd.NA if pd.isna(factor_growth) or pd.isna(liq_growth) or abs(float(liq_growth)) < 1e-12 else float(factor_growth) / float(liq_growth)
        rows.append({"name": entry.name, "contamination_ratio": ratio, "contamination_reason": ""})
    return pd.DataFrame(rows)


def _empty(registry: Registry, reason: str) -> pd.DataFrame:
    return pd.DataFrame({"name": registry.factor_names(), "contamination_ratio": pd.NA, "contamination_reason": reason})


def _mean_ratio(event: pd.Series, base: pd.Series) -> float | pd.NA:
    event_mean = pd.to_numeric(event, errors="coerce").mean()
    base_mean = pd.to_numeric(base, errors="coerce").mean()
    if pd.isna(event_mean) or pd.isna(base_mean) or abs(float(base_mean)) < 1e-12:
        return pd.NA
    return float((event_mean - base_mean) / abs(base_mean))


def _first_available(frame: pd.DataFrame, cols: list[str]) -> str:
    for col in cols:
        if col in frame and pd.to_numeric(frame[col], errors="coerce").notna().any():
            return col
    return ""
