from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .registry import Registry


SCORECARD_V2_COLUMNS = [
    "name",
    "claimed_class",
    "mechanism",
    "scale",
    "cost_tier",
    "r2_controls_base",
    "r2_controls_strict",
    "residual_retention",
    "liquidity_variant_flag",
    "d_noise",
    "d_noise_ci_low",
    "d_noise_ci_high",
    "d_passive",
    "d_passive_ci_low",
    "d_passive_ci_high",
    "d_active",
    "d_active_ci_low",
    "d_active_ci_high",
    "auc_noise",
    "auc_passive",
    "auc_active",
    "selectivity",
    "class_verdict",
    "lhb_within_d",
    "forbidden_zone_d",
    "event_sign_hits",
    "event_sign_total",
    "did_rlq",
    "did_rule2507",
    "contamination_ratio",
    "yaogu_vs_matched_d",
    "ts_life_ks",
    "ts_life_wasserstein",
    "ts_life_pvalue",
    "ts_life_median_high",
    "ts_life_median_base",
    "ts_intarr_ks",
    "ts_intarr_pvalue",
    "ts_shift",
    "ts_distinguishable",
    "ts_pvalue",
    "ts_evidence_used",
    "ts_n_high_orders",
    "ts_n_base_orders",
    "stability_spearman",
    "redundancy_mean",
    "incremental_anchor_beta",
    "credibility_grade",
    "actual_class",
    "caveats",
]


def empty_scorecard(registry: Registry) -> pd.DataFrame:
    rows = []
    for entry in registry.entries:
        row = {column: pd.NA for column in SCORECARD_V2_COLUMNS}
        row.update(
            {
                "name": entry.name,
                "claimed_class": entry.claimed_class,
                "mechanism": entry.claimed_mechanism,
                "scale": entry.scale,
                "cost_tier": entry.cost_tier,
                "caveats": entry.notes,
            }
        )
        rows.append(row)
    return pd.DataFrame(rows, columns=SCORECARD_V2_COLUMNS)


def update_scorecard_l0_l1(registry: Registry, matrix: pd.DataFrame) -> pd.DataFrame:
    scorecard = empty_scorecard(registry)
    if matrix.empty:
        return scorecard
    for name, part in matrix.groupby("name", sort=False):
        idx = scorecard.index[scorecard["name"].eq(name)]
        if len(idx) == 0:
            continue
        row_idx = idx[0]
        first = part.iloc[0]
        for col in ["r2_controls_base", "r2_controls_strict", "selectivity", "class_verdict", "actual_class", "liquidity_variant_flag"]:
            if col in first:
                scorecard.loc[row_idx, col] = first[col]
        for col in ["lhb_within_d", "forbidden_zone_d"]:
            if col in first:
                scorecard.loc[row_idx, col] = first[col]
        if "residual_retention_factor" in first:
            scorecard.loc[row_idx, "residual_retention"] = first["residual_retention_factor"]
        for anchor in ["noise", "passive", "active"]:
            hit = part[part["anchor_class"].eq(anchor)]
            if hit.empty:
                continue
            item = hit.iloc[0]
            scorecard.loc[row_idx, f"d_{anchor}"] = item.get("d", pd.NA)
            scorecard.loc[row_idx, f"d_{anchor}_ci_low"] = item.get("d_ci_low", pd.NA)
            scorecard.loc[row_idx, f"d_{anchor}_ci_high"] = item.get("d_ci_high", pd.NA)
            scorecard.loc[row_idx, f"auc_{anchor}"] = item.get("auc", pd.NA)
        caveat = _matrix_caveat(part)
        if caveat:
            current = "" if pd.isna(scorecard.loc[row_idx, "caveats"]) else str(scorecard.loc[row_idx, "caveats"])
            scorecard.loc[row_idx, "caveats"] = "; ".join(item for item in [current, caveat] if item)
    return scorecard[SCORECARD_V2_COLUMNS]


def fill_scorecard_contamination(scorecard: pd.DataFrame, contamination: pd.DataFrame) -> pd.DataFrame:
    out = scorecard.copy()
    if contamination.empty:
        return out
    lookup = contamination.set_index("name")
    for idx, row in out.iterrows():
        name = row["name"]
        if name not in lookup.index:
            continue
        out.loc[idx, "contamination_ratio"] = lookup.loc[name, "contamination_ratio"]
        if "yaogu_vs_matched_d" in lookup.columns:
            out.loc[idx, "yaogu_vs_matched_d"] = lookup.loc[name, "yaogu_vs_matched_d"]
        reason = lookup.loc[name, "contamination_reason"] if "contamination_reason" in lookup.columns else ""
        if isinstance(reason, str) and reason:
            current = "" if pd.isna(out.loc[idx, "caveats"]) else str(out.loc[idx, "caveats"])
            out.loc[idx, "caveats"] = "; ".join(item for item in [current, f"contamination: {reason}"] if item)
    return out[SCORECARD_V2_COLUMNS]


def update_scorecard_l2(scorecard: pd.DataFrame, event_sign_table: pd.DataFrame) -> pd.DataFrame:
    out = scorecard.copy()
    if event_sign_table.empty:
        return out[SCORECARD_V2_COLUMNS]
    for name, part in event_sign_table.groupby("factor", sort=False):
        idx = out.index[out["name"].eq(name)]
        if len(idx) == 0:
            continue
        row_idx = idx[0]
        valid = part[part["sign_hit"].notna()]
        out.loc[row_idx, "event_sign_hits"] = int(valid["sign_hit"].astype(bool).sum()) if not valid.empty else 0
        out.loc[row_idx, "event_sign_total"] = int(len(valid))
        for event_id, col in [("short_selling_2024_07", "did_rlq"), ("rule_2025_07", "did_rule2507")]:
            hit = part[part["event_id"].eq(event_id)]
            if not hit.empty and "did_coef" in hit:
                values = pd.to_numeric(hit["did_coef"], errors="coerce").dropna()
                if not values.empty:
                    out.loc[row_idx, col] = float(values.mean())
        caveat = _event_caveat(part)
        if caveat:
            current = "" if pd.isna(out.loc[row_idx, "caveats"]) else str(out.loc[row_idx, "caveats"])
            out.loc[row_idx, "caveats"] = "; ".join(item for item in [current, caveat] if item)
    return out[SCORECARD_V2_COLUMNS]


def update_scorecard_l3(scorecard: pd.DataFrame, timescale_profile: pd.DataFrame) -> pd.DataFrame:
    out = scorecard.copy()
    if timescale_profile.empty:
        return out[SCORECARD_V2_COLUMNS]
    summary = timescale_profile[
        timescale_profile.get("row_type", pd.Series(dtype=str)).astype(str).eq("factor_summary")
        & timescale_profile.get("sample", pd.Series(dtype=str)).astype(str).eq("delta")
    ]
    if summary.empty:
        return out[SCORECARD_V2_COLUMNS]
    for _, item in summary.iterrows():
        name = item.get("factor")
        idx = out.index[out["name"].eq(name)]
        if len(idx) == 0:
            continue
        row_idx = idx[0]
        for col in [
            "ts_life_ks",
            "ts_life_wasserstein",
            "ts_life_pvalue",
            "ts_life_median_high",
            "ts_life_median_base",
            "ts_intarr_ks",
            "ts_intarr_pvalue",
            "ts_shift",
            "ts_distinguishable",
            "ts_pvalue",
            "ts_evidence_used",
            "ts_n_high_orders",
            "ts_n_base_orders",
        ]:
            if col in item:
                out.loc[row_idx, col] = item[col]
        reason = str(item.get("reason", "") or "")
        if reason:
            current = "" if pd.isna(out.loc[row_idx, "caveats"]) else str(out.loc[row_idx, "caveats"])
            out.loc[row_idx, "caveats"] = "; ".join(piece for piece in [current, f"L3: {reason}"] if piece)
    return out[SCORECARD_V2_COLUMNS]


def assemble_scorecard_v2(
    registry: Registry,
    *,
    selectivity_matrix: pd.DataFrame | None = None,
    contamination: pd.DataFrame | None = None,
    event_sign_table: pd.DataFrame | None = None,
    timescale_profile: pd.DataFrame | None = None,
    reliability: pd.DataFrame | None = None,
    params: dict[str, Any] | None = None,
    factor_names: list[str] | None = None,
) -> pd.DataFrame:
    scorecard = update_scorecard_l0_l1(registry, _filter_factor_table(selectivity_matrix, "name", factor_names))
    scorecard = fill_scorecard_contamination(scorecard, _filter_factor_table(contamination, "name", factor_names))
    scorecard = update_scorecard_l2(scorecard, _filter_factor_table(event_sign_table, "factor", factor_names))
    scorecard = update_scorecard_l3(scorecard, _filter_factor_table(timescale_profile, "factor", factor_names))
    scorecard = update_scorecard_l4(scorecard, _filter_factor_table(reliability, "name", factor_names))
    scorecard = assign_credibility_grades(scorecard, params=params or {})
    if factor_names is not None:
        keep = set(factor_names)
        scorecard = scorecard[scorecard["name"].isin(keep)].copy()
    return ensure_scorecard_columns(scorecard)


def merge_scorecard_rows(existing: pd.DataFrame, updates: pd.DataFrame, registry: Registry) -> pd.DataFrame:
    base = ensure_scorecard_columns(existing if not existing.empty else empty_scorecard(registry))
    updates = ensure_scorecard_columns(updates)
    if updates.empty:
        return base
    out = base[~base["name"].isin(set(updates["name"].astype(str)))].copy()
    out = pd.concat([out, updates], ignore_index=True)
    order = {name: i for i, name in enumerate(registry.factor_names())}
    out["_order"] = out["name"].map(order).fillna(len(order)).astype(int)
    out = out.sort_values(["_order", "name"], kind="mergesort").drop(columns=["_order"])
    return ensure_scorecard_columns(out)


def ensure_scorecard_columns(scorecard: pd.DataFrame) -> pd.DataFrame:
    out = scorecard.copy()
    for col in SCORECARD_V2_COLUMNS:
        if col not in out:
            out[col] = pd.NA
    return out[SCORECARD_V2_COLUMNS]


def update_scorecard_l4(scorecard: pd.DataFrame, reliability: pd.DataFrame) -> pd.DataFrame:
    out = scorecard.copy()
    if reliability is None or reliability.empty:
        return out[SCORECARD_V2_COLUMNS]
    lookup = reliability.set_index("name")
    for idx, row in out.iterrows():
        name = row["name"]
        if name not in lookup.index:
            continue
        item = lookup.loc[name]
        for col in ["stability_spearman", "redundancy_mean", "incremental_anchor_beta"]:
            if col in item:
                out.loc[idx, col] = item[col]
        reason = str(item.get("reliability_reason", "") or "")
        if reason:
            current = "" if pd.isna(out.loc[idx, "caveats"]) else str(out.loc[idx, "caveats"])
            out.loc[idx, "caveats"] = "; ".join(piece for piece in [current, f"L4: {reason}"] if piece)
    return out[SCORECARD_V2_COLUMNS]


def assign_credibility_grades(scorecard: pd.DataFrame, *, params: dict[str, Any] | None = None) -> pd.DataFrame:
    params = params or {}
    grade_a = params.get("grade_A", {}) if isinstance(params.get("grade_A", {}), dict) else {}
    event_threshold = float(grade_a.get("event_hit", 0.8))
    ts_threshold = float(grade_a.get("ts_pvalue", 0.05))
    stability_threshold = float(grade_a.get("stability", 0.6))
    out = ensure_scorecard_columns(scorecard)
    grades = []
    actual = []
    for _, row in out.iterrows():
        grade, actual_class = _grade_row(row, event_threshold=event_threshold, ts_threshold=ts_threshold, stability_threshold=stability_threshold)
        grades.append(grade)
        actual.append(actual_class)
    out["credibility_grade"] = grades
    out["actual_class"] = [a if a else out.iloc[i].get("actual_class", pd.NA) for i, a in enumerate(actual)]
    return out[SCORECARD_V2_COLUMNS]


def write_factor_reports(
    scorecard: pd.DataFrame,
    output_root: str | Path,
    *,
    factor_names: list[str] | None = None,
    selectivity_matrix: pd.DataFrame | None = None,
    event_sign_table: pd.DataFrame | None = None,
    timescale_profile: pd.DataFrame | None = None,
) -> list[Path]:
    reports_dir = Path(output_root) / "evalv2" / "reports"
    figures_dir = reports_dir / "figures"
    reports_dir.mkdir(parents=True, exist_ok=True)
    figures_dir.mkdir(parents=True, exist_ok=True)
    scorecard = ensure_scorecard_columns(scorecard)
    selected = scorecard
    if factor_names is not None:
        selected = selected[selected["name"].isin(set(factor_names))]
    paths = []
    for _, row in selected.iterrows():
        name = str(row["name"])
        path = reports_dir / f"{_safe_report_name(name)}.md"
        factor_timescale = _filter_factor_table(timescale_profile, "factor", [name])
        figure_path, figure_reason = _write_timescale_figure(name, factor_timescale, figures_dir)
        path.write_text(
            _factor_report_markdown(
                row,
                selectivity_matrix=_filter_factor_table(selectivity_matrix, "name", [name]),
                event_sign_table=_filter_factor_table(event_sign_table, "factor", [name]),
                timescale_profile=factor_timescale,
                figure_path=figure_path,
                figure_reason=figure_reason,
            ),
            encoding="utf-8",
        )
        paths.append(path)
    return paths


def _matrix_caveat(part: pd.DataFrame) -> str:
    reasons = sorted({str(item) for item in part.get("reason", pd.Series(dtype=str)).dropna() if str(item)})
    missing = str(part.get("controls_missing", pd.Series([""])).iloc[0] if "controls_missing" in part else "")
    pieces = []
    if reasons:
        pieces.append("L1 gaps: " + ",".join(reasons))
    if missing:
        pieces.append("missing controls: " + missing)
    return "; ".join(pieces)


def _event_caveat(part: pd.DataFrame) -> str:
    reasons = sorted({str(item) for item in part.get("reason", pd.Series(dtype=str)).dropna() if str(item)})
    return "L2 gaps: " + ",".join(reasons) if reasons else ""


def _filter_factor_table(table: pd.DataFrame | None, col: str, factor_names: list[str] | None) -> pd.DataFrame:
    if table is None or table.empty:
        return pd.DataFrame()
    if factor_names is None or col not in table:
        return table.copy()
    return table[table[col].isin(set(factor_names))].copy()


def _grade_row(row: pd.Series, *, event_threshold: float, ts_threshold: float, stability_threshold: float) -> tuple[str, str]:
    verdict = _text(row.get("class_verdict", ""))
    claimed = _text(row.get("claimed_class", ""))
    actual_value = row.get("actual_class", "")
    actual = "" if pd.isna(actual_value) else str(actual_value)
    if not actual:
        actual = _actual_from_row(row)
    if _truthy(row.get("liquidity_variant_flag", False)) or verdict in {"liquidity_variant", "no_anchor_signal", "misattributed"}:
        return "D", actual
    l0_pass = True
    l1_specific = verdict == "class_specific"
    l1_leaning = verdict in {"class_specific", "class_leaning"}
    l1_generic = verdict == "generic_algo_activity" or claimed == "generic"
    l2_strong = _event_hit_rate(row) >= event_threshold
    l3_ok = _l3_pass(row, ts_threshold)
    l3_substitutable = _l3_substitutable(row)
    l4_stable = pd.notna(row.get("stability_spearman")) and float(row.get("stability_spearman")) >= stability_threshold
    if l0_pass and l1_specific and l2_strong and (l3_ok or l3_substitutable) and l4_stable:
        return "A", actual
    if l0_pass and l1_leaning and (l2_strong or l3_ok):
        return "B", actual
    if l0_pass and l1_generic:
        return "C", actual
    return "D", actual


def _actual_from_row(row: pd.Series) -> str:
    values = {}
    for cls in ["noise", "passive", "active"]:
        val = row.get(f"d_{cls}", pd.NA)
        if pd.notna(val):
            values[cls] = abs(float(val))
    if values:
        return max(values, key=values.get)
    return ""


def _event_hit_rate(row: pd.Series) -> float:
    total = row.get("event_sign_total", pd.NA)
    hits = row.get("event_sign_hits", pd.NA)
    if pd.isna(total) or float(total) <= 0 or pd.isna(hits):
        return 0.0
    return float(hits) / float(total)


def _l3_pass(row: pd.Series, ts_threshold: float) -> bool:
    distinguishable = row.get("ts_distinguishable", pd.NA)
    pvalue = row.get("ts_pvalue", pd.NA)
    return _truthy(distinguishable) and pd.notna(pvalue) and float(pvalue) <= ts_threshold


def _l3_substitutable(row: pd.Series) -> bool:
    evidence = _text(row.get("ts_evidence_used", ""))
    return "excluded_by_circularity" in evidence


def _safe_report_name(name: str) -> str:
    return "".join(ch if ch.isalnum() or ch in {"_", "-", "."} else "_" for ch in name)


def _factor_report_markdown(
    row: pd.Series,
    *,
    selectivity_matrix: pd.DataFrame,
    event_sign_table: pd.DataFrame,
    timescale_profile: pd.DataFrame,
    figure_path: Path | None = None,
    figure_reason: str = "",
) -> str:
    name = str(row["name"])
    actual = row.get("actual_class", pd.NA)
    actual_text = "NA" if pd.isna(actual) or str(actual) == "" else str(actual)
    lines = [
        f"# {name}",
        "",
        f"结论：注册声明为 `{row.get('claimed_class', 'NA')}`，当前实测归类为 `{actual_text}`，可信度评级 `{row.get('credibility_grade', 'NA')}`。",
        "",
        "## 选择性矩阵",
        "",
        _markdown_table(
            ["d_noise", "d_passive", "d_active", "selectivity", "class_verdict"],
            [[_fmt(row.get(col, pd.NA)) for col in ["d_noise", "d_passive", "d_active", "selectivity", "class_verdict"]]],
        ),
        "",
        "## 五层证据",
        "",
        _markdown_table(
            ["层级", "数值", "通过", "判读"],
            [
                ["L0", f"r2={_fmt(row.get('r2_controls_strict', pd.NA))}, retention={_fmt(row.get('residual_retention', pd.NA))}", str(not _truthy(row.get("liquidity_variant_flag", False))), "残差化与流动性变体检查"],
                ["L1", f"verdict={_fmt(row.get('class_verdict', pd.NA))}", str(row.get("class_verdict", "") in {"class_specific", "class_leaning", "generic_algo_activity"}), "锚选择性矩阵"],
                ["L2", f"events={_fmt(row.get('event_sign_hits', pd.NA))}/{_fmt(row.get('event_sign_total', pd.NA))}", str(_event_hit_rate(row) > 0), "事件符号与 DID"],
                ["L3", f"shift={_fmt(row.get('ts_shift', pd.NA))}, KS={_fmt(row.get('ts_life_ks', pd.NA))}, p={_fmt(row.get('ts_pvalue', pd.NA))}", str(_l3_pass(row, 0.05)), f"evidence={_fmt(row.get('ts_evidence_used', pd.NA))}"],
                ["L4", f"stability={_fmt(row.get('stability_spearman', pd.NA))}, redundancy={_fmt(row.get('redundancy_mean', pd.NA))}", str(pd.notna(row.get("stability_spearman", pd.NA))), "稳定性、冗余与增量锚解释"],
            ],
        ),
        "",
        "## 事件明细",
        "",
        _event_summary(event_sign_table),
        "",
        "## 时间尺度签名",
        "",
        _timescale_conclusion(row),
        "",
        _timescale_summary(timescale_profile),
        "",
        _figure_markdown(figure_path, figure_reason),
        "",
        "## Caveats",
        "",
        str(row.get("caveats", "") or "NA"),
        "",
    ]
    return "\n".join(lines)


def _timescale_conclusion(row: pd.Series) -> str:
    evidence = _fmt(row.get("ts_evidence_used", pd.NA))
    if "excluded_by_circularity" in evidence:
        return "L3：该因子使用的特征与寿命/间隔验证维度循环重叠，已按计划排除时间尺度证据。"
    shift = _fmt(row.get("ts_shift", pd.NA))
    pvalue = _fmt(row.get("ts_pvalue", pd.NA))
    ks = _fmt(row.get("ts_life_ks", pd.NA))
    if shift == "shorter":
        phrase = "明显更短" if _truthy(row.get("ts_distinguishable", False)) else "偏短但未达到显著"
    elif shift == "longer":
        phrase = "明显更长" if _truthy(row.get("ts_distinguishable", False)) else "偏长但未达到显著"
    elif shift == "similar":
        phrase = "无明显差异"
    else:
        phrase = "差异方向暂不明确"
    return f"L3：该因子挑出的订单存活时长与基线{phrase}，KS={ks}，p={pvalue}。"


def _figure_markdown(path: Path | None, reason: str) -> str:
    if path is None:
        return f"图路径：未生成时间尺度 PNG；原因：{reason or 'NA'}。"
    return f"图路径：`{path.as_posix()}`"


def _write_timescale_figure(name: str, timescale_profile: pd.DataFrame, figures_dir: Path) -> tuple[Path | None, str]:
    if timescale_profile is None or timescale_profile.empty:
        return None, "missing_timescale_profile"
    summary = timescale_profile[timescale_profile.get("sample", pd.Series(dtype=str)).astype(str).eq("delta")]
    if not summary.empty and "excluded_by_circularity" in str(summary.iloc[0].get("ts_evidence_used", "")):
        return None, "excluded_by_circularity"
    high = timescale_profile[timescale_profile.get("sample", pd.Series(dtype=str)).astype(str).eq("high")]
    base = timescale_profile[timescale_profile.get("sample", pd.Series(dtype=str)).astype(str).eq("base")]
    if high.empty or base.empty:
        return None, "missing_high_base_distribution"
    dimension = "life"
    high_values = _json_values(high.iloc[0].get("life_values_json", "[]"))
    base_values = _json_values(base.iloc[0].get("life_values_json", "[]"))
    if len(high_values) == 0 or len(base_values) == 0:
        dimension = "intarr"
        high_values = _json_values(high.iloc[0].get("intarr_values_json", "[]"))
        base_values = _json_values(base.iloc[0].get("intarr_values_json", "[]"))
    if len(high_values) == 0 or len(base_values) == 0:
        return None, "empty_distribution_values"
    try:
        import matplotlib.pyplot as plt
    except Exception as exc:
        return None, f"matplotlib_unavailable: {exc!r}"
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Arial Unicode MS", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    fig, ax = plt.subplots(figsize=(7.2, 4.2))
    _plot_ecdf(ax, high_values, label="高分组")
    _plot_ecdf(ax, base_values, label="基线组")
    ax.set_xscale("log")
    ax.set_xlabel("存活时长(秒)" if dimension == "life" else "相邻订单间隔(秒)")
    ax.set_ylabel("ECDF")
    ax.set_title(f"{name} 时间指纹分布叠加")
    note = _figure_note(summary, dimension)
    if note:
        ax.text(0.02, 0.04, note, transform=ax.transAxes, fontsize=9, va="bottom")
    ax.grid(True, alpha=0.25)
    ax.legend()
    fig.tight_layout()
    out = figures_dir / f"{_safe_report_name(name)}_lifetime.png"
    fig.savefig(out, dpi=150)
    plt.close(fig)
    return out, ""


def _plot_ecdf(ax: Any, values: np.ndarray, *, label: str) -> None:
    clean = np.asarray(values, dtype=float)
    clean = clean[np.isfinite(clean) & (clean >= 0)]
    clean = np.sort(clean)
    clean = clean[clean > 0]
    if len(clean) == 0:
        return
    y = np.arange(1, len(clean) + 1) / len(clean)
    ax.step(clean, y, where="post", label=label)


def _figure_note(summary: pd.DataFrame, dimension: str) -> str:
    if summary.empty:
        return ""
    row = summary.iloc[0]
    prefix = "life" if dimension == "life" else "intarr"
    return (
        f"KS={_fmt(row.get(f'ts_{prefix}_ks', pd.NA))}, "
        f"p={_fmt(row.get(f'ts_{prefix}_pvalue', pd.NA))}, "
        f"median high/base={_fmt(row.get(f'ts_{prefix}_median_high', pd.NA))}/{_fmt(row.get(f'ts_{prefix}_median_base', pd.NA))}"
    )


def _json_values(value: object) -> np.ndarray:
    if pd.isna(value):
        return np.array([], dtype=float)
    try:
        raw = json.loads(str(value))
    except Exception:
        return np.array([], dtype=float)
    arr = np.asarray(raw, dtype=float)
    return arr[np.isfinite(arr) & (arr >= 0)]


def _event_summary(event_sign_table: pd.DataFrame) -> str:
    if event_sign_table.empty:
        return "NA"
    cols = [col for col in ["event_id", "expected_direction", "observed_direction", "sign_hit", "reason"] if col in event_sign_table]
    rows = [[_fmt(item.get(col, pd.NA)) for col in cols] for _, item in event_sign_table.head(8).iterrows()]
    return _markdown_table(cols, rows)


def _timescale_summary(timescale_profile: pd.DataFrame) -> str:
    if timescale_profile.empty:
        return "NA"
    summary = timescale_profile[timescale_profile.get("sample", pd.Series(dtype=str)).astype(str).eq("delta")]
    if summary.empty:
        summary = timescale_profile.head(1)
    cols = [
        col
        for col in [
            "ts_life_ks",
            "ts_life_wasserstein",
            "ts_life_pvalue",
            "ts_life_median_high",
            "ts_life_median_base",
            "ts_intarr_ks",
            "ts_intarr_pvalue",
            "ts_shift",
            "ts_distinguishable",
            "ts_evidence_used",
            "reason",
        ]
        if col in summary
    ]
    rows = [[_fmt(item.get(col, pd.NA)) for col in cols] for _, item in summary.head(3).iterrows()]
    return _markdown_table(cols, rows)


def _markdown_table(headers: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(["---"] * len(headers)) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(str(cell).replace("|", "\\|") for cell in row) + " |")
    return "\n".join(lines)


def _fmt(value: object) -> str:
    if pd.isna(value):
        return "NA"
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


def _truthy(value: object) -> bool:
    if pd.isna(value):
        return False
    return bool(value)


def _text(value: object) -> str:
    if pd.isna(value):
        return ""
    return str(value)
