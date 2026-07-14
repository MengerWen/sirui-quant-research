from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import numpy as np
import pandas as pd

from .registry import Registry


ANCHOR_COLUMNS = ["anchor_noise", "anchor_passive", "anchor_active"]
REQUIRED_BASE_CONTROL_COLUMNS = [
    "_log_market_amount",
    "_log_market_cap",
    "market_turnover",
    "market_intraday_vol",
    "_log_market_close",
]
SUPPLEMENTAL_BASE_CONTROL_COLUMNS = [
    "_log_trade_count",
    "_log_avg_order_size",
    "lite__daily_net_traded_ratio",
    "lite__closure_ratio",
    "lite__round_lot_share",
    "is_st",
    "is_hs300",
    "is_zz500",
    "is_zz1000",
    "is_margin_target",
    "_list_age_days",
]
BASE_CONTROL_COLUMNS = REQUIRED_BASE_CONTROL_COLUMNS + SUPPLEMENTAL_BASE_CONTROL_COLUMNS
STRICT_EXTRA_COLUMNS = ["_log_message_count"]
SUPPLEMENTAL_STRICT_EXTRA_COLUMNS = ["_log_event_count", "_log_order_count"]


@dataclass(frozen=True)
class ResidualizationResult:
    residual_panel: pd.DataFrame
    stats: pd.DataFrame
    controls_missing: tuple[str, ...]


def build_model_frame(panel: pd.DataFrame, anchors: pd.DataFrame, static: pd.DataFrame | None = None) -> pd.DataFrame:
    out = panel.copy()
    out["code"] = out["code"].astype(str).str.zfill(6)
    out["date"] = pd.to_datetime(out["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    if not anchors.empty:
        anchor_cols = [
            c
            for c in anchors.columns
            if c == "code"
            or c == "date"
            or c.startswith("anchor_")
            or c
            in {
                "lhb_any",
                "lhb_quant_seat",
                "lhb_hot_money",
                "yaogu_flag",
                "margin_short_ratio",
                "margin_buy_ratio",
                "market_amount",
                "market_close",
                "market_turnover",
                "market_intraday_vol",
                "market_cap",
            }
        ]
        right = anchors[anchor_cols].copy()
        right["code"] = right["code"].astype(str).str.zfill(6)
        right["date"] = pd.to_datetime(right["date"], errors="coerce").dt.strftime("%Y-%m-%d")
        out = out.merge(right.drop_duplicates(["code", "date"]), on=["code", "date"], how="left")
    if static is not None and not static.empty:
        static_cols = [c for c in static.columns if c in {"code", "is_hs300", "is_zz500", "is_zz1000", "is_margin_target", "is_st", "list_date"}]
        right = static[static_cols].copy()
        right["code"] = right["code"].astype(str).str.zfill(6)
        out = out.merge(right.drop_duplicates("code"), on="code", how="left")
    for col in ANCHOR_COLUMNS:
        out[col] = _numeric_column(out, col, default=0).fillna(0).astype(int)
    for col in ["is_hs300", "is_zz500", "is_zz1000", "is_margin_target", "is_st"]:
        out[col] = _numeric_column(out, col, default=0).fillna(0).astype(float)
    out["_any_anchor"] = out[ANCHOR_COLUMNS].sum(axis=1).gt(0).astype(int)
    out = _add_derived_controls(out)
    return out


def residualize_factors(frame: pd.DataFrame, registry: Registry, *, factor_names: Iterable[str] | None = None) -> ResidualizationResult:
    names = list(factor_names) if factor_names is not None else registry.factor_names()
    residual = frame.copy()
    stats_rows = []
    expected_controls = set(BASE_CONTROL_COLUMNS + STRICT_EXTRA_COLUMNS + SUPPLEMENTAL_STRICT_EXTRA_COLUMNS)
    for col in expected_controls:
        if col not in residual:
            residual[col] = pd.NA
    required_controls = set(REQUIRED_BASE_CONTROL_COLUMNS + STRICT_EXTRA_COLUMNS)
    controls_missing = tuple(sorted(col for col in required_controls if not pd.to_numeric(residual[col], errors="coerce").notna().any()))
    for name in names:
        if name not in residual:
            continue
        y = pd.to_numeric(residual[name], errors="coerce")
        base = _fit_residual(y, residual, BASE_CONTROL_COLUMNS)
        strict = _fit_residual(y, residual, BASE_CONTROL_COLUMNS + STRICT_EXTRA_COLUMNS + SUPPLEMENTAL_STRICT_EXTRA_COLUMNS)
        residual[name] = base["residual"]
        stats_rows.append(
            {
                "name": name,
                "r2_controls_base": base["r2"],
                "r2_controls_strict": strict["r2"],
                "controls_used_base": ",".join(base["controls"]),
                "controls_used_strict": ",".join(strict["controls"]),
                "controls_missing": ",".join(controls_missing),
            }
        )
    return ResidualizationResult(
        residual_panel=residual,
        stats=pd.DataFrame(stats_rows),
        controls_missing=controls_missing,
    )


def match_controls(anchor_positive_rows: pd.DataFrame, candidates: pd.DataFrame, *, k: int = 5, liquidity_col: str = "_liquidity_value") -> pd.DataFrame:
    if anchor_positive_rows.empty or candidates.empty:
        return pd.DataFrame(columns=["treated_index", "control_index", "match_rank"])
    cand = candidates.copy()
    cand = cand[cand[ANCHOR_COLUMNS].fillna(0).sum(axis=1).eq(0)].copy()
    if cand.empty:
        return pd.DataFrame(columns=["treated_index", "control_index", "match_rank"])
    cand["_liq_q"] = _date_liquidity_quintile(cand, liquidity_col)
    treated = anchor_positive_rows.copy()
    treated["_liq_q"] = _date_liquidity_quintile(pd.concat([treated, cand], axis=0), liquidity_col).loc[treated.index]
    rows = []
    for idx, row in treated.sort_values(["date", "code"]).iterrows():
        same_day = cand[cand["date"].astype(str).eq(str(row["date"]))].copy()
        if same_day.empty:
            continue
        same_q = same_day[same_day["_liq_q"].eq(row["_liq_q"])]
        pool = same_q if not same_q.empty else same_day
        target = float(pd.to_numeric(pd.Series([row.get(liquidity_col, 0.0)]), errors="coerce").fillna(0.0).iloc[0])
        pool = pool.assign(_dist=(pd.to_numeric(pool[liquidity_col], errors="coerce").fillna(0.0) - target).abs())
        pool = pool.sort_values(["_dist", "code", "date"], kind="mergesort").head(k)
        for rank, control_idx in enumerate(pool.index, start=1):
            rows.append({"treated_index": idx, "control_index": control_idx, "match_rank": rank})
    return pd.DataFrame(rows, columns=["treated_index", "control_index", "match_rank"])


def _add_derived_controls(frame: pd.DataFrame) -> pd.DataFrame:
    out = frame.copy()
    out["_log_message_count"] = _log1p(out.get("lite__message_count"))
    out["_log_event_count"] = _log1p(out.get("lite__event_count"))
    out["_log_order_count"] = _log1p(out.get("lite__order_count"))
    out["_log_trade_count"] = _log1p(out.get("lite__trade_count"))
    out["_log_avg_order_size"] = _log1p(out.get("lite__avg_order_size"))
    out["_log_market_amount"] = _log1p(out.get("market_amount"))
    out["_log_market_cap"] = _log1p(out.get("market_cap"))
    out["_log_market_close"] = _log1p(out.get("market_close"))
    for col in ["market_turnover", "market_intraday_vol"]:
        if col not in out:
            out[col] = pd.NA
        else:
            out[col] = pd.to_numeric(out[col], errors="coerce")
    out["_liquidity_value"] = out["_log_market_amount"].where(out["_log_market_amount"].notna(), out["_log_message_count"])
    if "list_date" in out:
        list_date = pd.to_datetime(out["list_date"], errors="coerce")
        date = pd.to_datetime(out["date"], errors="coerce")
        out["_list_age_days"] = (date - list_date).dt.days.clip(lower=0)
    else:
        out["_list_age_days"] = pd.NA
    return out


def _fit_residual(y: pd.Series, frame: pd.DataFrame, controls: list[str]) -> dict[str, object]:
    y = pd.to_numeric(y, errors="coerce")
    available = [col for col in controls if col in frame and pd.to_numeric(frame[col], errors="coerce").notna().any()]
    design = pd.DataFrame(index=frame.index)
    for col in available:
        design[col] = pd.to_numeric(frame[col], errors="coerce")
    design = _maybe_add_fixed_effects(design, frame)
    valid = y.notna()
    if design.empty or valid.sum() < 3:
        return {"residual": y - y.mean(skipna=True), "r2": 0.0, "controls": []}
    x = design.loc[valid].copy()
    x = x.fillna(x.median(numeric_only=True)).fillna(0.0)
    x = _drop_constant_columns(x)
    if x.empty or len(x) <= x.shape[1] + 2:
        return {"residual": y - y.mean(skipna=True), "r2": 0.0, "controls": []}
    x.insert(0, "_intercept", 1.0)
    beta, *_ = np.linalg.lstsq(x.to_numpy(dtype=float), y.loc[valid].to_numpy(dtype=float), rcond=None)
    fitted_valid = pd.Series(x.to_numpy(dtype=float) @ beta, index=x.index)
    fitted = pd.Series(np.nan, index=frame.index, dtype=float)
    fitted.loc[valid] = fitted_valid
    resid = y - fitted
    total = float(((y.loc[valid] - y.loc[valid].mean()) ** 2).sum())
    rss = float((resid.loc[valid] ** 2).sum())
    r2 = 0.0 if total <= 0 else max(0.0, min(1.0, 1.0 - rss / total))
    return {"residual": resid, "r2": float(r2), "controls": [col for col in x.columns if col != "_intercept"]}


def _maybe_add_fixed_effects(design: pd.DataFrame, frame: pd.DataFrame) -> pd.DataFrame:
    out = design.copy()
    for col, prefix in [("date", "date")]:
        if col not in frame:
            continue
        dummies = pd.get_dummies(frame[col].astype(str), prefix=prefix, drop_first=True, dtype=float)
        if len(out) > out.shape[1] + dummies.shape[1] + 5:
            out = pd.concat([out, dummies], axis=1)
    if "code" in frame and "date" in frame:
        dates_per_code = frame.groupby("code")["date"].nunique()
        if len(dates_per_code) and int(dates_per_code.min()) >= 5:
            dummies = pd.get_dummies(frame["code"].astype(str), prefix="code", drop_first=True, dtype=float)
            if len(out) > out.shape[1] + dummies.shape[1] + 5:
                out = pd.concat([out, dummies], axis=1)
    return out


def _drop_constant_columns(frame: pd.DataFrame) -> pd.DataFrame:
    keep = [col for col in frame.columns if pd.to_numeric(frame[col], errors="coerce").nunique(dropna=True) > 1]
    return frame[keep]


def _date_liquidity_quintile(frame: pd.DataFrame, liquidity_col: str) -> pd.Series:
    values = pd.to_numeric(frame.get(liquidity_col, 0.0), errors="coerce").fillna(0.0)
    out = pd.Series(0, index=frame.index, dtype=int)
    for _, idx in frame.groupby("date", sort=False).groups.items():
        part = values.loc[idx]
        if part.nunique(dropna=True) < 2:
            out.loc[idx] = 0
        else:
            out.loc[idx] = pd.qcut(part.rank(method="first"), q=min(5, len(part)), labels=False, duplicates="drop").astype(int)
    return out


def _log1p(values: object) -> pd.Series:
    return np.log1p(pd.to_numeric(values, errors="coerce").clip(lower=0.0)) if values is not None else pd.Series(dtype=float)


def _numeric_column(frame: pd.DataFrame, col: str, *, default: float = 0.0) -> pd.Series:
    if col in frame:
        return pd.to_numeric(frame[col], errors="coerce")
    return pd.Series(default, index=frame.index, dtype=float)
