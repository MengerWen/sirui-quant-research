#!/usr/bin/env python3
"""Evaluate the frozen phase bank with the shared daily IC definitions."""
from __future__ import annotations
import argparse
import calendar
import json
from pathlib import Path
import numpy as np
import pandas as pd
from run_open5m_cancel_phase_panel import (
    LABEL, atomic_json, cancel_phase_columns, validate_dates, validate_day, validate_panel,
)
from algobench.interday_count_comparison import ComparisonPeriod, daily_cross_sectional_ics, summarise_daily_ics
from algobench.cancel_phase_registry import expand_cancel_phase_specs


def factor_metadata():
    return pd.DataFrame([dict(record_id=c, short_alias=c, formal_column=c, aggregation="count")
                         for c in cancel_phase_columns()])


def evaluation_periods(days):
    days = tuple(sorted(days))
    start, end = days[0], days[-1]
    periods = []
    if start < "2026-01-01":
        periods.append(ComparisonPeriod("2024-2026Q2", start, end))
        for year in range(int(start[:4]), int(end[:4]) + 1):
            periods.append(ComparisonPeriod(str(year), max(start, f"{year}-01-01"),
                                            min(end, f"{year}-12-31")))
    periods.append(ComparisonPeriod("2026H1", "2026-01-05", "2026-06-30"))
    for year in range(int(start[:4]), int(end[:4]) + 1):
        for quarter in range(1, 5):
            month = (quarter - 1) * 3 + 1
            lo = f"{year}-{month:02}-01"
            hi = f"{year}-{month+2:02}-{calendar.monthrange(year, month+2)[1]}"
            if lo <= end and hi >= start:
                periods.append(ComparisonPeriod(f"{year}Q{quarter}", max(start, lo), min(end, hi)))
        for month in range(1, 13):
            lo = f"{year}-{month:02}-01"
            hi = f"{year}-{month:02}-{calendar.monthrange(year, month)[1]}"
            if lo <= end and hi >= start:
                periods.append(ComparisonPeriod(f"{year}-{month:02}", lo, hi))
    return tuple(periods)


def evaluate_frames(panels, labels):
    days = tuple(sorted(panels))
    if not days or set(days) != set(labels):
        raise ValueError("factor and label date inventories must match")
    metadata = factor_metadata()
    parts = []
    for day in days:
        panel = panels[day]
        validate_panel(panel, day, tuple(sorted(panel["code"])))
        label = labels[day]
        if label.duplicated(["date", "code"]).any() or set(label["date"]) != {day}:
            raise ValueError("invalid label stock-day identity")
        if set(label["code"]) != set(panel["code"]):
            raise ValueError("factor and label universes must match")
        parts.append(daily_cross_sectional_ics(panel, label, metadata, min_names=30, label_columns=(LABEL,)))
    daily = pd.concat(parts, ignore_index=True).sort_values(["date", "record_id"], kind="mergesort").reset_index(drop=True)
    summary = summarise_daily_ics(daily, periods=evaluation_periods(days), label_columns=(LABEL,))
    return daily, summary


def supplementary(panels, labels):
    columns = list(cancel_phase_columns())
    coverage, spreads = [], []
    for day, panel in sorted(panels.items()):
        merged = panel.merge(labels[day][["date", "code", LABEL]], on=["date", "code"], how="left", validate="one_to_one")
        for col in columns:
            finite = np.isfinite(merged[col])
            observed = merged.loc[finite, col]
            coverage.append(dict(date=day, formal_column=col, n=len(panel), finite_count=int(finite.sum()),
                                 finite_fraction=float(finite.mean()), cross_section_std=float(observed.std(ddof=1)),
                                 constant=bool(len(observed) and observed.nunique() == 1), all_empty=not len(observed),
                                 nearly_empty=bool(finite.mean() < .05)))
            pairs = merged[[col, LABEL]].replace([np.inf, -np.inf], np.nan).dropna()
            ranks = pairs[col].rank(method="average", pct=True)
            top, bottom = pairs.loc[ranks.gt(.9), LABEL], pairs.loc[ranks.le(.1), LABEL]
            spread = float(top.mean() - bottom.mean()) if len(top) and len(bottom) and len(pairs) >= 30 else np.nan
            spreads.append(dict(date=day, formal_column=col, top_minus_bottom_gross=spread,
                                top_count=len(top), bottom_count=len(bottom), transaction_costs_included=False))
    combined = pd.concat(list(panels.values()), ignore_index=True)[columns]
    correlation = combined.corr(min_periods=30)
    # Eigenvalues require a common complete-case matrix so it remains PSD.
    complete = combined.replace([np.inf, -np.inf], np.nan).dropna()
    active = complete.columns[complete.std(ddof=1).gt(0)]
    eigen = np.linalg.eigvalsh(complete[active].corr()) if len(complete) >= 30 and len(active) else np.array([])
    weights = np.maximum(eigen, 0)
    weights = weights / weights.sum() if weights.sum() else weights
    rank = float(np.exp(-np.sum(weights[weights > 0] * np.log(weights[weights > 0])))) if len(weights) else None
    duplicates = [[a, b] for i, a in enumerate(columns) for b in columns[i + 1:] if combined[a].equals(combined[b])]
    spread_frame = pd.DataFrame(spreads)
    spread_summary = spread_frame.groupby("formal_column")["top_minus_bottom_gross"].agg(["mean", "std", "count"]).reset_index()
    spread_summary["t_naive"] = spread_summary["mean"] / spread_summary["std"].replace(0, np.nan) * np.sqrt(spread_summary["count"])
    return pd.DataFrame(coverage), correlation, spread_frame, spread_summary, dict(
        eigenvalues=eigen.tolist(), effective_rank=rank, complete_case_count=len(complete),
        active_columns=list(active), duplicate_columns=duplicates,
        correlation_scope="pooled stock-days, pairwise available; eigenvalues use complete cases",
    )


def evaluate_run(panel_root, label_root, output, evaluation_revision=None):
    from build_open5m_intraday_labels import load_spec, validate_label
    panel_root, label_root, output = map(Path, (panel_root, label_root, output))
    run = json.loads((panel_root / "run_manifest.json").read_text())
    dates = validate_dates(run["dates"], full_history=len(run["dates"]) == 601)
    if run["status"] != "complete" or run["benchmark"]:
        raise ValueError("H1 evaluation requires a complete H1 factor run")
    if output.exists() and any(output.iterdir()):
        raise FileExistsError("evaluation root must be fresh")
    panels, labels, alignment = {}, {}, []
    spec = load_spec()
    for day in dates:
        shard = panel_root / "days" / day
        validate_day(shard)
        panels[day] = pd.read_parquet(shard / "factors.parquet")
        label_frame, label_manifest = validate_label(label_root / f"date={day}.parquet",
            day=day, codes=tuple(panels[day]["code"]), spec=spec)
        labels[day] = label_frame[["date", "code", LABEL]].copy()
        labels[day]["date"] = pd.to_datetime(labels[day]["date"]).dt.strftime("%Y-%m-%d")
        labels[day]["code"] = labels[day]["code"].astype(str).str.zfill(6)
        alignment.append(dict(date=day, factor_rows=len(panels[day]), label_rows=len(labels[day]),
            valid_labels=int(labels[day][LABEL].notna().sum()), missing_keys=0, duplicate_keys=0,
            label_spec_hash=label_manifest["label_spec_hash"]))
    daily, summary = evaluate_frames(panels, labels)
    coverage, corr, spreads, spread_summary, redundancy = supplementary(panels, labels)
    output.mkdir(parents=True, exist_ok=True)
    tables = dict(daily_ic=daily, period_summary=summary, coverage=coverage,
                  label_alignment=pd.DataFrame(alignment),
                  stability=summary[["period", "formal_column", "Rank_IC", "n_days"]].assign(direction=np.sign(summary["Rank_IC"])),
                  decile_spread=spreads, decile_spread_summary=spread_summary,
                  correlation=corr.rename_axis("formal_column").reset_index())
    for name, frame in tables.items():
        frame.to_parquet(output / f"{name}.parquet", index=False)
        frame.to_csv(output / f"{name}.csv", index=False)
    atomic_json(output / "redundancy.json", redundancy)
    atomic_json(output / "evaluation_manifest.json", {"status": "complete", "dates": list(dates),
        "revision": run["revision"], "evaluation_revision": evaluation_revision,
        "registry_hash": run["registry_hash"], "label": LABEL,
        "start": dates[0], "end": dates[-1], "day_count": len(dates),
        "periods": sorted(summary["period"].unique().tolist()),
        "label_files": [{"date": d, "path": str(label_root / f"date={d}.parquet"),
                         "sha256": __import__("run_open5m_cancel_phase_panel").file_hash(label_root / f"date={d}.parquet")} for d in dates],
        "factor_count": 24, "min_names": 30, "std_ddof": 1, "annualized": False})


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("panel-root", "label-root", "output"):
        p.add_argument("--" + key, required=True)
    evaluate_run(**vars(p.parse_args()))
