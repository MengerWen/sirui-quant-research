from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yaml

from ..paths import (
    anchor_stock_day_path,
    anchor_stock_static_path,
    event_calendar_path,
    evalv2_config_path,
    evalv2_path,
    factor_registry_path,
    panel_day_path,
    panel_day_wide_path,
    scorecard_v2_path,
)
from ..report import write_parquet
from .registry import FactorEntry, Registry
from .report import empty_scorecard, update_scorecard_l2
from .residualize import build_model_frame, residualize_factors


EVENT_SIGN_COLUMNS = [
    "factor",
    "event_id",
    "expected_direction",
    "observed_direction",
    "effect",
    "t_stat",
    "p_value",
    "sign_hit",
    "n_obs",
    "reason",
    "did_coef",
    "did_t_stat",
    "did_n_obs",
]
EVENT_CURVE_COLUMNS = ["factor", "event_id", "event_day", "group", "mean_value", "n_obs", "reason"]


@dataclass(frozen=True)
class EventSpec:
    id: str
    date: str
    window_start: str
    window_end: str
    type: str
    description: str
    expected: dict[str, str]
    window_days: int
    treated_rule: str
    enabled: bool = True
    needs_manual: bool = False

    @classmethod
    def from_mapping(cls, data: dict[str, Any], *, default_window_days: int) -> "EventSpec":
        event_id = str(data.get("id") or data.get("name") or data.get("event_id") or "")
        start = str(data.get("window_start") or data.get("date") or "")
        end = str(data.get("window_end") or data.get("date") or start)
        date = str(data.get("date") or start)
        expected = data.get("expected", data.get("expected_sign", {})) or {}
        expected = {str(k): _normalize_expected_direction(v) for k, v in dict(expected).items()}
        return cls(
            id=event_id,
            date=_norm_date(date),
            window_start=_norm_date(start),
            window_end=_norm_date(end),
            type=str(data.get("type", "")),
            description=str(data.get("description", data.get("notes", ""))),
            expected=expected,
            window_days=int(data.get("window_days", default_window_days)),
            treated_rule=str(data.get("treated_rule", "pre_event_factor_p75")),
            enabled=bool(data.get("enabled", True)),
            needs_manual=bool(data.get("needs_manual", False)),
        )


@dataclass(frozen=True)
class EventStudyResult:
    sign_table: pd.DataFrame
    curves: pd.DataFrame
    scorecard: pd.DataFrame
    sign_table_path: Path
    curves_path: Path
    scorecard_path: Path
    calendar_path: Path


def run_events(cfg: Any) -> EventStudyResult:
    registry = Registry.load(factor_registry_path())
    params = _load_evalv2_params()
    calendar = ensure_event_calendar(event_calendar_path(cfg.output_root))
    events = load_event_calendar(calendar, default_window_days=int(params.get("event_window_days", 20)))
    panel = _load_panel(cfg.output_root)
    anchors = pd.read_parquet(anchor_stock_day_path(cfg.output_root)) if anchor_stock_day_path(cfg.output_root).exists() else pd.DataFrame()
    static = pd.read_parquet(anchor_stock_static_path(cfg.output_root)) if anchor_stock_static_path(cfg.output_root).exists() else pd.DataFrame()
    sign_table, curves = build_event_tests(panel, anchors, static, registry, events, params=params)
    scorecard = _load_scorecard_or_empty(cfg.output_root, registry)
    scorecard = update_scorecard_l2(scorecard, sign_table)
    sign_path = write_parquet(sign_table, evalv2_path(cfg.output_root, "event_sign_table.parquet"))
    curve_path = write_parquet(curves, evalv2_path(cfg.output_root, "event_study_curves.parquet"))
    scorecard_path = write_parquet(scorecard, scorecard_v2_path(cfg.output_root))
    return EventStudyResult(sign_table, curves, scorecard, sign_path, curve_path, scorecard_path, calendar)


def build_event_tests(
    panel: pd.DataFrame,
    anchors: pd.DataFrame,
    static: pd.DataFrame,
    registry: Registry,
    events: list[EventSpec],
    *,
    params: dict[str, Any] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    params = params or {}
    enabled = [event for event in events if event.enabled and not event.needs_manual]
    if not enabled:
        return pd.DataFrame(columns=EVENT_SIGN_COLUMNS), pd.DataFrame(columns=EVENT_CURVE_COLUMNS)
    frame = build_model_frame(panel, anchors, static)
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    factor_names = [entry.name for entry in registry.entries if entry.name in frame.columns]
    residual = residualize_factors(frame, registry, factor_names=factor_names).residual_panel
    residual["date"] = pd.to_datetime(residual["date"], errors="coerce")
    sign_rows: list[dict[str, object]] = []
    curve_rows: list[dict[str, object]] = []
    for event in enabled:
        for entry in registry.entries:
            if entry.name not in residual:
                sign_rows.append(_empty_sign_row(entry, event, "factor_missing"))
                continue
            expected = _expected_for_entry(event, entry)
            sign_rows.append(_market_break_row(residual, entry, event, expected, params=params))
            curve_rows.extend(_event_curve_rows(residual, entry, event))
            sign_rows[-1].update(_did_for_event(residual, entry, event, params=params))
    sign_table = pd.DataFrame(sign_rows, columns=EVENT_SIGN_COLUMNS)
    curves = pd.DataFrame(curve_rows, columns=EVENT_CURVE_COLUMNS)
    return sign_table, curves


def ensure_event_calendar(path: Path) -> Path:
    existing = _read_calendar_payload(path)
    existing_events = existing.get("events", []) if isinstance(existing, dict) else []
    existing_by_id: dict[str, dict[str, Any]] = {}
    for item in existing_events:
        if not isinstance(item, dict):
            continue
        item_id = str(item.get("id") or item.get("name") or "")
        if item_id:
            existing_by_id[item_id] = _normalize_existing_calendar_item(dict(item), item_id)
    payload = {"events": list(existing_by_id.values())}
    for item in default_event_calendar()["events"]:
        if item["id"] not in existing_by_id:
            payload["events"].append(item)
    if not payload["events"]:
        payload = default_event_calendar()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def _normalize_existing_calendar_item(item: dict[str, Any], item_id: str) -> dict[str, Any]:
    treated_rule = str(item.get("treated_rule", ""))
    text = " ".join(str(item.get(key, "")) for key in ["id", "name", "description", "notes"])
    if "placeholder" in item_id.lower() or "placeholder" in text.lower() or treated_rule.startswith("phase_"):
        item.setdefault("id", item_id)
        item["enabled"] = False
        item["needs_manual"] = True
    return item


def default_event_calendar() -> dict[str, Any]:
    return {
        "events": [
            {
                "id": "lingjun_2024_02",
                "date": "2024-02-05",
                "window_start": "2024-02-05",
                "window_end": "2024-02-20",
                "type": "market_restriction",
                "description": "Lingjun restriction / quant crisis window.",
                "expected": {"active": "down", "passive": "neutral", "noise": "neutral"},
                "window_days": 20,
                "treated_rule": "pre_event_factor_p75",
                "enabled": True,
            },
            {
                "id": "short_selling_2024_07",
                "date": "2024-07-11",
                "type": "regulation",
                "description": "Securities lending / short-selling rule change.",
                "expected": {"active": "down", "passive": "neutral", "noise": "neutral"},
                "window_days": 20,
                "treated_rule": "pre_event_anchor_margin_short_p75",
                "enabled": True,
            },
            {
                "id": "market_2024_09",
                "date": "2024-09-24",
                "window_start": "2024-09-24",
                "window_end": "2024-10-08",
                "type": "retail_shock",
                "description": "9/24 market-wide retail/liquidity shock.",
                "expected": {"active": "neutral", "passive": "neutral", "noise": "up"},
                "window_days": 20,
                "treated_rule": "pre_event_factor_p75",
                "enabled": True,
            },
            {
                "id": "program_trading_2024_10",
                "date": "2024-10-08",
                "type": "regulation",
                "description": "Program trading management rule implementation.",
                "expected": {"active": "down", "passive": "neutral", "noise": "neutral"},
                "window_days": 20,
                "treated_rule": "pre_event_factor_p75",
                "enabled": True,
            },
            {
                "id": "rule_2025_07",
                "date": "2025-07-07",
                "type": "regulation",
                "description": "Program-trading detailed standards implementation.",
                "expected": {"active": "down", "passive": "neutral", "noise": "neutral"},
                "window_days": 20,
                "treated_rule": "pre_event_factor_p75",
                "enabled": True,
            },
            {
                "id": "index_rebalance_template",
                "date": "2024-06-14",
                "type": "index_rebalance",
                "description": "Template for CSI semiannual rebalance; update dates manually before enabling.",
                "expected": {"active": "neutral", "passive": "up", "noise": "neutral"},
                "window_days": 15,
                "treated_rule": "anchor_index_rebalance",
                "enabled": False,
                "needs_manual": True,
            },
        ]
    }


def load_event_calendar(path: Path, *, default_window_days: int = 20) -> list[EventSpec]:
    payload = _read_calendar_payload(path)
    events = payload.get("events", []) if isinstance(payload, dict) else []
    out = []
    for item in events:
        if not isinstance(item, dict):
            continue
        spec = EventSpec.from_mapping(item, default_window_days=default_window_days)
        if spec.id and spec.window_start and spec.window_end:
            out.append(spec)
    return out


def _market_break_row(frame: pd.DataFrame, entry: FactorEntry, event: EventSpec, expected: str, *, params: dict[str, Any] | None = None) -> dict[str, object]:
    base, window = _baseline_and_window(frame, event, params=params)
    if expected == "neutral":
        return _empty_sign_row(entry, event, "expected_neutral", expected=expected)
    if base.empty or window.empty:
        return _empty_sign_row(entry, event, "insufficient_event_window", expected=expected)
    daily = frame[["date", entry.name]].dropna().copy()
    daily[entry.name] = pd.to_numeric(daily[entry.name], errors="coerce")
    daily = daily.groupby("date", as_index=False)[entry.name].mean()
    base_vals = daily[daily["date"].isin(base["date"])][entry.name].dropna()
    event_vals = daily[daily["date"].isin(window["date"])][entry.name].dropna()
    min_days = int((params or {}).get("min_event_days", 1))
    if len(base_vals) < min_days or len(event_vals) < min_days:
        return _empty_sign_row(entry, event, "insufficient_event_window", expected=expected)
    effect = float(event_vals.mean() - base_vals.mean())
    t_stat = _welch_t(event_vals, base_vals)
    p_value = _normal_pvalue(t_stat)
    observed = _observed_direction(effect)
    return {
        "factor": entry.name,
        "event_id": event.id,
        "expected_direction": expected,
        "observed_direction": observed,
        "effect": effect,
        "t_stat": t_stat,
        "p_value": p_value,
        "sign_hit": _sign_hit(expected, observed),
        "n_obs": int(len(base_vals) + len(event_vals)),
        "reason": "",
        "did_coef": pd.NA,
        "did_t_stat": pd.NA,
        "did_n_obs": 0,
    }


def _did_for_event(frame: pd.DataFrame, entry: FactorEntry, event: EventSpec, *, params: dict[str, Any] | None = None) -> dict[str, object]:
    base, window = _baseline_and_window(frame, event, params=params)
    if base.empty or window.empty:
        return {"did_coef": pd.NA, "did_t_stat": pd.NA, "did_n_obs": 0}
    rule = event.treated_rule
    exposure = _pre_event_exposure(base, entry.name, rule)
    if exposure.empty or exposure["treated"].nunique() < 2:
        return {"did_coef": pd.NA, "did_t_stat": pd.NA, "did_n_obs": 0}
    sample = pd.concat([base.assign(_post=0), window.assign(_post=1)], ignore_index=True)
    sample = sample.merge(exposure[["code", "treated"]], on="code", how="inner")
    sample[entry.name] = pd.to_numeric(sample[entry.name], errors="coerce")
    sample = sample.dropna(subset=[entry.name])
    if sample.empty or sample["_post"].nunique() < 2 or sample["treated"].nunique() < 2:
        return {"did_coef": pd.NA, "did_t_stat": pd.NA, "did_n_obs": int(len(sample))}
    means = sample.groupby(["treated", "_post"])[entry.name].mean()
    try:
        did = float((means.loc[(1, 1)] - means.loc[(1, 0)]) - (means.loc[(0, 1)] - means.loc[(0, 0)]))
    except KeyError:
        return {"did_coef": pd.NA, "did_t_stat": pd.NA, "did_n_obs": int(len(sample))}
    sample = sample.copy()
    sample["_did_contrib"] = sample[entry.name] * np.where(sample["treated"].astype(int).eq(1), 1, -1) * np.where(sample["_post"].astype(int).eq(1), 1, -1)
    code_effect = sample.groupby("code")["_did_contrib"].mean()
    se = float(code_effect.std(ddof=1) / np.sqrt(len(code_effect))) if len(code_effect) > 1 else 0.0
    return {"did_coef": did, "did_t_stat": pd.NA if se <= 1e-12 else float(did / se), "did_n_obs": int(len(sample))}


def _event_curve_rows(frame: pd.DataFrame, entry: FactorEntry, event: EventSpec) -> list[dict[str, object]]:
    start = pd.Timestamp(event.date)
    if pd.isna(start):
        start = pd.Timestamp(event.window_start)
    days = int(event.window_days)
    trading_dates = _trading_dates(frame)
    if not _event_in_range(trading_dates, event):
        return [
            {
                "factor": entry.name,
                "event_id": event.id,
                "event_day": pd.NA,
                "group": "market",
                "mean_value": pd.NA,
                "n_obs": 0,
                "reason": "insufficient_event_window",
            }
        ]
    window_dates = _trading_window_dates(trading_dates, start, before=days, after=days)
    sample = frame[frame["date"].isin(window_dates)].copy()
    if sample.empty or entry.name not in sample:
        return [
            {
                "factor": entry.name,
                "event_id": event.id,
                "event_day": pd.NA,
                "group": "market",
                "mean_value": pd.NA,
                "n_obs": 0,
                "reason": "insufficient_event_window",
            }
        ]
    event_axis = {day: idx for idx, day in enumerate(window_dates)}
    center_idx = _event_index(window_dates, start)
    sample["_event_day"] = sample["date"].map(lambda day: event_axis[pd.Timestamp(day)] - center_idx)
    rows = []
    for event_day, part in sample.groupby("_event_day", sort=True):
        rows.append(
            {
                "factor": entry.name,
                "event_id": event.id,
                "event_day": int(event_day),
                "group": "market",
                "mean_value": float(pd.to_numeric(part[entry.name], errors="coerce").mean()),
                "n_obs": int(pd.to_numeric(part[entry.name], errors="coerce").notna().sum()),
                "reason": "",
            }
        )
    return rows


def _baseline_and_window(frame: pd.DataFrame, event: EventSpec, *, params: dict[str, Any] | None = None) -> tuple[pd.DataFrame, pd.DataFrame]:
    start = pd.Timestamp(event.window_start)
    end = pd.Timestamp(event.window_end)
    dates = _trading_dates(frame)
    if not _event_in_range(dates, event):
        return frame.iloc[0:0].copy(), frame.iloc[0:0].copy()
    start_idx = _event_index(dates, start)
    base_days = int(event.window_days) * 2
    base_dates = set(dates[max(0, start_idx - base_days) : start_idx])
    if end > start:
        window_dates = {day for day in dates if start <= day <= end}
    else:
        window_dates = set(dates[start_idx : min(len(dates), start_idx + int(event.window_days))])
    base = frame[frame["date"].isin(base_dates)]
    window = frame[frame["date"].isin(window_dates)]
    min_days = int((params or {}).get("min_event_days", 1))
    if base["date"].nunique() < min_days or window["date"].nunique() < min_days:
        return frame.iloc[0:0].copy(), frame.iloc[0:0].copy()
    return base, window


def _event_in_range(dates: list[pd.Timestamp], event: EventSpec) -> bool:
    if not dates:
        return False
    start = pd.Timestamp(event.window_start or event.date).normalize()
    end = pd.Timestamp(event.window_end or event.date or event.window_start).normalize()
    if pd.isna(start) or pd.isna(end):
        return False
    if end < start:
        start, end = end, start
    return not (end < dates[0] or start > dates[-1])


def _trading_dates(frame: pd.DataFrame) -> list[pd.Timestamp]:
    values = pd.to_datetime(frame.get("date", pd.Series(dtype="datetime64[ns]")), errors="coerce").dropna()
    return sorted(pd.Timestamp(day).normalize() for day in values.drop_duplicates())


def _event_index(dates: list[pd.Timestamp], event_date: pd.Timestamp) -> int:
    if not dates:
        return 0
    event_date = pd.Timestamp(event_date).normalize()
    for idx, day in enumerate(dates):
        if day >= event_date:
            return idx
    return len(dates) - 1


def _trading_window_dates(dates: list[pd.Timestamp], event_date: pd.Timestamp, *, before: int, after: int) -> list[pd.Timestamp]:
    if not dates:
        return []
    center = _event_index(dates, event_date)
    left = max(0, center - int(before))
    right = min(len(dates), center + int(after) + 1)
    return dates[left:right]


def _pre_event_exposure(base: pd.DataFrame, factor: str, rule: str) -> pd.DataFrame:
    if base.empty:
        return pd.DataFrame(columns=["code", "treated"])
    if rule == "pre_event_anchor_margin_short_p75" and "margin_short_ratio" in base:
        metric = "margin_short_ratio"
    else:
        metric = factor
    if metric not in base:
        return pd.DataFrame(columns=["code", "treated"])
    exposure = base.groupby("code", as_index=False)[metric].mean()
    values = pd.to_numeric(exposure[metric], errors="coerce")
    if values.notna().sum() < 2:
        return pd.DataFrame(columns=["code", "treated"])
    cutoff_hi = values.quantile(0.75)
    cutoff_lo = values.quantile(0.25)
    exposure["treated"] = pd.NA
    exposure.loc[values.ge(cutoff_hi), "treated"] = 1
    exposure.loc[values.le(cutoff_lo), "treated"] = 0
    return exposure.dropna(subset=["treated"]).assign(treated=lambda x: x["treated"].astype(int))


def _expected_for_entry(event: EventSpec, entry: FactorEntry) -> str:
    if entry.claimed_class in event.expected:
        return event.expected[entry.claimed_class]
    if entry.claimed_class == "generic":
        values = {v for v in event.expected.values() if v != "neutral"}
        return values.pop() if len(values) == 1 else "neutral"
    return "neutral"


def _empty_sign_row(entry: FactorEntry, event: EventSpec, reason: str, *, expected: str | None = None) -> dict[str, object]:
    return {
        "factor": entry.name,
        "event_id": event.id,
        "expected_direction": expected if expected is not None else _expected_for_entry(event, entry),
        "observed_direction": pd.NA,
        "effect": pd.NA,
        "t_stat": pd.NA,
        "p_value": pd.NA,
        "sign_hit": pd.NA,
        "n_obs": 0,
        "reason": reason,
        "did_coef": pd.NA,
        "did_t_stat": pd.NA,
        "did_n_obs": 0,
    }


def _load_panel(output_root: Path) -> pd.DataFrame:
    wide = panel_day_wide_path(output_root)
    deep = panel_day_path(output_root)
    if wide.exists():
        return pd.read_parquet(wide)
    if deep.exists():
        return pd.read_parquet(deep)
    return pd.DataFrame(columns=["code", "date"])


def _load_scorecard_or_empty(output_root: Path, registry: Registry) -> pd.DataFrame:
    path = scorecard_v2_path(output_root)
    return pd.read_parquet(path) if path.exists() else empty_scorecard(registry)


def _load_evalv2_params() -> dict[str, Any]:
    path = evalv2_config_path()
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}


def _read_calendar_payload(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _normalize_expected_direction(value: object) -> str:
    text = str(value).strip().lower()
    if text in {"down", "decrease", "negative", "↓"}:
        return "down"
    if text in {"up", "increase", "positive", "↑"}:
        return "up"
    if text in {"neutral", "flat", "none", "down_or_flat", "up_or_flat"}:
        return "neutral"
    return text if text in {"up", "down", "neutral"} else "neutral"


def _observed_direction(effect: float) -> str:
    if pd.isna(effect) or abs(float(effect)) <= 1e-12:
        return "neutral"
    return "up" if float(effect) > 0 else "down"


def _sign_hit(expected: str, observed: str) -> object:
    if expected == "neutral":
        return pd.NA
    return bool(expected == observed)


def _welch_t(x: pd.Series, y: pd.Series) -> object:
    x = pd.to_numeric(x, errors="coerce").dropna()
    y = pd.to_numeric(y, errors="coerce").dropna()
    if x.empty or y.empty:
        return pd.NA
    vx = float(x.var(ddof=1)) if len(x) > 1 else 0.0
    vy = float(y.var(ddof=1)) if len(y) > 1 else 0.0
    se = np.sqrt(vx / max(len(x), 1) + vy / max(len(y), 1))
    return pd.NA if se <= 1e-12 else float((x.mean() - y.mean()) / se)


def _normal_pvalue(t_stat: object) -> object:
    if pd.isna(t_stat):
        return pd.NA
    # Normal approximation keeps this dependency-free for small smoke tests.
    import math

    return float(math.erfc(abs(float(t_stat)) / math.sqrt(2.0)))


def _norm_date(value: object) -> str:
    parsed = pd.to_datetime(value, errors="coerce")
    return "" if pd.isna(parsed) else parsed.strftime("%Y-%m-%d")
