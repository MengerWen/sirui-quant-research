from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
import warnings

import numpy as np
import pandas as pd
import yaml

from ..evalx.incremental import redundancy_matrix, residual_discrimination
from ..evalx.stability import rank_autocorrelation
from ..paths import anchor_stock_day_path, evalv2_config_path, evalv2_path, factor_registry_path, panel_day_path, panel_day_wide_path
from ..report import write_parquet
from .registry import Registry


RELIABILITY_COLUMNS = [
    "name",
    "stability_spearman",
    "redundancy_mean",
    "incremental_anchor_beta",
    "incremental_label_corr",
    "reliability_reason",
]


@dataclass(frozen=True)
class ReliabilityResult:
    table: pd.DataFrame
    output_path: Path


def run_reliability(cfg: Any, *, factor_names: list[str] | None = None) -> ReliabilityResult:
    registry = Registry.load(factor_registry_path())
    params = _load_evalv2_params()
    panel = _load_panel(cfg.output_root)
    anchors = pd.read_parquet(anchor_stock_day_path(cfg.output_root)) if anchor_stock_day_path(cfg.output_root).exists() else pd.DataFrame()
    lags = [int(x) for x in cfg.raw.get("eval", {}).get("stability", {}).get("lags_days", [1])]
    table = build_reliability_table(panel, anchors, registry, lags_days=lags, factor_names=factor_names, params=params)
    out = write_parquet(table, evalv2_path(cfg.output_root, "reliability_l4.parquet"))
    return ReliabilityResult(table=table, output_path=out)


def build_reliability_table(
    panel: pd.DataFrame,
    anchors: pd.DataFrame,
    registry: Registry,
    *,
    lags_days: list[int],
    factor_names: list[str] | None = None,
    params: dict[str, Any] | None = None,
) -> pd.DataFrame:
    params = params or {}
    names = factor_names or registry.factor_names()
    frame = _prepare_panel(panel, anchors)
    factor_cols = [name for name in names if name in frame.columns]
    all_registered_cols = [entry.name for entry in registry.entries if entry.name in frame.columns]
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="An input array is constant.*")
        stability = rank_autocorrelation(frame, all_registered_cols, lags_days=lags_days)
        redundancy = redundancy_matrix(frame, all_registered_cols)
    discrimination = residual_discrimination(frame, all_registered_cols)
    rows = []
    for name in names:
        if name not in frame.columns:
            rows.append(_empty_row(name, "factor_missing"))
            continue
        entry = registry.get(name)
        rows.append(
            {
                "name": name,
                "stability_spearman": _mean_stability(stability, name),
                "redundancy_mean": _mean_redundancy(redundancy, name),
                "incremental_anchor_beta": _incremental_anchor_beta(frame, registry, entry.name, params=params),
                "incremental_label_corr": _incremental_label_corr(discrimination, name),
                "reliability_reason": "",
            }
        )
    out = pd.DataFrame(rows, columns=RELIABILITY_COLUMNS)
    return out


def _prepare_panel(panel: pd.DataFrame, anchors: pd.DataFrame) -> pd.DataFrame:
    frame = panel.copy()
    if frame.empty:
        return pd.DataFrame(columns=["code", "date"])
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce").dt.strftime("%Y-%m-%d")
    if not anchors.empty:
        anchor_cols = [c for c in anchors.columns if c in {"code", "date", "anchor_noise", "anchor_passive", "anchor_active"}]
        right = anchors[anchor_cols].copy()
        right["code"] = right["code"].astype(str).str.zfill(6)
        right["date"] = pd.to_datetime(right["date"], errors="coerce").dt.strftime("%Y-%m-%d")
        frame = frame.merge(right.drop_duplicates(["code", "date"]), on=["code", "date"], how="left")
    for col in ["anchor_noise", "anchor_passive", "anchor_active"]:
        frame[col] = pd.to_numeric(frame.get(col, 0), errors="coerce").fillna(0.0)
    frame["_any_anchor"] = frame[["anchor_noise", "anchor_passive", "anchor_active"]].sum(axis=1).gt(0).astype(float)
    return frame


def _mean_stability(stability: pd.DataFrame, name: str) -> object:
    if stability.empty:
        return pd.NA
    vals = pd.to_numeric(stability.loc[stability["method"].eq(name), "stability_spearman"], errors="coerce").dropna()
    return float(vals.mean()) if not vals.empty else pd.NA


def _mean_redundancy(redundancy: pd.DataFrame, name: str) -> object:
    if redundancy.empty:
        return pd.NA
    part = redundancy[redundancy["method"].eq(name) & ~redundancy["against"].eq(name)]
    vals = pd.to_numeric(part["redundancy_abs_spearman"], errors="coerce").dropna()
    return float(vals.mean()) if not vals.empty else pd.NA


def _incremental_label_corr(discrimination: pd.DataFrame, name: str) -> object:
    if discrimination.empty or "incremental_label_corr" not in discrimination:
        return pd.NA
    vals = pd.to_numeric(discrimination.loc[discrimination["method"].eq(name), "incremental_label_corr"], errors="coerce").dropna()
    return float(vals.iloc[0]) if not vals.empty else pd.NA


def _incremental_anchor_beta(frame: pd.DataFrame, registry: Registry, name: str, *, params: dict[str, Any]) -> object:
    entry = registry.get(name)
    target_col = f"anchor_{entry.claimed_class}" if entry.claimed_class in {"noise", "passive", "active"} else "_any_anchor"
    if target_col not in frame or name not in frame:
        return pd.NA
    y = pd.to_numeric(frame[target_col], errors="coerce")
    x = pd.to_numeric(frame[name], errors="coerce")
    peers = [
        other.name
        for other in registry.entries
        if other.name != name and other.claimed_class == entry.claimed_class and other.name in frame.columns
    ]
    design = pd.DataFrame({"_factor": x})
    for peer in peers:
        design[peer] = pd.to_numeric(frame[peer], errors="coerce")
    valid = y.notna() & design.notna().any(axis=1)
    y = y.loc[valid]
    design = design.loc[valid].fillna(design.median(numeric_only=True)).fillna(0.0)
    if len(design) < 5 or y.nunique(dropna=True) < 2 or design["_factor"].nunique(dropna=True) < 2:
        return pd.NA
    design = _standardize(design)
    design.insert(0, "_intercept", 1.0)
    beta, *_ = np.linalg.lstsq(design.to_numpy(dtype=float), y.to_numpy(dtype=float), rcond=None)
    return float(beta[list(design.columns).index("_factor")])


def _standardize(frame: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame(index=frame.index)
    for col in frame.columns:
        values = pd.to_numeric(frame[col], errors="coerce").fillna(0.0)
        sd = float(values.std(ddof=0))
        out[col] = 0.0 if sd <= 1e-12 else (values - float(values.mean())) / sd
    return out


def _empty_row(name: str, reason: str) -> dict[str, object]:
    return {
        "name": name,
        "stability_spearman": pd.NA,
        "redundancy_mean": pd.NA,
        "incremental_anchor_beta": pd.NA,
        "incremental_label_corr": pd.NA,
        "reliability_reason": reason,
    }


def _load_panel(output_root: Path) -> pd.DataFrame:
    deep = panel_day_path(output_root)
    wide = panel_day_wide_path(output_root)
    if deep.exists():
        return pd.read_parquet(deep)
    if wide.exists():
        return pd.read_parquet(wide)
    return pd.DataFrame(columns=["code", "date"])


def _load_evalv2_params() -> dict[str, Any]:
    path = evalv2_config_path()
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
