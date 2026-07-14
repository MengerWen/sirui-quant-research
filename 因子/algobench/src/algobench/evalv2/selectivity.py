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
    evalv2_config_path,
    evalv2_path,
    factor_registry_path,
    panel_day_path,
    panel_day_wide_path,
    scorecard_v2_path,
)
from ..report import write_parquet
from .contamination import contamination_table
from .registry import Registry
from .report import fill_scorecard_contamination, update_scorecard_l0_l1
from .residualize import ANCHOR_COLUMNS, build_model_frame, match_controls, residualize_factors


ANCHOR_CLASSES = ("noise", "passive", "active")


@dataclass(frozen=True)
class SelectivityResult:
    matrix: pd.DataFrame
    scorecard: pd.DataFrame
    contamination: pd.DataFrame
    output_path: Path
    figure_path: Path
    scorecard_path: Path


def run_selectivity(cfg: Any) -> SelectivityResult:
    registry = Registry.load(factor_registry_path())
    params = _load_evalv2_params()
    panel = _load_panel(cfg.output_root)
    anchors = pd.read_parquet(anchor_stock_day_path(cfg.output_root)) if anchor_stock_day_path(cfg.output_root).exists() else pd.DataFrame()
    static = pd.read_parquet(anchor_stock_static_path(cfg.output_root)) if anchor_stock_static_path(cfg.output_root).exists() else pd.DataFrame()
    matrix, scorecard = build_selectivity_matrix(panel, anchors, static, registry, params=params)
    contamination = contamination_table(panel, registry, params=params)
    scorecard = fill_scorecard_contamination(scorecard, contamination)
    out_path = write_parquet(matrix, evalv2_path(cfg.output_root, "selectivity_matrix.parquet"))
    fig_path = evalv2_path(cfg.output_root, "selectivity_matrix.png")
    plot_selectivity_heatmap(matrix, fig_path)
    scorecard_path = write_parquet(scorecard, scorecard_v2_path(cfg.output_root))
    write_parquet(contamination, evalv2_path(cfg.output_root, "contamination_0924.parquet"))
    return SelectivityResult(matrix=matrix, scorecard=scorecard, contamination=contamination, output_path=out_path, figure_path=fig_path, scorecard_path=scorecard_path)


def build_selectivity_matrix(
    panel: pd.DataFrame,
    anchors: pd.DataFrame,
    static: pd.DataFrame,
    registry: Registry,
    *,
    params: dict[str, Any] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    params = params or {}
    frame = build_model_frame(panel, anchors, static)
    factor_names = [entry.name for entry in registry.entries if entry.name in frame.columns]
    residualized = residualize_factors(frame, registry, factor_names=factor_names)
    rows = []
    rng = np.random.default_rng(int(params.get("bootstrap_seed", 20260709)))
    for entry in registry.entries:
        if entry.name not in frame.columns:
            for anchor_class in ANCHOR_CLASSES:
                rows.append(
                    {
                        "name": entry.name,
                        "claimed_class": entry.claimed_class,
                        "anchor_class": anchor_class,
                        **_empty_effect("factor_missing_from_wide_panel"),
                        "r2_controls_base": pd.NA,
                        "r2_controls_strict": pd.NA,
                        "controls_missing": "",
                        "lhb_within_d": pd.NA,
                        "forbidden_zone_d": pd.NA,
                        "selectivity": pd.NA,
                        "class_verdict": "deep_only_pending",
                        "actual_class": "",
                        "liquidity_variant_flag": False,
                        "residual_retention_factor": pd.NA,
                    }
                )
            continue
        factor_rows = []
        for anchor_class in ANCHOR_CLASSES:
            effect = _anchor_effect(
                frame,
                residualized.residual_panel,
                entry.name,
                anchor_class,
                k=int(params.get("match_k", 5)),
                bootstrap_n=int(params.get("bootstrap_n", 1000)),
                rng=rng,
            )
            factor_rows.append(effect)
            rows.append(
                {
                    "name": entry.name,
                    "claimed_class": entry.claimed_class,
                    "anchor_class": anchor_class,
                    **effect,
                    "r2_controls_base": _stat_value(residualized.stats, entry.name, "r2_controls_base"),
                    "r2_controls_strict": _stat_value(residualized.stats, entry.name, "r2_controls_strict"),
                    "controls_missing": _stat_text(residualized.stats, entry.name, "controls_missing"),
                    "lhb_within_d": _lhb_within_d(residualized.residual_panel, entry.name),
                    "forbidden_zone_d": _forbidden_zone_d(residualized.residual_panel, entry.name),
                }
            )
        _attach_factor_verdict(rows, entry.name, entry.claimed_class, factor_rows, residualized.stats, params)
    matrix = pd.DataFrame(rows)
    if matrix.empty:
        matrix = pd.DataFrame(columns=["name", "claimed_class", "anchor_class", "d", "d_raw", "auc", "class_verdict"])
    matrix = _attach_fdr(matrix, alpha=float(params.get("fdr_alpha", 0.10)))
    scorecard = update_scorecard_l0_l1(registry, matrix)
    return matrix, scorecard


def plot_selectivity_heatmap(matrix: pd.DataFrame, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import matplotlib.pyplot as plt
    except Exception:
        path.write_bytes(b"")
        return path
    pivot = matrix.pivot_table(index="name", columns="anchor_class", values="d", aggfunc="mean")
    pivot = pivot.reindex(columns=list(ANCHOR_CLASSES))
    if pivot.empty:
        pivot = pd.DataFrame([[0.0, 0.0, 0.0]], index=["no_data"], columns=list(ANCHOR_CLASSES))
    values = pivot.astype(float).fillna(0.0)
    height = max(3.0, 0.28 * len(values) + 1.5)
    fig, ax = plt.subplots(figsize=(7, height))
    vmax = max(1.0, float(np.nanmax(np.abs(values.to_numpy()))))
    image = ax.imshow(values.to_numpy(), aspect="auto", cmap="coolwarm", vmin=-vmax, vmax=vmax)
    ax.set_xticks(range(len(values.columns)), labels=values.columns)
    ax.set_yticks(range(len(values.index)), labels=values.index)
    ax.set_title("L1 Selectivity Matrix (Residualized d)")
    for i in range(values.shape[0]):
        for j in range(values.shape[1]):
            ax.text(j, i, f"{values.iloc[i, j]:.2f}", ha="center", va="center", fontsize=7)
    fig.colorbar(image, ax=ax, shrink=0.7)
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)
    return path


def _anchor_effect(
    raw: pd.DataFrame,
    residual: pd.DataFrame,
    factor: str,
    anchor_class: str,
    *,
    k: int,
    bootstrap_n: int,
    rng: np.random.Generator,
) -> dict[str, object]:
    anchor_col = f"anchor_{anchor_class}"
    positives = raw[raw[anchor_col].fillna(0).astype(int).eq(1)]
    candidates = raw[raw[anchor_col].fillna(0).astype(int).eq(0)]
    if positives.empty:
        return _empty_effect("missing_anchor_positive")
    matches = match_controls(positives, candidates, k=k)
    if matches.empty:
        return _empty_effect("missing_matched_controls")
    treat_idx = matches["treated_index"].to_numpy()
    ctrl_idx = matches["control_index"].to_numpy()
    x_resid = pd.to_numeric(residual.loc[treat_idx, factor], errors="coerce")
    y_resid = pd.to_numeric(residual.loc[ctrl_idx, factor], errors="coerce")
    x_raw = pd.to_numeric(raw.loc[treat_idx, factor], errors="coerce")
    y_raw = pd.to_numeric(raw.loc[ctrl_idx, factor], errors="coerce")
    x_code = raw.loc[treat_idx, "code"].astype(str)
    y_code = raw.loc[ctrl_idx, "code"].astype(str)
    d = _cohens_d(x_resid, y_resid)
    d_raw = _cohens_d(x_raw, y_raw)
    ci_low, ci_high = _bootstrap_ci(x_resid, y_resid, x_code, y_code, bootstrap_n=bootstrap_n, rng=rng)
    return {
        "n_anchor": int(positives[["code", "date"]].drop_duplicates().shape[0]),
        "n_matched": int(len(matches)),
        "n_treated_clusters": int(x_code.nunique()),
        "n_control_clusters": int(y_code.nunique()),
        "d": d,
        "d_raw": d_raw,
        "d_ci_low": ci_low,
        "d_ci_high": ci_high,
        "p_value": _effect_pvalue(x_resid, y_resid),
        "auc": _auc(x_resid, y_resid),
        "raw_auc": _auc(x_raw, y_raw),
        "residual_retention": _safe_abs_ratio(d, d_raw),
        "reason": "",
    }


def _lhb_within_d(frame: pd.DataFrame, factor: str) -> object:
    if factor not in frame or not {"lhb_any", "lhb_quant_seat"}.issubset(frame.columns):
        return pd.NA
    lhb = frame[frame["lhb_any"].fillna(0).astype(int).eq(1)]
    if lhb.empty:
        return pd.NA
    quant = lhb[lhb["lhb_quant_seat"].fillna(0).astype(int).eq(1)]
    other = lhb[lhb["lhb_quant_seat"].fillna(0).astype(int).eq(0)]
    if quant.empty or other.empty:
        return pd.NA
    return _cohens_d(quant[factor], other[factor])


def _forbidden_zone_d(frame: pd.DataFrame, factor: str) -> object:
    if factor not in frame:
        return pd.NA
    forbidden = pd.Series(False, index=frame.index)
    if "is_st" in frame:
        forbidden |= frame["is_st"].fillna(0).astype(int).eq(1)
    if "_list_age_days" in frame:
        forbidden |= pd.to_numeric(frame["_list_age_days"], errors="coerce").lt(60).fillna(False)
    if "is_margin_target" in frame and "_liquidity_value" in frame:
        liquidity = pd.to_numeric(frame["_liquidity_value"], errors="coerce")
        low_liq = liquidity.le(liquidity.quantile(0.20)) if liquidity.notna().any() else False
        forbidden |= frame["is_margin_target"].fillna(0).astype(int).eq(0) & low_liq
    if not forbidden.any() or forbidden.all():
        return pd.NA
    return _cohens_d(frame.loc[forbidden, factor], frame.loc[~forbidden, factor])


def _attach_factor_verdict(rows: list[dict[str, object]], factor: str, claimed_class: str, effects: list[dict[str, object]], stats: pd.DataFrame, params: dict[str, Any]) -> None:
    by_class = dict(zip(ANCHOR_CLASSES, effects))
    dvals = {cls: by_class[cls].get("d", pd.NA) for cls in ANCHOR_CLASSES}
    significant = {cls: _significant(by_class[cls]) for cls in ANCHOR_CLASSES}
    r2_strict = _stat_value(stats, factor, "r2_controls_strict")
    max_abs_d = max([abs(float(v)) for v in dvals.values() if pd.notna(v)] or [0.0])
    residual_retention = max([float(by_class[cls].get("residual_retention", 0.0)) for cls in ANCHOR_CLASSES if pd.notna(by_class[cls].get("residual_retention", pd.NA))] or [0.0])
    if pd.notna(r2_strict) and float(r2_strict) > 0.8 and max_abs_d < 0.35:
        verdict = "liquidity_variant"
        selectivity = pd.NA
        actual_class = ""
    elif claimed_class in ANCHOR_CLASSES:
        claimed_d = float(dvals[claimed_class]) if pd.notna(dvals[claimed_class]) else np.nan
        others = [abs(float(v)) for cls, v in dvals.items() if cls != claimed_class and pd.notna(v)]
        selectivity = claimed_d / max(max(others) if others else 0.0, 1e-9) if np.isfinite(claimed_d) else pd.NA
        strongest = _strongest_class(dvals)
        actual_class = strongest or ""
        if pd.isna(selectivity) or not significant.get(claimed_class, False):
            verdict = "misattributed" if strongest and significant.get(strongest, False) else "no_anchor_signal"
        elif float(selectivity) >= float(params.get("selectivity_specific", 2.0)):
            verdict = "class_specific"
        elif float(selectivity) >= float(params.get("selectivity_leaning", 1.2)):
            verdict = "class_leaning"
        else:
            verdict = "generic_algo_activity" if sum(significant.values()) >= 2 else "no_anchor_signal"
    else:
        positive_hits = [cls for cls in ANCHOR_CLASSES if significant.get(cls, False) and pd.notna(dvals[cls]) and float(dvals[cls]) > 0]
        verdict = "generic_algo_activity" if positive_hits else "no_anchor_signal"
        actual_class = _strongest_class(dvals) or ""
        selectivity = pd.NA
    for row in rows:
        if row["name"] == factor:
            row["selectivity"] = selectivity
            row["class_verdict"] = verdict
            row["actual_class"] = actual_class
            row["liquidity_variant_flag"] = verdict == "liquidity_variant"
            row["residual_retention_factor"] = residual_retention


def _empty_effect(reason: str) -> dict[str, object]:
    return {
        "n_anchor": 0,
        "n_matched": 0,
        "d": pd.NA,
        "d_raw": pd.NA,
        "d_ci_low": pd.NA,
        "d_ci_high": pd.NA,
        "p_value": pd.NA,
        "p_fdr": pd.NA,
        "sig_fdr": False,
        "auc": pd.NA,
        "raw_auc": pd.NA,
        "n_treated_clusters": 0,
        "n_control_clusters": 0,
        "residual_retention": pd.NA,
        "reason": reason,
    }


def _cohens_d(x: pd.Series, y: pd.Series) -> float | pd.NA:
    x = pd.to_numeric(x, errors="coerce").dropna()
    y = pd.to_numeric(y, errors="coerce").dropna()
    if x.empty or y.empty:
        return pd.NA
    pooled = np.sqrt((((len(x) - 1) * x.var(ddof=1)) + ((len(y) - 1) * y.var(ddof=1))) / max(len(x) + len(y) - 2, 1))
    diff = float(x.mean() - y.mean())
    if not np.isfinite(pooled) or pooled <= 1e-8:
        combined = pd.concat([x, y], ignore_index=True).std(ddof=1)
        if pd.notna(combined) and float(combined) > 1e-8:
            return float(diff / float(combined))
        return 0.0
    return float(diff / pooled)


def _bootstrap_ci(
    x: pd.Series,
    y: pd.Series,
    x_codes: pd.Series,
    y_codes: pd.Series,
    *,
    bootstrap_n: int,
    rng: np.random.Generator,
) -> tuple[object, object]:
    x_frame = pd.DataFrame({"value": pd.to_numeric(x, errors="coerce"), "code": x_codes.astype(str)}).dropna(subset=["value"])
    y_frame = pd.DataFrame({"value": pd.to_numeric(y, errors="coerce"), "code": y_codes.astype(str)}).dropna(subset=["value"])
    if x_frame.empty or y_frame.empty:
        return pd.NA, pd.NA
    n = int(bootstrap_n)
    if n <= 0:
        d = _cohens_d(x_frame["value"], y_frame["value"])
        return d, d
    x_groups = {code: part["value"].to_numpy(dtype=float) for code, part in x_frame.groupby("code", sort=False)}
    y_groups = {code: part["value"].to_numpy(dtype=float) for code, part in y_frame.groupby("code", sort=False)}
    x_codes_unique = np.array(list(x_groups), dtype=object)
    y_codes_unique = np.array(list(y_groups), dtype=object)
    vals = []
    for _ in range(n):
        bx_codes = rng.choice(x_codes_unique, size=len(x_codes_unique), replace=True)
        by_codes = rng.choice(y_codes_unique, size=len(y_codes_unique), replace=True)
        bx = np.concatenate([x_groups[code] for code in bx_codes])
        by = np.concatenate([y_groups[code] for code in by_codes])
        vals.append(_cohens_d(pd.Series(bx), pd.Series(by)))
    vals = np.array([float(v) for v in vals if pd.notna(v)], dtype=float)
    if len(vals) == 0:
        return pd.NA, pd.NA
    return float(np.quantile(vals, 0.025)), float(np.quantile(vals, 0.975))


def _effect_pvalue(x: pd.Series, y: pd.Series) -> object:
    x = pd.to_numeric(x, errors="coerce").dropna()
    y = pd.to_numeric(y, errors="coerce").dropna()
    if x.empty or y.empty:
        return pd.NA
    vx = float(x.var(ddof=1)) if len(x) > 1 else 0.0
    vy = float(y.var(ddof=1)) if len(y) > 1 else 0.0
    se = np.sqrt(vx / max(len(x), 1) + vy / max(len(y), 1))
    if se <= 1e-12:
        return pd.NA
    import math

    t_stat = float((x.mean() - y.mean()) / se)
    return float(math.erfc(abs(t_stat) / math.sqrt(2.0)))


def _attach_fdr(matrix: pd.DataFrame, *, alpha: float) -> pd.DataFrame:
    out = matrix.copy()
    if "p_value" not in out:
        out["p_value"] = pd.NA
    out["p_fdr"] = pd.NA
    out["sig_fdr"] = False
    valid = pd.to_numeric(out["p_value"], errors="coerce").dropna().sort_values()
    if valid.empty:
        return out
    m = len(valid)
    adjusted = valid * m / pd.Series(range(1, m + 1), index=valid.index)
    adjusted = adjusted.iloc[::-1].cummin().iloc[::-1].clip(upper=1.0)
    out.loc[adjusted.index, "p_fdr"] = adjusted
    out.loc[adjusted.index, "sig_fdr"] = adjusted.le(float(alpha))
    return out


def _auc(x: pd.Series, y: pd.Series) -> float | pd.NA:
    x = pd.to_numeric(x, errors="coerce").dropna()
    y = pd.to_numeric(y, errors="coerce").dropna()
    if x.empty or y.empty:
        return pd.NA
    values = pd.concat([x, y], ignore_index=True)
    ranks = values.rank(method="average")
    rank_x = ranks.iloc[: len(x)].sum()
    u = rank_x - len(x) * (len(x) + 1) / 2
    return float(u / max(len(x) * len(y), 1))


def _significant(effect: dict[str, object]) -> bool:
    d = effect.get("d")
    lo = effect.get("d_ci_low")
    hi = effect.get("d_ci_high")
    if pd.isna(d) or pd.isna(lo) or pd.isna(hi):
        return False
    return (float(lo) > 0 and float(hi) > 0) or (float(lo) < 0 and float(hi) < 0)


def _strongest_class(values: dict[str, object]) -> str | None:
    clean = {k: float(v) for k, v in values.items() if pd.notna(v)}
    if not clean:
        return None
    return max(clean, key=lambda key: abs(clean[key]))


def _safe_abs_ratio(num: object, den: object) -> float | pd.NA:
    if pd.isna(num) or pd.isna(den) or abs(float(den)) < 1e-12:
        return pd.NA
    return float(abs(float(num)) / abs(float(den)))


def _stat_value(stats: pd.DataFrame, name: str, col: str) -> object:
    if stats.empty or col not in stats:
        return pd.NA
    hit = stats.loc[stats["name"].eq(name), col]
    return hit.iloc[0] if len(hit) else pd.NA


def _stat_text(stats: pd.DataFrame, name: str, col: str) -> str:
    val = _stat_value(stats, name, col)
    return "" if pd.isna(val) else str(val)


def _load_evalv2_params() -> dict[str, Any]:
    path = evalv2_config_path()
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}


def _load_panel(output_root: Path) -> pd.DataFrame:
    wide = panel_day_wide_path(output_root)
    deep = panel_day_path(output_root)
    if wide.exists():
        return pd.read_parquet(wide)
    if deep.exists():
        return pd.read_parquet(deep)
    return pd.DataFrame(columns=["code", "date"])
