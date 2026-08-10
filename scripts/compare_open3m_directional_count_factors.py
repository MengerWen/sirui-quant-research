#!/usr/bin/env python3
"""Compute five directional open-3m count variants for two fixed 2026 periods."""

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

from algobench.directional_count_comparison import (  # noqa: E402
    DIRECTIONAL_VARIANTS,
    daily_side_statistics,
    derive_directional_count_panel,
    directional_factor_metadata,
    required_directional_source_columns,
)
from algobench.interday_count_comparison import (  # noqa: E402
    ComparisonPeriod,
    LABEL_COLUMNS,
    daily_cross_sectional_ics,
    load_count_factor_metadata,
    summarise_daily_ics,
)


SCHEMA_VERSION = "open3m-directional-count-v1"
LABEL_INTRADAY = "ret_intraday_vwap_0944_0945_from_d1_0933_last"
TARGET_COLUMNS = (*LABEL_COLUMNS, LABEL_INTRADAY)
INTRADAY_LABEL_FAMILY = "intraday_vwap_0944_0945_from_0933_v1"
PERIODS = (
    ComparisonPeriod("2026q2", "2026-04-01", "2026-06-30"),
    ComparisonPeriod("2026_to_20260701", "2026-01-05", "2026-07-01"),
)
EXPECTED_PERIOD_DAYS = {"2026q2": 60, "2026_to_20260701": 110}
DEFAULT_REGISTRY = (
    REPO_ROOT / "PLAN" / "factor_preregister_2026q2_intraday_feasibility_v4.yaml"
)
SCRATCH_MARKER = ".sirui-directional-count-scratch"


def run_comparison(
    *,
    source_root: str | Path,
    interday_labels_path: str | Path,
    intraday_labels_root: str | Path,
    output_root: str | Path,
    registry_path: str | Path = DEFAULT_REGISTRY,
    scratch_root: str | Path | None = None,
    compute_workers: int = 16,
    persist_workers: int = 4,
) -> Path:
    started = time.perf_counter()
    if compute_workers < 1 or persist_workers < 1:
        raise ValueError("worker counts must be positive")
    source = _resolve_algobench_root(source_root)
    intraday_source = _resolve_algobench_root(intraday_labels_root)
    interday_file = Path(interday_labels_path).expanduser().resolve()
    output = Path(output_root).expanduser().resolve()
    registry = Path(registry_path).expanduser().resolve()
    git_provenance = _git_provenance()
    code_sha256 = _provenance_hashes(registry)
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"output root must be fresh: {output}")
    output.mkdir(parents=True, exist_ok=True)

    factor_meta = load_count_factor_metadata(registry)
    if len(factor_meta) != 55:
        raise ValueError(f"expected 55 count factors, got {len(factor_meta)}")
    variants = directional_factor_metadata(factor_meta)
    if len(variants) != 275:
        raise ValueError(f"expected 275 factor variants, got {len(variants)}")
    source_columns = required_directional_source_columns(factor_meta)

    panel_shards = _dated_shards(source / "panel_win0930_0933" / "shards")
    panel_shards = {
        day: path
        for day, path in panel_shards.items()
        if PERIODS[1].start <= day <= PERIODS[1].end
    }
    _validate_period_dates(tuple(panel_shards))
    _validate_schemas(panel_shards, source_columns, "directional panel")

    intraday_shards = _dated_shards(
        intraday_source
        / "intraday_labels"
        / INTRADAY_LABEL_FAMILY
        / "shards"
    )
    missing_intraday = sorted(set(panel_shards).difference(intraday_shards))
    if missing_intraday:
        raise ValueError(f"missing intraday label dates: {missing_intraday[:5]}")
    intraday_shards = {day: intraday_shards[day] for day in panel_shards}
    _validate_schemas(
        intraday_shards,
        ["code", "date", LABEL_INTRADAY],
        "intraday labels",
    )

    labels = pd.read_parquet(
        interday_file, columns=["code", "date", *LABEL_COLUMNS]
    )
    labels["code"] = labels["code"].astype(str).str.zfill(6)
    labels["date"] = _normalise_dates(labels["date"])
    labels = labels.loc[labels["date"].isin(panel_shards)].copy()
    if labels.duplicated(["code", "date"]).any():
        raise ValueError("interday labels contain duplicate stock-day keys")
    missing_labels = sorted(set(panel_shards).difference(labels["date"].unique()))
    if missing_labels:
        raise ValueError(f"missing interday label dates: {missing_labels[:5]}")
    grouped_labels = {
        str(day): frame.copy() for day, frame in labels.groupby("date", sort=False)
    }

    run_scratch = _prepare_scratch(scratch_root, output.name)
    local_shards = run_scratch / "derived_daily"
    local_shards.mkdir(parents=True, exist_ok=True)
    print(
        f"deriving 55 x 5 directional factors for {len(panel_shards)} days "
        f"with {compute_workers} processes",
        flush=True,
    )
    daily_parts: list[pd.DataFrame] = []
    side_parts: list[pd.DataFrame] = []
    audits: list[dict[str, object]] = []
    with ProcessPoolExecutor(max_workers=compute_workers) as pool:
        futures = {
            pool.submit(
                _derive_one_day,
                day,
                str(path),
                grouped_labels[day],
                str(intraday_shards[day]),
                factor_meta,
                variants,
                source_columns,
                str(local_shards / f"date={day}.parquet"),
            ): day
            for day, path in panel_shards.items()
        }
        for done, future in enumerate(as_completed(futures), start=1):
            payload = future.result()
            daily_parts.append(payload["daily_ic"])
            side_parts.append(payload["daily_side"])
            audits.append(payload["audit"])
            if done % 10 == 0 or done == len(futures):
                print(f"derived + IC {done}/{len(futures)}", flush=True)

    daily_ic = pd.concat(daily_parts, ignore_index=True).sort_values(
        ["date", "label", "record_id"], kind="mergesort"
    ).reset_index(drop=True)
    daily_side = pd.concat(side_parts, ignore_index=True).sort_values(
        ["date", "base_record_id"], kind="mergesort"
    ).reset_index(drop=True)
    derivation_audit = pd.DataFrame(audits).sort_values("date", kind="mergesort")
    summary = summarise_daily_ics(
        daily_ic, periods=PERIODS, label_columns=TARGET_COLUMNS
    ).merge(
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
    side_summary = _summarise_side_statistics(daily_side)
    wide = _wide_comparison(summary)

    valid_base_ids = set(
        factor_meta.loc[
            ~factor_meta["short_alias"].astype(str).eq("c04_oneshot_c"),
            "record_id",
        ].astype(str)
    )
    if len(valid_base_ids) != 54:
        raise ValueError("expected 54 usable base factors after excluding c04")
    summary_valid = summary.loc[summary["base_record_id"].isin(valid_base_ids)].copy()
    wide_valid = wide.loc[wide["base_record_id"].isin(valid_base_ids)].copy()
    _validate_outputs(
        daily_ic=daily_ic,
        summary=summary,
        summary_valid=summary_valid,
        wide=wide,
        wide_valid=wide_valid,
        derivation_audit=derivation_audit,
    )

    print(
        f"persisting directional panel as monthly shards with {persist_workers} writers",
        flush=True,
    )
    derived_manifest = _persist_monthly_panel(
        local_shards, output / "derived_panel", persist_workers
    )
    results = output / "results"
    audits_root = output / "audits"
    _write_both(daily_ic, results / "daily_ic_all_55_5variants_3targets")
    _write_both(summary, results / "comparison_table_long_all_55")
    _write_both(summary_valid, results / "comparison_table_long_valid_54")
    _write_both(wide, results / "comparison_table_wide_all_55")
    _write_both(wide_valid, results / "comparison_table_wide_valid_54")
    _write_both(daily_side, audits_root / "daily_side_statistics")
    _write_both(side_summary, audits_root / "side_summary_by_period")
    _atomic_write_csv(variants, audits_root / "directional_factor_dictionary.csv")
    _atomic_write_csv(derivation_audit, audits_root / "derivation_by_date.csv")

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_seconds": time.perf_counter() - started,
        "git_revision": git_provenance["revision"],
        "git_provenance": git_provenance,
        "source_algobench_root": str(source),
        "source_interday_labels": str(interday_file),
        "source_intraday_labels_root": str(intraday_source),
        "registry": str(registry),
        "factor_count": 55,
        "valid_factor_count": 54,
        "variants": list(DIRECTIONAL_VARIANTS),
        "targets": list(TARGET_COLUMNS),
        "periods": [
            {**period.__dict__, "trading_days": EXPECTED_PERIOD_DAYS[period.period_id]}
            for period in PERIODS
        ],
        "formulae": {
            "total": "(B + S) / N",
            "buy": "B / N",
            "sell": "S / N",
            "signed_trace": "(B - S) / N",
            "one_sidedness": "abs(B - S) / (B + S), defined only if B + S > 0",
            "N": "all valid deduplicated new orders in [09:30,09:33)",
        },
        "interpretation": (
            "B and S are final capped observable trace-score mass by new-order side; "
            "they are proxies/lower bounds, not true algorithm-order counts"
        ),
        "metric_definitions": {
            "IC": "mean daily cross-sectional Pearson IC (mean_pearson)",
            "Rank_IC": "mean daily cross-sectional Spearman IC",
            "ICIR": "mean daily Rank IC / sample std daily Rank IC; unannualized",
        },
        "multivariate_tests_run": False,
        "two_dimensional_tests_run": False,
        "compute_workers": compute_workers,
        "persist_workers": persist_workers,
        "daily_ic_rows": len(daily_ic),
        "comparison_rows_all_55": len(summary),
        "comparison_rows_valid_54": len(summary_valid),
        "identity_audit": _aggregate_identity_audit(derivation_audit),
        "derived_panel": derived_manifest,
        "code_and_config_sha256": code_sha256,
    }
    _atomic_write_json(manifest, output / "run_manifest.json")
    _atomic_write_text(output / "COMPLETE", manifest["created_at"] + "\n")
    _remove_owned_scratch(run_scratch)
    print(json.dumps(manifest, ensure_ascii=False, indent=2), flush=True)
    return output


def _derive_one_day(
    day: str,
    panel_path: str,
    interday_labels: pd.DataFrame,
    intraday_path: str,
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
    derived, audit = derive_directional_count_panel(panel, factor_meta)
    labels = interday_labels.copy()
    labels["date"] = _normalise_dates(labels["date"])
    intraday = pd.read_parquet(
        intraday_path, columns=["code", "date", LABEL_INTRADAY]
    )
    intraday["code"] = intraday["code"].astype(str).str.zfill(6)
    intraday["date"] = _normalise_dates(intraday["date"])
    labels = labels.merge(
        intraday, on=["code", "date"], how="left", validate="one_to_one"
    )
    daily_ic = daily_cross_sectional_ics(
        derived, labels, variants, label_columns=TARGET_COLUMNS
    )
    daily_side = daily_side_statistics(panel, factor_meta)
    _atomic_write_parquet(derived, Path(destination))
    audit.update({"date": day, "source_rows": len(panel), "output_rows": len(derived)})
    return {"daily_ic": daily_ic, "daily_side": daily_side, "audit": audit}


def _summarise_side_statistics(daily: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    sum_columns = [
        "activity_count_buy_sum",
        "activity_count_sell_sum",
        "positive_activity_order_count_buy_sum",
        "positive_activity_order_count_sell_sum",
        "determinable_total_count_buy_sum",
        "determinable_total_count_sell_sum",
        "window_total_count_buy_sum",
        "window_total_count_sell_sum",
        "unknown_activity_count_sum",
        "unknown_window_total_count_sum",
    ]
    for period in PERIODS:
        selected = daily.loc[daily["date"].between(period.start, period.end)]
        for keys, group in selected.groupby(
            ["base_record_id", "base_short_alias"], sort=False
        ):
            values = {column: float(group[column].sum()) for column in sum_columns}
            wb = values["window_total_count_buy_sum"]
            ws = values["window_total_count_sell_sum"]
            db = values["determinable_total_count_buy_sum"]
            ds = values["determinable_total_count_sell_sum"]
            rows.append(
                {
                    "period": period.period_id,
                    "period_start": period.start,
                    "period_end": period.end,
                    "base_record_id": keys[0],
                    "base_short_alias": keys[1],
                    **values,
                    "coverage_buy_order_weighted": db / wb if wb > 0 else np.nan,
                    "coverage_sell_order_weighted": ds / ws if ws > 0 else np.nan,
                    "coverage_gap_buy_minus_sell": (
                        db / wb - ds / ws if wb > 0 and ws > 0 else np.nan
                    ),
                    "n_days": int(group["date"].nunique()),
                }
            )
    return pd.DataFrame(rows)


def _wide_comparison(summary: pd.DataFrame) -> pd.DataFrame:
    keys = ["period", "period_start", "period_end", "label", "base_record_id", "base_short_alias"]
    result = summary.loc[:, keys].drop_duplicates().copy()
    for variant in DIRECTIONAL_VARIANTS:
        part = summary.loc[
            summary["factor_variant"].eq(variant),
            [*keys, "IC", "Rank_IC", "ICIR", "n_days", "sample_count", "coverage"],
        ].rename(
            columns={
                "IC": f"IC__{variant}",
                "Rank_IC": f"Rank_IC__{variant}",
                "ICIR": f"ICIR__{variant}",
                "n_days": f"n_days__{variant}",
                "sample_count": f"sample_count__{variant}",
                "coverage": f"coverage__{variant}",
            }
        )
        result = result.merge(part, on=keys, how="left", validate="one_to_one")
    return result.sort_values(["period", "label", "base_record_id"], kind="mergesort")


def _validate_outputs(
    *,
    daily_ic: pd.DataFrame,
    summary: pd.DataFrame,
    summary_valid: pd.DataFrame,
    wide: pd.DataFrame,
    wide_valid: pd.DataFrame,
    derivation_audit: pd.DataFrame,
) -> None:
    full_period_days = EXPECTED_PERIOD_DAYS[PERIODS[1].period_id]
    expected_daily = full_period_days * 55 * 5 * 3
    expected_summary = 2 * 55 * 5 * 3
    if len(daily_ic) != expected_daily:
        raise ValueError(f"daily IC rows {len(daily_ic)} != {expected_daily}")
    if len(summary) != expected_summary or len(summary_valid) != 2 * 54 * 5 * 3:
        raise ValueError("long comparison row count mismatch")
    if len(wide) != 2 * 55 * 3 or len(wide_valid) != 2 * 54 * 3:
        raise ValueError("wide comparison row count mismatch")
    if len(derivation_audit) != full_period_days:
        raise ValueError("derivation audit day count mismatch")
    for left, right in (("IC", "mean_pearson"), ("Rank_IC", "mean_rank_ic"), ("ICIR", "icir_raw")):
        if not np.allclose(summary[left], summary[right], equal_nan=True):
            raise ValueError(f"metric alias mismatch: {left} != {right}")
    for variant in DIRECTIONAL_VARIANTS:
        columns = wide.columns.tolist()
        offset = columns.index(f"IC__{variant}")
        expected = [f"IC__{variant}", f"Rank_IC__{variant}", f"ICIR__{variant}"]
        if columns[offset : offset + 3] != expected:
            raise ValueError(f"metric adjacency broken for {variant}")


def _validate_metric_adjacency(summary: pd.DataFrame) -> None:
    columns = summary.columns.tolist()
    offset = columns.index("IC")
    if columns[offset : offset + 3] != ["IC", "Rank_IC", "ICIR"]:
        raise ValueError("IC, Rank_IC and ICIR must be adjacent")


def _validate_period_dates(dates: Sequence[str]) -> None:
    unique = pd.Series(sorted(set(dates)), dtype="string")
    full_period_days = EXPECTED_PERIOD_DAYS[PERIODS[1].period_id]
    if len(unique) != full_period_days:
        raise ValueError(
            f"2026 cutoff source day count {len(unique)} != {full_period_days}"
        )
    for period in PERIODS:
        actual = int(unique.between(period.start, period.end).sum())
        expected = EXPECTED_PERIOD_DAYS[period.period_id]
        if actual != expected:
            raise ValueError(f"{period.period_id} day count {actual} != {expected}")


def _validate_schemas(
    shards: Mapping[str, Path], required_columns: Sequence[str], label: str
) -> None:
    if not shards:
        raise ValueError(f"no {label} shards")
    required = set(required_columns)
    days = sorted(shards)
    for day in (days[0], days[len(days) // 2], days[-1]):
        present = set(pq.ParquetFile(shards[day]).schema_arrow.names)
        missing = sorted(required.difference(present))
        if missing:
            raise ValueError(f"{label} {day} missing columns: {missing[:8]}")


def _aggregate_identity_audit(audits: pd.DataFrame) -> dict[str, object]:
    maxima: dict[str, float] = {}
    for value in audits["max_abs_identity_error"]:
        for key, number in dict(value).items():
            maxima[key] = max(maxima.get(key, 0.0), float(number))
    return {
        "days": len(audits),
        "window_side_totals_unified_all_days": bool(audits["window_side_totals_unified"].all()),
        "recoverable_source_rows": int(audits["recoverable_source_rows"].sum()),
        "unrecoverable_source_rows": int(audits["unrecoverable_source_rows"].sum()),
        "max_unrecoverable_source_rows_one_day": int(audits["unrecoverable_source_rows"].max()),
        "unknown_activity_sum_across_factors": float(audits["unknown_activity_sum_across_factors"].sum()),
        "unknown_window_order_sum": float(audits["unknown_window_order_sum"].sum()),
        "max_abs_identity_error": maxima,
    }


def _persist_monthly_panel(local_shards: Path, output: Path, workers: int) -> dict[str, object]:
    shards = _dated_shards(local_shards)
    months: dict[str, list[str]] = {}
    for day in shards:
        months.setdefault(day[:7], []).append(day)
    records: list[dict[str, object]] = []
    with ProcessPoolExecutor(max_workers=min(workers, len(months))) as pool:
        futures = {
            pool.submit(
                _persist_one_month,
                month,
                days,
                {day: str(shards[day]) for day in days},
                str(output / f"month={month}.parquet"),
            ): month
            for month, days in months.items()
        }
        for future in as_completed(futures):
            records.append(future.result())
    records.sort(key=lambda item: str(item["month"]))
    return {
        "format": "monthly parquet shards",
        "months": len(records),
        "days": sum(int(item["days"]) for item in records),
        "rows": sum(int(item["rows"]) for item in records),
        "shards": records,
    }


def _persist_one_month(
    month: str, days: Sequence[str], paths: Mapping[str, str], destination: str
) -> dict[str, object]:
    frame = pd.concat(
        [pd.read_parquet(paths[day]) for day in sorted(days)], ignore_index=True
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


def _prepare_scratch(value: str | Path | None, run_name: str) -> Path:
    base = (
        Path(value).expanduser().resolve()
        if value
        else (Path(tempfile.gettempdir()) / "sirui-directional").resolve()
    )
    if not run_name or run_name in {".", ".."} or Path(run_name).name != run_name:
        raise ValueError(f"unsafe scratch run name: {run_name!r}")
    base.mkdir(parents=True, exist_ok=True)
    path = (base / run_name).resolve()
    if path.parent != base:
        raise ValueError(f"scratch path escapes its base: {path}")
    if path.exists():
        marker = path / SCRATCH_MARKER
        if not marker.is_file():
            raise FileExistsError(
                "refusing to remove an unowned scratch directory without marker: "
                f"{path}"
            )
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=False)
    (path / SCRATCH_MARKER).write_text(
        "Owned by compare_open3m_directional_count_factors.py\n",
        encoding="utf-8",
    )
    return path


def _remove_owned_scratch(path: Path) -> None:
    marker = path / SCRATCH_MARKER
    if not marker.is_file():
        raise RuntimeError(f"refusing to remove scratch without ownership marker: {path}")
    shutil.rmtree(path)


def _resolve_algobench_root(value: str | Path) -> Path:
    path = Path(value).expanduser().resolve()
    candidate = path / "algobench"
    return candidate if candidate.is_dir() else path


def _dated_shards(root: Path) -> dict[str, Path]:
    return {path.stem.removeprefix("date="): path for path in sorted(root.glob("date=*.parquet"))}


def _normalise_dates(values: pd.Series) -> pd.Series:
    return pd.to_datetime(values, errors="raise").dt.date.astype(str)


def _write_both(frame: pd.DataFrame, stem: Path) -> None:
    _atomic_write_csv(frame, stem.with_suffix(".csv"))
    _atomic_write_parquet(frame, stem.with_suffix(".parquet"))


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
    _atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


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


def _git_provenance() -> dict[str, object]:
    try:
        revision = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True
        ).strip()
        status = subprocess.check_output(
            ["git", "status", "--porcelain=v1", "--untracked-files=all"],
            cwd=REPO_ROOT,
            text=True,
        ).splitlines()
        remote = subprocess.check_output(
            ["git", "remote", "get-url", "origin"], cwd=REPO_ROOT, text=True
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return {
            "revision": "unknown",
            "origin": "unknown",
            "worktree_dirty": None,
            "status_porcelain": [],
        }
    return {
        "revision": revision,
        "origin": remote,
        "worktree_dirty": bool(status),
        "status_porcelain": status,
    }


def _provenance_hashes(registry: Path) -> dict[str, str]:
    paths = (
        Path(__file__).resolve(),
        ALGOBENCH_ROOT / "src" / "algobench" / "all_order_count_comparison.py",
        ALGOBENCH_ROOT / "src" / "algobench" / "directional_count_comparison.py",
        ALGOBENCH_ROOT / "src" / "algobench" / "interday_count_comparison.py",
        registry,
    )
    result: dict[str, str] = {}
    for path in paths:
        resolved = path.resolve()
        try:
            key = resolved.relative_to(REPO_ROOT).as_posix()
        except ValueError:
            key = str(resolved)
        result[key] = _sha256_file(resolved)
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--interday-labels", required=True)
    parser.add_argument("--intraday-labels-root", required=True)
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    parser.add_argument("--scratch-root")
    parser.add_argument("--compute-workers", type=int, default=16)
    parser.add_argument("--persist-workers", type=int, default=4)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    run_comparison(
        source_root=args.source_root,
        interday_labels_path=args.interday_labels,
        intraday_labels_root=args.intraday_labels_root,
        output_root=args.output_root,
        registry_path=args.registry,
        scratch_root=args.scratch_root,
        compute_workers=args.compute_workers,
        persist_workers=args.persist_workers,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
