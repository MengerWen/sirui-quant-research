from __future__ import annotations

from pathlib import Path

import pandas as pd

from .batch import DEFAULT_EXPAND_UNIVERSE, load_expand_universe
from .events import normalize_code


CORE_ARTIFACTS = [
    "timestamp_resolution_summary.parquet",
    "periodicity.parquet",
    "lifecycle_conservation.parquet",
    "runs.parquet",
    "run_stats_table.parquet",
    "runs_sensitivity.parquet",
    "runs_in_process.parquet",
    "case_events.parquet",
]


def collect_evidence_matrix(
    output_root: str | Path,
    *,
    codes: list[str] | None = None,
    dates: list[str] | None = None,
    universe_config: str | Path | None = DEFAULT_EXPAND_UNIVERSE,
) -> pd.DataFrame:
    """Collect saved H&S evidence artifacts into a code-date matrix."""
    root = Path(output_root)
    requested_codes = {normalize_code(c) for c in codes} if codes else None
    requested_dates = {str(d) for d in dates} if dates else None
    universe = _universe_by_code(universe_config)
    rows = [
        _evidence_row(
            day,
            code=day.parent.name.removeprefix("code="),
            date=day.name.removeprefix("date="),
            universe=universe,
        )
        for day in _iter_day_dirs(root, requested_codes=requested_codes, requested_dates=requested_dates)
    ]
    if not rows:
        return pd.DataFrame(columns=["code", "date", "day_dir", "core_artifacts_complete"])
    return pd.DataFrame(rows).sort_values(["code", "date"], kind="mergesort").reset_index(drop=True)


def summarize_evidence_matrix(matrix: pd.DataFrame) -> pd.DataFrame:
    """Summarize aggregate evidence without alpha/backtest metrics."""
    if matrix.empty:
        return pd.DataFrame(
            [
                {
                    "observations": 0,
                    "codes": 0,
                    "dates": 0,
                    "core_complete_observations": 0,
                    "hs1_modal_peak_ms": pd.NA,
                    "hs1_modal_peak_share": 0.0,
                }
            ]
        )

    row: dict[str, object] = {
        "observations": int(len(matrix)),
        "codes": int(matrix["code"].nunique()),
        "dates": int(matrix["date"].nunique()),
        "core_complete_observations": int(_bool_series(matrix, "core_artifacts_complete").sum()),
        "hazard_observations": int(_bool_series(matrix, "has_hazard").sum()),
        "cross_method_observations": int(_bool_series(matrix, "has_cross_method").sum()),
        "synthetic_observations": int(_bool_series(matrix, "has_synthetic_recovery").sum()),
        "sensitivity_observations": int(_bool_series(matrix, "has_runs_sensitivity").sum()),
    }
    peaks = _numeric(matrix, "all_peak_ms").dropna()
    if len(peaks):
        mode = peaks.mode().iloc[0]
        row["hs1_modal_peak_ms"] = int(mode)
        row["hs1_modal_peak_share"] = float((peaks == mode).mean())
    else:
        row["hs1_modal_peak_ms"] = pd.NA
        row["hs1_modal_peak_share"] = 0.0

    for col in [
        "events",
        "all_peak_share",
        "all_kl",
        "all_uniform_p_value",
        "runs",
        "long_run_share",
        "long_message_share",
        "cancel_link_rate",
        "min_cancel_link_rate",
        "max_cancel_link_rate",
        "mean_runs_in_process",
        "max_runs_in_process",
        "conservation_failures",
        "cancel_ref_hit_rate",
        "trade_ref_hit_rate",
        "cross_mean_dominant_share",
        "cross_shuffled_mean_dominant_share",
        "cross_dominant_share_lift_vs_shuffle",
        "cross_long_run_mean_dominant_share",
        "synthetic_recovery_rate",
    ]:
        values = _numeric(matrix, col).dropna()
        if len(values):
            row[f"mean_{col}"] = float(values.mean())
            row[f"min_{col}"] = float(values.min())
            row[f"max_{col}"] = float(values.max())
    return pd.DataFrame([row])


def write_aggregate_report(
    output_root: str | Path,
    matrix: pd.DataFrame,
    summary: pd.DataFrame,
    *,
    path: str | Path | None = None,
) -> Path:
    """Write a mentor-facing aggregate evidence report."""
    root = Path(output_root)
    report_path = Path(path) if path is not None else root / "aggregate" / "AGGREGATE_EVIDENCE_REPORT.md"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# H&S low-latency aggregate evidence report",
        "",
        "This report aggregates saved lowlat evidence for detection / attribution only. It does not contain IC, RankIC, group return, or alpha backtest metrics.",
        "All pseudo-run / pseudo-agent labels are behavioral inferences from public order-flow data, not true trader identity.",
        "",
        "## 1. Coverage",
        _coverage_text(summary),
        "",
        "## 2. HS1 clock periodicity",
        _hs1_text(summary),
        "",
        "## 3. HS3/HS4/HS5 strategic-run strength",
        _runs_text(summary),
        "",
        "## 4. D1 lifecycle quality",
        _quality_text(summary),
        "",
        "## 5. Validation loop coverage",
        _validation_text(summary),
        "",
        "## 6. Cross-section conclusions",
        _cross_section_text(matrix),
        "",
        "## 7. Matrix preview",
        _matrix_preview(matrix),
        "",
        "## 8. Usage",
        "`python -m lowlat.cli aggregate --save` refreshes the evidence matrix, cross-section plots, and this report.",
    ]
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report_path


def _iter_day_dirs(
    root: Path,
    *,
    requested_codes: set[str] | None,
    requested_dates: set[str] | None,
) -> list[Path]:
    if not root.exists():
        return []
    days: list[Path] = []
    for code_dir in sorted(root.glob("code=*")):
        if not code_dir.is_dir():
            continue
        code = code_dir.name.removeprefix("code=")
        if requested_codes is not None and code not in requested_codes:
            continue
        for day in sorted(code_dir.glob("date=*")):
            if not day.is_dir():
                continue
            date = day.name.removeprefix("date=")
            if requested_dates is None or date in requested_dates:
                days.append(day)
    return days


def _evidence_row(
    day: Path,
    *,
    code: str,
    date: str,
    universe: dict[str, dict[str, object]],
) -> dict[str, object]:
    code = normalize_code(code)
    row: dict[str, object] = {"code": code, "date": date, "day_dir": str(day)}
    if code in universe:
        row.update({k: v for k, v in universe[code].items() if k not in {"code", "date"}})
    for artifact in CORE_ARTIFACTS:
        row[f"has_{artifact.removesuffix('.parquet')}"] = (day / artifact).exists()
    row["core_artifacts_complete"] = all(bool(row[f"has_{x.removesuffix('.parquet')}"]) for x in CORE_ARTIFACTS)
    _add_metadata(row, _read(day / "sample_metadata.parquet"))
    _add_resolution(row, _read(day / "timestamp_resolution_summary.parquet"))
    _add_periodicity(row, _read(day / "periodicity.parquet"))
    _add_conservation(row, _read(day / "lifecycle_conservation.parquet"))
    _add_runs(row, _read(day / "runs.parquet"), _read(day / "run_stats_table.parquet"))
    _add_sensitivity(row, _read(day / "runs_sensitivity.parquet"))
    _add_rip(row, _read(day / "runs_in_process.parquet"))
    _add_cases(row, _read(day / "case_events.parquet"))
    _add_hazard(row, _read(day / "hazard.parquet"))
    _add_cross(row, _read(day / "cross_method" / "clusterlob_run_consistency_summary.parquet"))
    _add_synthetic(row, _read(day / "synthetic_recovery" / "synthetic_recovery_summary.parquet"))
    return row


def _add_metadata(row: dict[str, object], df: pd.DataFrame) -> None:
    if df.empty:
        row.setdefault("tier", "")
        row.setdefault("stratum", "")
        row.setdefault("board", normalize_code(str(row.get("code", "")))[:2])
        row.setdefault("limit_hit_flag", False)
        return
    first = df.iloc[0]
    for col in [
        "tier",
        "stratum",
        "board",
        "limit_hit_flag",
        "limit_ref_price_tick",
        "limit_min_trade_price_tick",
        "limit_max_trade_price_tick",
        "limit_pct",
        "total_cancels",
        "linked_cancels",
        "cancel_link_rate",
    ]:
        if col in df.columns:
            row[col] = first.get(col)


def _add_resolution(row: dict[str, object], df: pd.DataFrame) -> None:
    if df.empty:
        return
    first = df.iloc[0]
    row["events"] = int(first.get("events", 0))
    row["inferred_resolution_ms"] = int(first.get("inferred_resolution_ms", 0))
    row["distinct_rem_ms"] = int(first.get("distinct_rem_ms", 0))


def _add_periodicity(row: dict[str, object], df: pd.DataFrame) -> None:
    if df.empty:
        return
    for group in ["all", "order", "cancel", "trade"]:
        part = df[df["group"] == group] if "group" in df.columns else pd.DataFrame()
        if part.empty:
            continue
        first = part.iloc[0]
        row[f"{group}_peak_ms"] = int(first.get("peak_ms", 0))
        row[f"{group}_peak_share"] = float(first.get("peak_share", 0.0))
        row[f"{group}_kl"] = float(first.get("kl_divergence", 0.0))
        row[f"{group}_uniform_p_value"] = float(first.get("uniform_p_value", 1.0))


def _add_conservation(row: dict[str, object], df: pd.DataFrame) -> None:
    if df.empty:
        return
    first = df.iloc[0]
    row["orders"] = int(first.get("orders", 0))
    row["conservation_failures"] = int(first.get("conservation_failures", 0))
    row["cancel_ref_hit_rate"] = float(first.get("cancel_ref_hit_rate", 0.0))
    row["trade_ref_hit_rate"] = float(first.get("trade_ref_hit_rate", 0.0))


def _add_runs(row: dict[str, object], runs: pd.DataFrame, stats: pd.DataFrame) -> None:
    if not runs.empty:
        row["runs"] = int(len(runs))
        messages = _numeric(runs, "message_count")
        row["long_runs"] = int((messages >= 10).sum())
        row["long_run_share"] = row["long_runs"] / row["runs"] if row["runs"] else 0.0
        row["messages_in_runs"] = int(messages.sum())
        row["max_run_messages"] = int(messages.max()) if len(messages) else 0
    if not stats.empty and {"length_bucket", "message_share"}.issubset(stats.columns):
        long_stats = stats[stats["length_bucket"].isin(["10-14", "15-19", "20-99", "100+"])]
        row["long_message_share"] = float(pd.to_numeric(long_stats["message_share"], errors="coerce").sum())


def _add_sensitivity(row: dict[str, object], df: pd.DataFrame) -> None:
    row["has_runs_sensitivity"] = not df.empty
    if df.empty:
        return
    row["sweep_rows"] = int(len(df))
    row["min_cancel_link_rate"] = float(_numeric(df, "cancel_link_rate").min())
    row["max_cancel_link_rate"] = float(_numeric(df, "cancel_link_rate").max())
    row["min_sweep_long_message_share"] = float(_numeric(df, "long_message_share").min())
    row["max_sweep_long_message_share"] = float(_numeric(df, "long_message_share").max())


def _add_rip(row: dict[str, object], df: pd.DataFrame) -> None:
    if df.empty:
        return
    row["mean_runs_in_process"] = float(_numeric(df, "runs_in_process").mean())
    row["max_runs_in_process"] = float(_numeric(df, "runs_in_process").max())
    if "runs_in_process_all" in df.columns:
        row["mean_runs_in_process_all"] = float(_numeric(df, "runs_in_process_all").mean())


def _add_cases(row: dict[str, object], df: pd.DataFrame) -> None:
    if df.empty:
        row["cases"] = 0
        row["case_evidence_rows"] = 0
        return
    row["cases"] = int(df["case_rank"].nunique()) if "case_rank" in df.columns else 0
    row["case_evidence_rows"] = int(len(df))


def _add_hazard(row: dict[str, object], df: pd.DataFrame) -> None:
    row["has_hazard"] = not df.empty
    if df.empty or "response_kind" not in df.columns:
        return
    for kind, part in df.groupby("response_kind"):
        if part.empty:
            continue
        peak = part.loc[pd.to_numeric(part["hazard"], errors="coerce").idxmax()]
        first = part.sort_values("lag_ms").iloc[0]
        key = str(kind)
        row[f"hazard_{key}_first_bin_at_risk"] = int(first.get("at_risk", 0))
        row[f"hazard_{key}_events"] = int(first.get("events", 0))
        row[f"hazard_{key}_peak_lag_ms"] = int(peak.get("lag_ms", 0))
        row[f"hazard_{key}_peak"] = float(peak.get("hazard", 0.0))


def _add_cross(row: dict[str, object], df: pd.DataFrame) -> None:
    row["has_cross_method"] = not df.empty
    if df.empty:
        return
    first = df.iloc[0]
    row["cross_runs_compared"] = int(first.get("runs_compared", 0))
    row["cross_mean_dominant_share"] = float(first.get("mean_dominant_share", 0.0))
    row["cross_median_dominant_share"] = float(first.get("median_dominant_share", 0.0))
    row["cross_long_run_mean_dominant_share"] = float(first.get("long_run_mean_dominant_share", 0.0))
    row["cross_shuffled_mean_dominant_share"] = float(first.get("shuffled_mean_dominant_share", 0.0))
    row["cross_dominant_share_lift_vs_shuffle"] = float(first.get("dominant_share_lift_vs_shuffle", 0.0))
    row["cross_cluster_label_coverage"] = float(first.get("cluster_label_coverage", 0.0))


def _add_synthetic(row: dict[str, object], df: pd.DataFrame) -> None:
    row["has_synthetic_recovery"] = not df.empty
    if df.empty:
        return
    first = df.iloc[0]
    row["synthetic_truth_runs"] = int(first.get("truth_runs", 0))
    row["synthetic_recovered_truth_runs"] = int(first.get("recovered_truth_runs", 0))
    row["synthetic_recovery_rate"] = float(first.get("recovery_rate", 0.0))


def _coverage_text(summary: pd.DataFrame) -> str:
    if summary.empty:
        return "- observations: `0`"
    row = summary.iloc[0]
    return (
        f"- observations: `{int(row.get('observations', 0))}`\n"
        f"- codes: `{int(row.get('codes', 0))}`\n"
        f"- dates: `{int(row.get('dates', 0))}`\n"
        f"- core_complete_observations: `{int(row.get('core_complete_observations', 0))}`"
    )


def _hs1_text(summary: pd.DataFrame) -> str:
    if summary.empty:
        return "No HS1 aggregate evidence found."
    row = summary.iloc[0]
    return (
        f"- modal_peak_ms: `{row.get('hs1_modal_peak_ms', pd.NA)}`\n"
        f"- modal_peak_share: `{float(row.get('hs1_modal_peak_share', 0.0)):.4f}`\n"
        f"- mean_all_peak_share: `{float(row.get('mean_all_peak_share', 0.0)):.4f}`\n"
        f"- mean_all_kl: `{float(row.get('mean_all_kl', 0.0)):.4f}`\n"
        f"- mean_all_uniform_p_value: `{float(row.get('mean_all_uniform_p_value', 1.0)):.4f}`"
    )


def _runs_text(summary: pd.DataFrame) -> str:
    if summary.empty:
        return "No runs aggregate evidence found."
    row = summary.iloc[0]
    return (
        f"- mean_runs: `{float(row.get('mean_runs', 0.0)):.2f}`\n"
        f"- mean_long_run_share: `{float(row.get('mean_long_run_share', 0.0)):.4f}`\n"
        f"- mean_long_message_share: `{float(row.get('mean_long_message_share', 0.0)):.4f}`\n"
        f"- mean_cancel_link_rate: `{float(row.get('mean_cancel_link_rate', row.get('mean_min_cancel_link_rate', 0.0))):.4f}`\n"
        f"- mean_runs_in_process_long: `{float(row.get('mean_mean_runs_in_process', 0.0)):.4f}`"
    )


def _quality_text(summary: pd.DataFrame) -> str:
    if summary.empty:
        return "No lifecycle quality evidence found."
    row = summary.iloc[0]
    return (
        f"- mean_conservation_failures: `{float(row.get('mean_conservation_failures', 0.0)):.4f}`\n"
        f"- max_conservation_failures: `{float(row.get('max_conservation_failures', 0.0)):.4f}`\n"
        f"- mean_cancel_ref_hit_rate: `{float(row.get('mean_cancel_ref_hit_rate', 0.0)):.4f}`\n"
        f"- mean_trade_ref_hit_rate: `{float(row.get('mean_trade_ref_hit_rate', 0.0)):.4f}`"
    )


def _validation_text(summary: pd.DataFrame) -> str:
    if summary.empty:
        return "No validation-loop evidence found."
    row = summary.iloc[0]
    return (
        f"- hazard_observations: `{int(row.get('hazard_observations', 0))}`\n"
        f"- sensitivity_observations: `{int(row.get('sensitivity_observations', 0))}`\n"
        f"- cross_method_observations: `{int(row.get('cross_method_observations', 0))}`\n"
        f"- synthetic_observations: `{int(row.get('synthetic_observations', 0))}`\n"
        f"- mean_cross_dominant_share: `{float(row.get('mean_cross_mean_dominant_share', 0.0)):.4f}`\n"
        f"- mean_cross_shuffled_dominant_share: `{float(row.get('mean_cross_shuffled_mean_dominant_share', 0.0)):.4f}`\n"
        f"- mean_cross_lift_vs_shuffle: `{float(row.get('mean_cross_dominant_share_lift_vs_shuffle', 0.0)):.4f}`\n"
        f"- mean_synthetic_recovery_rate: `{float(row.get('mean_synthetic_recovery_rate', 0.0)):.4f}`"
    )


def _cross_section_text(matrix: pd.DataFrame) -> str:
    if matrix.empty:
        return "No cross-section samples found."
    n = int(len(matrix))
    peak = _numeric(matrix, "all_peak_ms")
    peak150 = int((peak == 150).sum())
    long_share = _numeric(matrix, "long_message_share").dropna()
    rip = _numeric(matrix, "mean_runs_in_process")
    lines = [
        f"- HS1 peak_ms=150 samples: `{peak150}/{n}`",
        f"- long_message_share median: `{(float(long_share.median()) if len(long_share) else 0.0):.4f}` (H&S long-chain benchmark is 60%+; this is a scale comparison, not an alpha claim)",
    ]
    if "stratum" in matrix.columns:
        tmp = matrix.copy()
        tmp["_rip"] = rip
        med = tmp.groupby("stratum")["_rip"].median(numeric_only=True)
        parts = [f"{idx}={float(val):.4f}" for idx, val in med.items() if str(idx)]
        if parts:
            lines.append("- RunsInProcess medians by stratum: `" + " / ".join(parts) + "`")
    if "limit_hit_flag" in matrix.columns:
        for flag, part in matrix.groupby(_bool_series(matrix, "limit_hit_flag")):
            part_peak = _numeric(part, "all_peak_ms")
            part_long = _numeric(part, "long_message_share").dropna()
            lines.append(
                f"- limit_hit_flag={bool(flag)}: samples=`{len(part)}`, peak150=`{int((part_peak == 150).sum())}/{len(part)}`, "
                f"long_message_share_median=`{(float(part_long.median()) if len(part_long) else 0.0):.4f}`"
            )
    lines.append("- cross-clusterlob is disabled for this expansion until the upstream ClusterLOB degeneration is fixed.")
    return "\n".join(lines)


def _matrix_preview(matrix: pd.DataFrame) -> str:
    if matrix.empty:
        return "No samples."
    cols = [
        "code",
        "date",
        "tier",
        "stratum",
        "board",
        "limit_hit_flag",
        "events",
        "all_peak_ms",
        "runs",
        "long_message_share",
        "cancel_link_rate",
        "mean_runs_in_process",
        "core_artifacts_complete",
    ]
    have = [c for c in cols if c in matrix.columns]
    return _table_text(matrix[have].head(30))


def _read(path: Path) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame()
    return pd.read_parquet(path)


def _numeric(df: pd.DataFrame, col: str) -> pd.Series:
    if col not in df.columns:
        return pd.Series(dtype="float64")
    return pd.to_numeric(df[col], errors="coerce")


def _bool_series(df: pd.DataFrame, col: str) -> pd.Series:
    if col not in df.columns:
        return pd.Series(False, index=df.index)
    return df[col].fillna(False).astype(bool)


def _universe_by_code(path: str | Path | None) -> dict[str, dict[str, object]]:
    if path is None or not Path(path).exists():
        return {}
    try:
        data = load_expand_universe(path)
    except Exception:
        return {}
    return {normalize_code(str(stock["code"])): dict(stock) for stock in data.get("stocks", [])}


def _table_text(df: pd.DataFrame) -> str:
    try:
        return df.to_markdown(index=False)
    except ImportError:
        return df.to_string(index=False)
