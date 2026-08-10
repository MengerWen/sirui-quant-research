#!/usr/bin/env python3
"""Re-denominate existing open-3m count factors by all valid window orders."""

from __future__ import annotations

import os

for _variable in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
):
    os.environ.setdefault(_variable, "1")

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Mapping, Sequence

import numpy as np
import pandas as pd
import pyarrow.parquet as pq


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_ROOT = REPO_ROOT / "因子" / "algobench"
if str(ALGOBENCH_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ALGOBENCH_ROOT / "src"))

from algobench.all_order_count_comparison import (  # noqa: E402
    comparison_by_denominator,
    daily_coverage_statistics,
    derive_all_order_count_panel,
    q2_coverage_attribution,
    required_source_columns,
    summarise_coverage_statistics,
    variant_factor_metadata,
)
from algobench.interday_count_comparison import (  # noqa: E402
    DEFAULT_PERIODS,
    LABEL_COLUMNS,
    daily_cross_sectional_ics,
    load_count_factor_metadata,
    summarise_daily_ics,
)


SCHEMA_VERSION = "open3m-all-window-order-count-v1"
LABEL_INTRADAY_VWAP_0944_0945 = (
    "ret_intraday_vwap_0944_0945_from_d1_0933_last"
)
TARGET_COLUMNS = (*LABEL_COLUMNS, LABEL_INTRADAY_VWAP_0944_0945)
INTRADAY_LABEL_FAMILY = "intraday_vwap_0944_0945_from_0933_v1"
DEFAULT_REGISTRY = (
    REPO_ROOT / "PLAN" / "factor_preregister_2026q2_intraday_feasibility_v4.yaml"
)
EXPECTED_PERIOD_DAYS = {
    "2026q2": 60,
    "2026_to_20260731": 131,
    "2025_to_20260731": 364,
}


def run_comparison(
    *,
    source_root: str | Path,
    labels_path: str | Path,
    output_root: str | Path,
    registry_path: str | Path = DEFAULT_REGISTRY,
    scratch_root: str | Path | None = None,
    compute_workers: int = 16,
    persist_workers: int = 4,
) -> Path:
    """Run the diagnostic-only derivation and requested three-period comparison."""

    started = time.perf_counter()
    if compute_workers < 1 or persist_workers < 1:
        raise ValueError("worker counts must be positive")
    source = _resolve_algobench_root(source_root)
    labels_file = Path(labels_path).expanduser().resolve()
    output = Path(output_root).expanduser().resolve()
    registry = Path(registry_path).expanduser().resolve()
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"output root must be fresh: {output}")
    output.mkdir(parents=True, exist_ok=True)

    factor_meta = load_count_factor_metadata(registry)
    if len(factor_meta) != 55:
        raise ValueError(f"expected 55 count factors, got {len(factor_meta)}")
    variants = variant_factor_metadata(
        factor_meta, variants=("c_cond", "c_all", "coverage_count")
    )
    source_columns = required_source_columns(factor_meta)
    panel_shards = _dated_shards(source / "panel_win0930_0933" / "shards")
    if len(panel_shards) != EXPECTED_PERIOD_DAYS["2025_to_20260731"]:
        raise ValueError(f"expected 364 source panel days, got {len(panel_shards)}")
    _validate_source_schemas(panel_shards, source_columns)
    intraday_label_shards = _dated_shards(
        source / "intraday_labels" / INTRADAY_LABEL_FAMILY / "shards"
    )
    if set(intraday_label_shards) != set(panel_shards):
        missing = sorted(set(panel_shards).difference(intraday_label_shards))
        extra = sorted(set(intraday_label_shards).difference(panel_shards))
        raise ValueError(
            f"intraday label inventory mismatch: missing={missing[:5]} extra={extra[:5]}"
        )
    _validate_intraday_label_schemas(intraday_label_shards)

    labels = pd.read_parquet(labels_file, columns=["code", "date", *LABEL_COLUMNS])
    labels["code"] = labels["code"].astype(str).str.zfill(6)
    labels["date"] = _normalise_dates(labels["date"])
    if labels.duplicated(["code", "date"]).any():
        raise ValueError("label table contains duplicate stock-day keys")
    missing_label_dates = sorted(set(panel_shards).difference(labels["date"].unique()))
    if missing_label_dates:
        raise ValueError(f"label table lacks panel dates: {missing_label_dates[:5]}")
    _validate_period_dates(tuple(panel_shards))

    run_scratch = _prepare_scratch(scratch_root, output.name)
    local_shards = run_scratch / "derived_daily"
    local_shards.mkdir(parents=True, exist_ok=True)
    grouped_labels = {
        str(day): frame.copy() for day, frame in labels.groupby("date", sort=False)
    }

    print(
        f"deriving 55 c_cond/c_all/coverage panels for {len(panel_shards)} days "
        f"with {compute_workers} processes; raw L2 reads=0",
        flush=True,
    )
    daily_ic_parts: list[pd.DataFrame] = []
    daily_coverage_parts: list[pd.DataFrame] = []
    audits: list[dict[str, object]] = []
    with ProcessPoolExecutor(max_workers=compute_workers) as pool:
        futures = {
            pool.submit(
                _derive_one_day,
                day,
                str(path),
                grouped_labels[day],
                str(intraday_label_shards[day]),
                factor_meta,
                variants,
                source_columns,
                str(local_shards / f"date={day}.parquet"),
            ): day
            for day, path in panel_shards.items()
        }
        for done, future in enumerate(as_completed(futures), start=1):
            payload = future.result()
            daily_ic_parts.append(payload["daily_ic"])
            daily_coverage_parts.append(payload["daily_coverage"])
            audits.append(payload["audit"])
            if done % 20 == 0 or done == len(futures):
                print(f"derived + IC {done}/{len(futures)}", flush=True)

    daily_ic = pd.concat(daily_ic_parts, ignore_index=True).sort_values(
        ["date", "label", "record_id"], kind="mergesort"
    ).reset_index(drop=True)
    daily_coverage = pd.concat(daily_coverage_parts, ignore_index=True).sort_values(
        ["date", "base_record_id"], kind="mergesort"
    ).reset_index(drop=True)
    derivation_audit = pd.DataFrame(audits).sort_values("date", kind="mergesort")

    print(
        f"persisting derived panel as monthly shards with {persist_workers} writers",
        flush=True,
    )
    derived_manifest = _persist_monthly_panel(
        local_shards=local_shards,
        output_root=output / "derived_panel",
        workers=persist_workers,
    )

    summary = summarise_daily_ics(daily_ic, label_columns=TARGET_COLUMNS)
    summary = summary.merge(
        variants.loc[
            :,
            [
                "record_id",
                "base_record_id",
                "base_short_alias",
                "factor_variant",
                "denominator_column",
                "interpretation",
            ],
        ],
        on="record_id",
        how="left",
        validate="many_to_one",
    )
    _validate_metric_adjacency(summary)
    count_summary = summary.loc[
        summary["factor_variant"].isin(["c_cond", "c_all"])
    ].reset_index(drop=True)
    coverage_ic_summary = summary.loc[
        summary["factor_variant"].eq("coverage_count")
    ].reset_index(drop=True)
    coverage_summary = summarise_coverage_statistics(daily_coverage)
    denominator_comparison = comparison_by_denominator(count_summary, coverage_summary)
    attribution = q2_coverage_attribution(denominator_comparison)

    valid_ids = set(
        factor_meta.loc[
            ~factor_meta["short_alias"].astype(str).eq("c04_oneshot_c"), "record_id"
        ].astype(str)
    )
    if len(valid_ids) != 54:
        raise ValueError(f"expected 54 preregistered research factors, got {len(valid_ids)}")
    invalid_ids = sorted(set(factor_meta["record_id"]).difference(valid_ids))
    if invalid_ids != ["ctrl04_default_v1_count"]:
        raise ValueError(f"unexpected invalid factor inventory: {invalid_ids}")
    count_summary_valid = count_summary.loc[
        count_summary["base_record_id"].isin(valid_ids)
    ].reset_index(drop=True)
    denominator_comparison_valid = denominator_comparison.loc[
        denominator_comparison["base_record_id"].isin(valid_ids)
    ].reset_index(drop=True)
    attribution_valid = attribution.loc[
        attribution["base_record_id"].isin(valid_ids)
    ].reset_index(drop=True)
    attribution_overview = _attribution_overview(attribution_valid)

    _validate_outputs(
        factor_meta=factor_meta,
        variants=variants,
        daily_ic=daily_ic,
        count_summary=count_summary,
        coverage_summary=coverage_summary,
        denominator_comparison=denominator_comparison,
        audits=derivation_audit,
    )

    results = output / "results"
    coverage_root = output / "coverage"
    audit_root = output / "audits"
    _atomic_write_parquet(daily_ic, results / "daily_ic_all_variants.parquet")
    _atomic_write_parquet(count_summary, results / "comparison_table_long_all_55.parquet")
    _atomic_write_csv(count_summary, results / "comparison_table_long_all_55.csv")
    _atomic_write_csv(count_summary_valid, results / "comparison_table_long_valid_54.csv")
    _atomic_write_parquet(
        denominator_comparison,
        results / "comparison_by_denominator_all_55.parquet",
    )
    _atomic_write_csv(
        denominator_comparison,
        results / "comparison_by_denominator_all_55.csv",
    )
    _atomic_write_csv(
        denominator_comparison_valid,
        results / "comparison_by_denominator_valid_54.csv",
    )
    _atomic_write_csv(attribution, results / "q2_coverage_attribution_all_55.csv")
    _atomic_write_csv(attribution_valid, results / "q2_coverage_attribution_valid_54.csv")
    _atomic_write_csv(attribution_overview, results / "q2_coverage_attribution_overview.csv")
    _atomic_write_parquet(daily_coverage, coverage_root / "daily_coverage_statistics.parquet")
    _atomic_write_csv(coverage_summary, coverage_root / "coverage_summary.csv")
    _atomic_write_csv(coverage_ic_summary, coverage_root / "coverage_ic_summary.csv")
    _atomic_write_csv(derivation_audit, audit_root / "derivation_by_date.csv")
    _atomic_write_json(derived_manifest, audit_root / "derived_panel_manifest.json")
    _atomic_write_csv(variants, audit_root / "derived_factor_dictionary.csv")

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_seconds": time.perf_counter() - started,
        "git_revision": _git_revision(),
        "source_algobench_root": str(source),
        "source_labels": {
            "interday_d2_open_and_open3m_vwap": str(labels_file),
            "intraday_vwap0944_0945_shards": str(
                source / "intraday_labels" / INTRADAY_LABEL_FAMILY / "shards"
            ),
        },
        "registry": str(registry),
        "source_panel_read": True,
        "raw_l2_read": False,
        "order_lifecycle_recomputed": False,
        "scorer_recomputed": False,
        "factor_count_total": 55,
        "factor_count_valid_ic": 54,
        "invalid_ic_base_record_ids": invalid_ids,
        "c04_exclusion_rule": (
            "explicit preregistered research exclusion: c04_oneshot_c has no "
            "economically usable cross-sectional IC; not inferred from occasional non-null days"
        ),
        "factor_variants": ["c_cond", "c_all", "coverage_count"],
        "primary_research_variant": "c_all",
        "primary_interpretation": (
            "observable algorithm-trace share among all valid deduplicated new orders; "
            "proxy/lower bound, not true algorithmic-order share"
        ),
        "formulae": {
            "c_cond": "activity_count / determinable_total_count",
            "c_all": "activity_count / window_total_count",
            "coverage_count": "determinable_total_count / window_total_count",
            "identity": "c_all = c_cond * coverage_count",
        },
        "window_total_count_semantics": {
            "window": "[09:30,09:33)",
            "population": "all valid deduplicated new order submissions",
            "trades_and_cancels_counted_as_new_orders": False,
            "source_code_audit": [
                "formal_aggregation.AggregationContext.from_lifecycle requires unique order_id",
                "event_prestate._order_eligibility sets non-order action legs ineligible",
                "window_total_count is count_nonzero(count_eligible_pre)",
            ],
        },
        "metric_definitions": {
            "IC": "mean daily cross-sectional Pearson IC; identical to mean_pearson",
            "Rank_IC": "mean daily cross-sectional Spearman IC",
            "ICIR": "mean daily Rank_IC / sample std daily Rank_IC; unannualized",
        },
        "periods": [
            {**period.__dict__, "trading_days": EXPECTED_PERIOD_DAYS[period.period_id]}
            for period in DEFAULT_PERIODS
        ],
        "labels": list(TARGET_COLUMNS),
        "compute_workers": compute_workers,
        "persist_workers": persist_workers,
        "source_columns_read": len(source_columns),
        "daily_ic_rows": len(daily_ic),
        "comparison_long_rows": len(count_summary),
        "comparison_valid_54_rows": len(count_summary_valid),
        "denominator_comparison_rows": len(denominator_comparison),
        "derived_panel": derived_manifest,
        "identity_audit": _aggregate_identity_audit(derivation_audit),
        "files": {
            "main_comparison_valid_54": str(
                results / "comparison_by_denominator_valid_54.csv"
            ),
            "long_comparison_valid_54": str(
                results / "comparison_table_long_valid_54.csv"
            ),
            "q2_coverage_attribution": str(
                results / "q2_coverage_attribution_valid_54.csv"
            ),
            "q2_coverage_overview": str(
                results / "q2_coverage_attribution_overview.csv"
            ),
            "coverage_summary": str(coverage_root / "coverage_summary.csv"),
            "coverage_ic_summary": str(coverage_root / "coverage_ic_summary.csv"),
            "derived_factor_dictionary": str(
                audit_root / "derived_factor_dictionary.csv"
            ),
        },
    }
    _atomic_write_json(manifest, output / "run_manifest.json")
    _atomic_write_text(output / "README.md", _render_readme(manifest, attribution_overview))
    _atomic_write_text(output / "COMPLETE", manifest["created_at"] + "\n")
    print(json.dumps(manifest, ensure_ascii=False, indent=2), flush=True)
    shutil.rmtree(run_scratch, ignore_errors=True)
    return output


def _derive_one_day(
    day: str,
    panel_path: str,
    labels_day: pd.DataFrame,
    intraday_label_path: str,
    factor_meta: pd.DataFrame,
    variants: pd.DataFrame,
    source_columns: Sequence[str],
    destination: str,
) -> dict[str, object]:
    panel = pd.read_parquet(panel_path, columns=list(source_columns))
    panel["code"] = panel["code"].astype(str).str.zfill(6)
    panel["date"] = _normalise_dates(panel["date"])
    if panel["date"].nunique() != 1 or str(panel["date"].iloc[0]) != day:
        raise ValueError(f"source shard date mismatch: {day}")
    derived, audit = derive_all_order_count_panel(panel, factor_meta)
    labels_day = labels_day.copy()
    labels_day["code"] = labels_day["code"].astype(str).str.zfill(6)
    labels_day["date"] = _normalise_dates(labels_day["date"])
    intraday = pd.read_parquet(
        intraday_label_path,
        columns=["code", "date", LABEL_INTRADAY_VWAP_0944_0945],
    )
    intraday["code"] = intraday["code"].astype(str).str.zfill(6)
    intraday["date"] = _normalise_dates(intraday["date"])
    if intraday.duplicated(["code", "date"]).any():
        raise ValueError(f"intraday label shard contains duplicate keys: {day}")
    labels_day = labels_day.merge(
        intraday,
        on=["code", "date"],
        how="left",
        validate="one_to_one",
    )
    daily_ic = daily_cross_sectional_ics(
        derived,
        labels_day,
        variants,
        label_columns=TARGET_COLUMNS,
    )
    daily_coverage = daily_coverage_statistics(derived, factor_meta)
    _atomic_write_parquet(derived, Path(destination))
    audit["date"] = day
    audit["source_rows"] = int(len(panel))
    audit["output_rows"] = int(len(derived))
    audit["output_columns"] = int(len(derived.columns))
    return {
        "daily_ic": daily_ic,
        "daily_coverage": daily_coverage,
        "audit": audit,
    }


def _persist_monthly_panel(
    *,
    local_shards: Path,
    output_root: Path,
    workers: int,
) -> dict[str, object]:
    shards = _dated_shards(local_shards)
    months: dict[str, list[str]] = {}
    for day in shards:
        months.setdefault(day[:7], []).append(day)
    manifests: list[dict[str, object]] = []
    with ProcessPoolExecutor(max_workers=min(workers, len(months))) as pool:
        futures = {
            pool.submit(
                _persist_one_month,
                month,
                days,
                {day: str(shards[day]) for day in days},
                str(output_root / f"month={month}.parquet"),
            ): month
            for month, days in months.items()
        }
        for future in as_completed(futures):
            manifests.append(future.result())
    manifests.sort(key=lambda item: str(item["month"]))
    return {
        "format": "monthly parquet shards",
        "months": len(manifests),
        "days": sum(int(item["days"]) for item in manifests),
        "rows": sum(int(item["rows"]) for item in manifests),
        "columns": sorted({int(item["columns"]) for item in manifests}),
        "shards": manifests,
    }


def _persist_one_month(
    month: str,
    days: Sequence[str],
    paths: Mapping[str, str],
    destination: str,
) -> dict[str, object]:
    frame = pd.concat(
        [pd.read_parquet(paths[day]) for day in sorted(days)],
        ignore_index=True,
    ).sort_values(["date", "code"], kind="mergesort")
    path = Path(destination)
    _atomic_write_parquet(frame, path)
    return {
        "month": month,
        "days": len(days),
        "rows": len(frame),
        "columns": len(frame.columns),
        "path": str(path),
        "sha256": _sha256_file(path),
    }


def _attribution_overview(attribution: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    groups: list[tuple[str, pd.DataFrame]] = [("all_labels", attribution)]
    groups.extend((str(label), group) for label, group in attribution.groupby("label"))
    for label, group in groups:
        x = pd.to_numeric(group["coverage_mean_q2_minus_full"], errors="coerce")
        for metric in ("IC", "Rank_IC", "ICIR"):
            cond = pd.to_numeric(
                group[f"q2_vs_full_premium_{metric}_c_cond"], errors="coerce"
            )
            all_order = pd.to_numeric(
                group[f"q2_vs_full_premium_{metric}_c_all"], errors="coerce"
            )
            effect = pd.to_numeric(group[f"coverage_attribution_{metric}"], errors="coerce")
            valid = x.notna() & effect.notna()
            reinforces = (
                np.sign(cond) == np.sign(all_order)
            ) & (np.abs(all_order) > np.abs(cond))
            rows.append(
                {
                    "label": label,
                    "metric": metric,
                    "factors": int(effect.notna().sum()),
                    "median_q2_premium_c_cond": float(cond.median()),
                    "median_q2_premium_c_all": float(all_order.median()),
                    "median_coverage_attribution": float(effect.median()),
                    "mean_coverage_attribution": float(effect.mean()),
                    "coverage_gap_effect_pearson": (
                        float(x[valid].corr(effect[valid], method="pearson"))
                        if valid.sum() >= 3
                        else np.nan
                    ),
                    "coverage_gap_effect_spearman": (
                        float(x[valid].corr(effect[valid], method="spearman"))
                        if valid.sum() >= 3
                        else np.nan
                    ),
                    "reinforces_q2_premium_share": float(reinforces.mean()),
                    "weakens_q2_premium_share": float((np.abs(all_order) < np.abs(cond)).mean()),
                }
            )
    return pd.DataFrame(rows)


def _validate_outputs(
    *,
    factor_meta: pd.DataFrame,
    variants: pd.DataFrame,
    daily_ic: pd.DataFrame,
    count_summary: pd.DataFrame,
    coverage_summary: pd.DataFrame,
    denominator_comparison: pd.DataFrame,
    audits: pd.DataFrame,
) -> None:
    expected_daily = len(audits) * len(variants) * len(TARGET_COLUMNS)
    if len(daily_ic) != expected_daily:
        raise ValueError(f"daily IC row mismatch: {len(daily_ic)} != {expected_daily}")
    expected_long = len(DEFAULT_PERIODS) * len(factor_meta) * 2 * len(TARGET_COLUMNS)
    if len(count_summary) != expected_long:
        raise ValueError(f"long summary row mismatch: {len(count_summary)} != {expected_long}")
    expected_coverage = len(DEFAULT_PERIODS) * len(factor_meta)
    if len(coverage_summary) != expected_coverage:
        raise ValueError("coverage summary row mismatch")
    expected_comparison = len(DEFAULT_PERIODS) * len(factor_meta) * len(TARGET_COLUMNS)
    if len(denominator_comparison) != expected_comparison:
        raise ValueError("denominator comparison row mismatch")
    if not audits["window_total_count_unified"].all():
        raise ValueError("window_total_count is not unified across factors")
    for left, right in (
        ("IC", "mean_pearson"),
        ("Rank_IC", "mean_rank_ic"),
        ("ICIR", "icir_raw"),
    ):
        if not np.allclose(count_summary[left], count_summary[right], equal_nan=True):
            raise ValueError(f"metric alias mismatch: {left} != {right}")


def _validate_metric_adjacency(summary: pd.DataFrame) -> None:
    columns = summary.columns.tolist()
    offset = columns.index("IC")
    if columns[offset : offset + 3] != ["IC", "Rank_IC", "ICIR"]:
        raise ValueError("IC, Rank_IC and ICIR must be adjacent")


def _validate_period_dates(dates: Sequence[str]) -> None:
    values = pd.Series(sorted(set(dates)), dtype="string")
    for period in DEFAULT_PERIODS:
        count = int(values.between(period.start, period.end).sum())
        expected = EXPECTED_PERIOD_DAYS[period.period_id]
        if count != expected:
            raise ValueError(f"{period.period_id} day count {count} != {expected}")


def _validate_source_schemas(
    shards: Mapping[str, Path], source_columns: Sequence[str]
) -> None:
    required = set(source_columns)
    probes = (min(shards), sorted(shards)[len(shards) // 2], max(shards))
    for day in probes:
        columns = set(pq.ParquetFile(shards[day]).schema_arrow.names)
        missing = sorted(required.difference(columns))
        if missing:
            raise ValueError(f"source panel {day} missing columns: {missing[:5]}")


def _validate_intraday_label_schemas(shards: Mapping[str, Path]) -> None:
    required = {"code", "date", LABEL_INTRADAY_VWAP_0944_0945}
    probes = (min(shards), sorted(shards)[len(shards) // 2], max(shards))
    for day in probes:
        columns = set(pq.ParquetFile(shards[day]).schema_arrow.names)
        missing = sorted(required.difference(columns))
        if missing:
            raise ValueError(f"intraday label shard {day} missing columns: {missing}")


def _aggregate_identity_audit(audits: pd.DataFrame) -> dict[str, object]:
    maxima: dict[str, float] = {}
    for value in audits["max_abs_identity_error"]:
        for key, number in dict(value).items():
            maxima[key] = max(maxima.get(key, 0.0), float(number))
    return {
        "days": int(len(audits)),
        "window_total_count_unified_all_days": bool(
            audits["window_total_count_unified"].all()
        ),
        "max_abs_identity_error": maxima,
        "zero_determinable_positive_window_factor_rows": int(
            audits["zero_determinable_positive_window_factor_rows"].sum()
        ),
    }


def _render_readme(
    manifest: Mapping[str, object], overview: pd.DataFrame
) -> str:
    lines = [
        "# Open3m 全部新委托分母口径对照",
        "",
        "- 主口径 `_c_all = activity_count / window_total_count`，表示全部有效去重新委托中的可识别算法痕迹代理/下界，不是真实算法订单占比。",
        "- 对照口径 `_c_cond = activity_count / determinable_total_count`保留；同时保留每个因子的 `coverage_count`。",
        "- 全过程只读现有 panel 诊断列与现有隔日标签；原始 L2、订单生命周期和 scorer 读取/重算次数均为 0。",
        "- target 共三个：D2 open、D2 09:30–09:33 VWAP，以及复用现有标签分片的 D1 09:44–09:45 VWAP。",
        "- 55 个 count 因子保留在派生面板；正式 IC 对照表为 54 个，排除没有有效横截面 IC 的 c04。",
        "- `IC`、`Rank_IC`、`ICIR` 在长表中相邻；ICIR 为未年化的 mean(daily Rank IC)/std(daily Rank IC)。",
        "",
        "## 主要文件",
        "",
        "- `results/comparison_by_denominator_valid_54.csv`：同一行对照 cond/all 的 IC、Rank_IC、ICIR 及 coverage。",
        "- `results/comparison_table_long_valid_54.csv`：长表，适合筛选和作图。",
        "- `results/q2_coverage_attribution_valid_54.csv`：Q2 相对长期的异常在换分母前后如何变化。",
        "- `coverage/coverage_summary.csv`与 `coverage/coverage_ic_summary.csv`：coverage 水平及 coverage 本身对 target 的 IC。",
        "- `derived_panel/month=YYYY-MM.parquet`：不覆盖原面板的新派生面板。",
        "",
        "## Coverage 归因概览",
        "",
    ]
    for row in overview.loc[overview["metric"].eq("Rank_IC")].itertuples(index=False):
        lines.append(
            f"- {row.label}: coverage 变化与 Q2 Rank_IC 分母效应的 Spearman "
            f"= {row.coverage_gap_effect_spearman:.4f}；强化 Q2 premium 的因子占比 "
            f"= {row.reinforces_q2_premium_share:.2%}。"
        )
    lines.extend(
        [
            "",
            f"运行用时：{float(manifest['elapsed_seconds']):.2f} 秒。",
            "",
        ]
    )
    return "\n".join(lines)


def _prepare_scratch(value: str | Path | None, run_name: str) -> Path:
    if value is None:
        base = Path(tempfile.gettempdir()) / "sirui-open3m-all-order-count"
    else:
        base = Path(value).expanduser().resolve()
    path = base / run_name
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=False)
    return path


def _normalise_dates(values: pd.Series) -> pd.Series:
    return pd.to_datetime(values, errors="raise").dt.date.astype(str)


def _dated_shards(root: Path) -> dict[str, Path]:
    return {
        path.stem.removeprefix("date="): path
        for path in sorted(root.glob("date=*.parquet"))
    }


def _resolve_algobench_root(value: str | Path) -> Path:
    path = Path(value).expanduser().resolve()
    candidate = path / "algobench"
    return candidate if candidate.is_dir() else path


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    frame.to_parquet(temporary, index=False)
    temporary.replace(path)


def _atomic_write_csv(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    frame.to_csv(temporary, index=False, encoding="utf-8-sig")
    temporary.replace(path)


def _atomic_write_json(payload: Mapping[str, object], path: Path) -> None:
    _atomic_write_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )


def _atomic_write_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(value, encoding="utf-8")
    temporary.replace(path)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git_revision() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--labels", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    parser.add_argument("--scratch-root")
    parser.add_argument(
        "--compute-workers",
        type=int,
        default=int(os.getenv("SIRUI_COMPUTE_WORKERS", "16")),
    )
    parser.add_argument("--persist-workers", type=int, default=4)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    run_comparison(
        source_root=args.source_root,
        labels_path=args.labels,
        output_root=args.output_root,
        registry_path=args.registry,
        scratch_root=args.scratch_root,
        compute_workers=args.compute_workers,
        persist_workers=args.persist_workers,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
