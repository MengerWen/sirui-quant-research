#!/usr/bin/env python3
"""按日统计开盘五分钟订单股数分布并生成可恢复结果。"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Callable, Mapping, Sequence
from uuid import uuid4

import numpy as np
import pandas as pd
import psutil
import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_ROOT = REPO_ROOT / "因子/algobench"
sys.path.insert(0, str(ALGOBENCH_ROOT / "src"))

from algobench.config import load_config  # noqa: E402
from algobench.formal_reference import load_formal_dates, load_formal_universe  # noqa: E402
from algobench.order_qty_distribution import (  # noqa: E402
    OrderQtyDay,
    build_log_binned_distribution,
    build_qty_summary,
    build_remainder100_distribution,
    period_for_date,
    reduce_exact_counts,
    reduce_order_qty_day_in_doris,
    validate_distribution_bundle,
)
from algobench.paths import rqdata_batch_manifest_path  # noqa: E402


RUNNER_SCHEMA_VERSION = "open5m-order-qty-distribution-runner-v1"
DAY_SCHEMA_VERSION = "open5m-order-qty-distribution-day-v1"
EXPECTED_DATE_COUNT = 601
EXPECTED_PERIOD_DATE_COUNTS = {"2024": 242, "2025": 243, "2026H1": 116}
_REVISION_RE = re.compile(r"^[0-9a-f]{40}$")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_CODE_RE = re.compile(r"^[03]\d{5}$")


def validate_study_dates(dates: Sequence[str]) -> tuple[str, ...]:
    canonical = tuple(str(value) for value in dates)
    if len(canonical) != EXPECTED_DATE_COUNT:
        raise ValueError(
            f"accepted L1 calendar must contain exactly 601 dates, got {len(canonical)}"
        )
    if canonical != tuple(sorted(set(canonical))):
        raise ValueError("accepted L1 calendar dates must be unique and sorted")
    counts = {period: 0 for period in EXPECTED_PERIOD_DATE_COUNTS}
    for day in canonical:
        counts[period_for_date(day)] += 1
    if counts != EXPECTED_PERIOD_DATE_COUNTS:
        raise ValueError(
            f"accepted L1 calendar period counts differ: {counts}"
        )
    return canonical


def validate_point_in_time_universe(
    universe: pd.DataFrame, dates: Sequence[str]
) -> pd.DataFrame:
    required = {"date", "code", "exchange", "security_type"}
    missing = sorted(required - set(universe.columns))
    if missing:
        raise ValueError(f"point-in-time universe is missing columns: {missing}")
    result = universe.copy()
    result["date"] = result["date"].astype(str)
    result["code"] = result["code"].astype(str)
    if (
        result.empty
        or not result["exchange"].astype(str).eq("XSHE").all()
        or not result["security_type"].astype(str).eq("CS").all()
        or not result["code"].str.fullmatch(r"[03]\d{5}").all()
    ):
        raise ValueError("point-in-time universe must contain only SZSE ordinary A shares")
    selected_dates = tuple(str(value) for value in dates)
    if set(result["date"]) != set(selected_dates):
        raise ValueError("point-in-time universe date coverage differs")
    if result.duplicated(["date", "code"]).any():
        raise ValueError("point-in-time universe contains duplicate date/code keys")
    result = result.sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)
    if result.groupby("date", sort=True).size().reindex(selected_dates).isna().any():
        raise ValueError("point-in-time universe contains an empty study date")
    return result


def load_study_inventory(
    config_path: str | Path,
    *,
    config_loader: Callable[[Path], object] = load_config,
    dates_loader: Callable[..., Sequence[str]] = load_formal_dates,
    universe_loader: Callable[[object, Sequence[str]], pd.DataFrame] = load_formal_universe,
) -> tuple[tuple[str, ...], pd.DataFrame]:
    path = Path(config_path).expanduser().resolve()
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("order quantity config must be a mapping")
    date_range = raw.get("date_range")
    universe_config = raw.get("universe")
    if not isinstance(date_range, Mapping) or not isinstance(universe_config, Mapping):
        raise ValueError("order quantity config is missing date_range or universe")
    reference_name = str(universe_config.get("reference_config", ""))
    reference_path = path.with_name(reference_name)
    reference = config_loader(reference_path)
    dates = validate_study_dates(
        dates_loader(
            reference,
            start_date=str(date_range.get("start", "")),
            end_date=str(date_range.get("end", "")),
        )
    )
    universe = validate_point_in_time_universe(
        universe_loader(reference, dates), dates
    )
    return dates, universe


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    frame.to_parquet(temporary, index=False)
    os.replace(temporary, path)


def build_day_identity(
    *, revision: str, config_hash: str, day: str, codes: Sequence[str]
) -> dict[str, object]:
    selected_codes = tuple(sorted(dict.fromkeys(str(value) for value in codes)))
    if not _REVISION_RE.fullmatch(str(revision)):
        raise ValueError("daily identity revision must be 40 lowercase hex characters")
    if not _HASH_RE.fullmatch(str(config_hash)):
        raise ValueError("daily identity config hash must be 64 lowercase hex characters")
    if not selected_codes or any(not _CODE_RE.fullmatch(code) for code in selected_codes):
        raise ValueError("daily identity requires explicit SZSE codes")
    code_hash = hashlib.sha256("\n".join(selected_codes).encode()).hexdigest()
    return {
        "schema_version": DAY_SCHEMA_VERSION,
        "revision": str(revision),
        "config_hash": str(config_hash),
        "date": str(day),
        "period": period_for_date(str(day)),
        "market": "mkt_szse",
        "window": "[09:30:00,09:35:00)",
        "analysis_mode": "actual_only",
        "universe_count": len(selected_codes),
        "universe_hash": code_hash,
    }


def _read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def reusable_day_shard(
    shard_path: str | Path, expected_identity: Mapping[str, object]
) -> bool:
    shard = Path(shard_path).expanduser().resolve()
    try:
        identity = _read_json(shard / "day_identity.json")
        commit = _read_json(shard / "day_commit.json")
        if identity != dict(expected_identity) or not isinstance(commit, Mapping):
            return False
        if commit.get("identity") != dict(expected_identity):
            return False
        components = commit.get("components")
        if not isinstance(components, list) or len(components) != 3:
            return False
        for component in components:
            if not isinstance(component, Mapping):
                return False
            relative = str(component.get("path", ""))
            path = (shard / relative).resolve()
            path.relative_to(shard)
            if (
                not path.is_file()
                or path.stat().st_size != int(component.get("byte_size", -1))
                or _sha256_file(path) != str(component.get("sha256", ""))
            ):
                return False
        counts = pd.read_parquet(shard / "qty_counts.parquet")
        if tuple(counts.columns) != (
            "date", "qty", "side", "ord_type", "board", "order_count"
        ):
            return False
        if set(counts["date"].astype(str)) != {str(expected_identity["date"])}:
            return False
        quality = _read_json(shard / "quality.json")
        if not isinstance(quality, Mapping) or quality.get("date") != expected_identity["date"]:
            return False
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return False
    return True


def _quality_payload(result: OrderQtyDay) -> dict[str, object]:
    metrics = {
        str(row.metric): int(row.value)
        for row in result.quality.itertuples(index=False)
    }
    return {
        "date": result.date,
        "metrics": metrics,
        "sql_seconds": float(result.sql_seconds),
        "doris_output_bytes": int(result.doris_output_bytes),
    }


def commit_day_shard(
    *,
    output_root: str | Path,
    scratch_root: str | Path,
    identity: Mapping[str, object],
    result: OrderQtyDay,
) -> dict[str, object]:
    output = Path(output_root).expanduser().resolve()
    scratch = Path(scratch_root).expanduser().resolve()
    day = str(identity.get("date", ""))
    if result.date != day:
        raise ValueError("daily result date differs from the shard identity")
    target = output / "daily" / f"date={day}"
    if target.exists():
        if reusable_day_shard(target, identity):
            commit = _read_json(target / "day_commit.json")
            if not isinstance(commit, Mapping):
                raise RuntimeError("daily commit is malformed")
            return {**dict(commit), "resume_used": True}
        raise RuntimeError("existing daily shard identity or content mismatch")

    staging_parent = scratch / "daily-staging"
    staging_parent.mkdir(parents=True, exist_ok=True)
    staging = staging_parent / f"date={day}.{uuid4().hex}"
    staging.mkdir()
    try:
        counts = result.counts.loc[
            :, ["date", "qty", "side", "ord_type", "board", "order_count"]
        ].copy()
        counts["qty"] = counts["qty"].astype("int64")
        counts["order_count"] = counts["order_count"].astype("int64")
        counts.to_parquet(staging / "qty_counts.parquet", index=False)
        _atomic_write_json(staging / "quality.json", _quality_payload(result))
        _atomic_write_json(staging / "day_identity.json", dict(identity))
        component_names = ("qty_counts.parquet", "quality.json", "day_identity.json")
        components = [
            {
                "path": name,
                "byte_size": (staging / name).stat().st_size,
                "sha256": _sha256_file(staging / name),
            }
            for name in component_names
        ]
        commit = {
            "schema_version": DAY_SCHEMA_VERSION,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "identity": dict(identity),
            "components": components,
        }
        _atomic_write_json(staging / "day_commit.json", commit)
        if not reusable_day_shard(staging, identity):
            raise RuntimeError("staged daily shard failed validation")
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging, target)
        return {**commit, "resume_used": False}
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise


def execute_daily_reduction(
    *,
    dates: Sequence[str],
    universe: pd.DataFrame,
    output_root: str | Path,
    scratch_root: str | Path,
    progress_path: str | Path,
    revision: str,
    config_hash: str,
    reducer: Callable[[str, Sequence[str]], OrderQtyDay] = reduce_order_qty_day_in_doris,
    progress_writer: Callable[[Path, object], None] = _atomic_write_json,
) -> dict[str, object]:
    selected_dates = tuple(str(value) for value in dates)
    output = Path(output_root).expanduser().resolve()
    progress = Path(progress_path).expanduser().resolve()
    completed = 0
    skipped = 0
    failed_dates: list[str] = []
    cumulative_orders = 0
    cumulative_sql_seconds = 0.0
    cumulative_doris_output_bytes = 0
    started_at = datetime.now(timezone.utc).isoformat()
    for day in selected_dates:
        codes = (
            universe.loc[universe["date"].astype(str).eq(day), "code"]
            .astype(str)
            .sort_values(kind="mergesort")
            .tolist()
        )
        identity = build_day_identity(
            revision=revision, config_hash=config_hash, day=day, codes=codes
        )
        shard = output / "daily" / f"date={day}"
        try:
            if shard.exists():
                if not reusable_day_shard(shard, identity):
                    raise RuntimeError("existing daily shard identity or content mismatch")
                quality = _read_json(shard / "quality.json")
                if not isinstance(quality, Mapping):
                    raise RuntimeError("daily quality payload is malformed")
                metrics = quality.get("metrics")
                if not isinstance(metrics, Mapping):
                    raise RuntimeError("daily quality metrics are malformed")
                valid_count = int(metrics["valid_qty_count"])
                sql_seconds = float(quality["sql_seconds"])
                output_bytes = int(quality["doris_output_bytes"])
                skipped += 1
            else:
                result = reducer(day, codes)
                commit_day_shard(
                    output_root=output,
                    scratch_root=scratch_root,
                    identity=identity,
                    result=result,
                )
                valid_count = sum(int(value) for value in result.counts["order_count"])
                sql_seconds = float(result.sql_seconds)
                output_bytes = int(result.doris_output_bytes)
            completed += 1
            cumulative_orders += valid_count
            cumulative_sql_seconds += sql_seconds
            cumulative_doris_output_bytes += output_bytes
        except BaseException:
            failed_dates.append(day)
            payload = {
                "schema_version": "open5m-order-qty-distribution-progress-v1",
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "started_at": started_at,
                "status": "failed",
                "current_date": day,
                "date_count": len(selected_dates),
                "completed_date_count": completed,
                "skipped_date_count": skipped,
                "failed_date_count": len(failed_dates),
                "failed_dates": failed_dates,
                "cumulative_valid_order_count": cumulative_orders,
                "cumulative_sql_seconds": cumulative_sql_seconds,
                "cumulative_doris_output_bytes": cumulative_doris_output_bytes,
            }
            progress_writer(progress, payload)
            raise
        payload = {
            "schema_version": "open5m-order-qty-distribution-progress-v1",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "started_at": started_at,
            "status": "running" if completed < len(selected_dates) else "reduced",
            "current_date": day,
            "date_count": len(selected_dates),
            "completed_date_count": completed,
            "skipped_date_count": skipped,
            "failed_date_count": len(failed_dates),
            "failed_dates": failed_dates,
            "cumulative_valid_order_count": cumulative_orders,
            "cumulative_sql_seconds": cumulative_sql_seconds,
            "cumulative_doris_output_bytes": cumulative_doris_output_bytes,
        }
        progress_writer(progress, payload)
    return payload


def build_log_edges(distribution_config: Mapping[str, object]) -> np.ndarray:
    width = float(distribution_config.get("log10_bin_width", 0.0))
    minimum = int(distribution_config.get("min_supported_qty", 0))
    maximum = int(distribution_config.get("max_supported_qty", 0))
    if width <= 0 or minimum != 1 or maximum < minimum:
        raise ValueError("log-bin configuration is invalid")
    exponents = np.arange(0.0, np.log10(maximum) + width / 2, width)
    edges = np.unique(np.rint(np.power(10.0, exponents)).astype(np.int64))
    if edges[0] != minimum:
        edges = np.insert(edges, 0, minimum)
    if edges[-1] < maximum:
        edges = np.append(edges, maximum)
    if edges[-1] <= maximum:
        if maximum == np.iinfo(np.int64).max:
            raise OverflowError("maximum supported quantity leaves no terminal edge")
        edges = np.append(edges, maximum + 1)
    return edges.astype(np.int64, copy=False)


def reduce_final_tables(
    *,
    output_root: str | Path,
    dates: Sequence[str],
    distribution_config: Mapping[str, object],
) -> dict[str, object]:
    root = Path(output_root).expanduser().resolve()
    selected_dates = tuple(str(value) for value in dates)
    count_frames: list[pd.DataFrame] = []
    quality_rows: list[dict[str, object]] = []
    for day in selected_dates:
        shard = root / "daily" / f"date={day}"
        if not (shard / "day_commit.json").is_file():
            raise FileNotFoundError(f"committed daily shard is missing: {day}")
        counts = pd.read_parquet(shard / "qty_counts.parquet")
        if set(counts["date"].astype(str)) != {day}:
            raise ValueError(f"daily count date differs: {day}")
        count_frames.append(counts)
        quality = _read_json(shard / "quality.json")
        if not isinstance(quality, Mapping) or not isinstance(
            quality.get("metrics"), Mapping
        ):
            raise ValueError(f"daily quality payload is malformed: {day}")
        quality_rows.append(
            {
                "date": day,
                **{
                    str(key): int(value)
                    for key, value in quality["metrics"].items()
                },
                "sql_seconds": float(quality["sql_seconds"]),
                "doris_output_bytes": int(quality["doris_output_bytes"]),
            }
        )
    daily = pd.concat(count_frames, ignore_index=True)
    quality_frame = pd.DataFrame(quality_rows).sort_values(
        "date", kind="mergesort", ignore_index=True
    )
    integer_quality = [
        column
        for column in quality_frame.columns
        if column not in {"date", "sql_seconds"}
    ]
    quality_frame[integer_quality] = quality_frame[integer_quality].astype("int64")

    exact = reduce_exact_counts(daily)
    log_bins = build_log_binned_distribution(daily, build_log_edges(distribution_config))
    remainder = build_remainder100_distribution(daily)
    summary = build_qty_summary(exact)
    invalid_total = int(quality_frame["invalid_qty_count"].sum())
    summary.loc[summary["scope_type"].eq("all"), "invalid_order_count"] = invalid_total
    for period in EXPECTED_PERIOD_DATE_COUNTS:
        invalid = int(
            quality_frame.loc[
                quality_frame["date"].map(period_for_date).eq(period),
                "invalid_qty_count",
            ].sum()
        )
        summary.loc[
            summary["scope_type"].eq("period")
            & summary["scope_value"].eq(period),
            "invalid_order_count",
        ] = invalid
    summary["invalid_order_count"] = summary["invalid_order_count"].astype("int64")
    bundle = {
        "exact": exact,
        "log_bins": log_bins,
        "remainder100": remainder,
        "summary": summary,
    }
    validate_distribution_bundle(bundle)

    _atomic_write_parquet(quality_frame, root / "quality/daily_quality.parquet")
    _atomic_write_parquet(exact, root / "tables/qty_distribution_exact.parquet")
    _atomic_write_parquet(log_bins, root / "tables/qty_distribution_log_bins.parquet")
    _atomic_write_parquet(
        remainder, root / "tables/qty_distribution_remainder100.parquet"
    )
    _atomic_write_parquet(summary, root / "tables/qty_summary.parquet")
    stage_metrics = quality_frame[
        ["date", "sql_seconds", "doris_output_bytes", "valid_qty_count"]
    ].rename(
        columns={
            "sql_seconds": "wall_seconds",
            "valid_qty_count": "output_order_count",
        }
    )
    stage_metrics.insert(1, "stage_id", "doris_group_by")
    stage_metrics["cpu_seconds"] = 0.0
    stage_metrics["peak_rss_bytes"] = 0
    stage_metrics["read_bytes"] = stage_metrics["doris_output_bytes"].astype("int64")
    stage_metrics["write_bytes"] = 0
    _atomic_write_parquet(stage_metrics, root / "performance/stage_metrics.parquet")

    overall_count = int(
        exact.loc[exact["scope_type"].eq("all"), "order_count"].sum()
    )
    period_count = int(
        exact.loc[exact["scope_type"].eq("period"), "order_count"].sum()
    )
    result = {
        "date_count": len(selected_dates),
        "period_date_counts": {
            period: sum(period_for_date(day) == period for day in selected_dates)
            for period in EXPECTED_PERIOD_DATE_COUNTS
        },
        "overall_order_count": overall_count,
        "period_order_count": period_count,
        "side_order_count": int(
            exact.loc[exact["scope_type"].eq("side"), "order_count"].sum()
        ),
        "board_order_count": int(
            exact.loc[exact["scope_type"].eq("board"), "order_count"].sum()
        ),
        "ord_type_order_count": int(
            exact.loc[exact["scope_type"].eq("ord_type"), "order_count"].sum()
        ),
        "log_bin_order_count": int(
            log_bins.loc[log_bins["scope_type"].eq("all"), "order_count"].sum()
        ),
        "remainder_order_count": int(remainder["order_count"].sum()),
        "invalid_order_count": invalid_total,
        "duplicate_order_key_count": int(
            quality_frame["duplicate_order_key_count"].sum()
        ),
        "doris_output_bytes": int(quality_frame["doris_output_bytes"].sum()),
        "sql_seconds": float(quality_frame["sql_seconds"].sum()),
    }
    if not all(
        value == overall_count
        for value in (
            period_count,
            result["side_order_count"],
            result["board_order_count"],
            result["ord_type_order_count"],
            result["log_bin_order_count"],
            result["remainder_order_count"],
        )
    ):
        raise RuntimeError("final distribution count conservation failed")
    _atomic_write_json(root / "performance/run_summary.json", result)
    return result


def load_task_config(path: str | Path) -> tuple[dict[str, object], str]:
    source = Path(path).expanduser().resolve()
    raw_bytes = source.read_bytes()
    raw = yaml.safe_load(raw_bytes)
    if not isinstance(raw, Mapping):
        raise ValueError("order quantity config must be a mapping")
    frozen_checks = {
        "schema_version": "open5m-order-qty-distribution-v1",
        "analysis_mode": "actual_only",
        "research_mode": "descriptive_only",
        "market": "mkt_szse",
    }
    for key, expected in frozen_checks.items():
        if raw.get(key) != expected:
            raise ValueError(f"frozen config value differs: {key}")
    date_range = raw.get("date_range")
    window = raw.get("window")
    distribution = raw.get("distribution")
    if (
        not isinstance(date_range, Mapping)
        or dict(date_range)
        != {
            "start": "2024-01-01",
            "end": "2026-06-30",
            "expected_trading_days": 601,
            "period_date_counts": EXPECTED_PERIOD_DATE_COUNTS,
        }
        or not isinstance(window, Mapping)
        or dict(window)
        != {"start": "09:30:00", "end_exclusive": "09:35:00"}
        or not isinstance(distribution, Mapping)
        or float(distribution.get("log10_bin_width", 0)) != 0.05
        or int(distribution.get("min_supported_qty", 0)) != 1
        or int(distribution.get("max_supported_qty", 0)) != 1_000_000_000
    ):
        raise ValueError("frozen config date, window, or distribution contract differs")
    return dict(raw), hashlib.sha256(raw_bytes).hexdigest()


def _git_revision() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True
    ).strip()


def _prepare_run_manifest(
    *,
    root: Path,
    config_path: Path,
    config_hash: str,
    revision: str,
    dates: Sequence[str],
    universe: pd.DataFrame,
) -> dict[str, object]:
    date_hash = hashlib.sha256("\n".join(dates).encode()).hexdigest()
    universe_lines = (
        universe[["date", "code"]]
        .astype(str)
        .agg("/".join, axis=1)
        .tolist()
    )
    universe_hash = hashlib.sha256("\n".join(universe_lines).encode()).hexdigest()
    reference_path = config_path.with_name("open5m_count_proxy_factor_matrix_v2.yaml")
    reference_config = load_config(reference_path)
    l1_manifest = rqdata_batch_manifest_path(reference_config.output_root).resolve()
    if not l1_manifest.is_file():
        raise FileNotFoundError(f"accepted L1 batch manifest is missing: {l1_manifest}")
    identity = {
        "schema_version": "open5m-order-qty-distribution-run-manifest-v1",
        "revision": revision,
        "config_path": str(config_path),
        "config_hash": config_hash,
        "analysis_mode": "actual_only",
        "research_mode": "descriptive_only",
        "market": "mkt_szse",
        "window": "[09:30:00,09:35:00)",
        "date_count": len(dates),
        "date_hash": date_hash,
        "universe_row_count": len(universe),
        "universe_hash": universe_hash,
        "accepted_l1_batch_manifest": str(l1_manifest),
        "accepted_l1_batch_manifest_sha256": _sha256_file(l1_manifest),
        "raw_order_rows_persisted": False,
        "daily_atomic_publish": True,
    }
    path = root / "run_manifest.json"
    if path.exists():
        existing = _read_json(path)
        if existing != identity:
            raise RuntimeError("run manifest revision, config, dates, or universe mismatch")
    else:
        unexpected = sorted(
            item.name
            for item in root.iterdir()
            if item.name
            not in {
                "launcher.sh",
                "launcher.log",
                "launcher.pid",
                "formal.log",
                "guard_manifest.json",
            }
        )
        if unexpected:
            raise RuntimeError(f"output root contains unowned artifacts: {unexpected}")
        _atomic_write_json(path, identity)
    return identity


def _default_renderer(root: Path, revision: str, config_path: Path) -> None:
    from render_open5m_order_qty_distribution_report import render_report

    render_report(output_root=root, revision=revision, config_path=config_path)


def run_distribution(
    *,
    config_path: str | Path,
    output_root: str | Path,
    scratch_root: str | Path,
    expected_revision: str,
    progress_path: str | Path,
    reducer: Callable[[str, Sequence[str]], OrderQtyDay] = reduce_order_qty_day_in_doris,
    renderer: Callable[[Path, str, Path], None] = _default_renderer,
) -> dict[str, object]:
    started = time.monotonic()
    cpu_started = time.process_time()
    process = psutil.Process()
    io_started = process.io_counters()
    config = Path(config_path).expanduser().resolve()
    root = Path(output_root).expanduser().resolve()
    scratch = Path(scratch_root).expanduser().resolve()
    progress = Path(progress_path).expanduser().resolve()
    if not _REVISION_RE.fullmatch(str(expected_revision)):
        raise ValueError("expected revision must be 40 lowercase hex characters")
    if _git_revision() != expected_revision:
        raise RuntimeError("working revision does not match --expected-revision")
    if root == scratch:
        raise ValueError("output and scratch roots must differ")
    if progress != root / "progress.json":
        raise ValueError("progress path must be OUTPUT_ROOT/progress.json")
    root.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    raw_config, config_hash = load_task_config(config)
    dates, universe = load_study_inventory(config)
    manifest = _prepare_run_manifest(
        root=root,
        config_path=config,
        config_hash=config_hash,
        revision=expected_revision,
        dates=dates,
        universe=universe,
    )
    progress_result = execute_daily_reduction(
        dates=dates,
        universe=universe,
        output_root=root,
        scratch_root=scratch,
        progress_path=progress,
        revision=expected_revision,
        config_hash=config_hash,
        reducer=reducer,
    )
    distribution_config = raw_config.get("distribution")
    if not isinstance(distribution_config, Mapping):
        raise ValueError("distribution config is missing")
    reduction = reduce_final_tables(
        output_root=root,
        dates=dates,
        distribution_config=distribution_config,
    )
    renderer(root, expected_revision, config)
    if (
        progress_result["completed_date_count"] != EXPECTED_DATE_COUNT
        or progress_result["failed_date_count"] != 0
        or reduction["period_date_counts"] != EXPECTED_PERIOD_DATE_COUNTS
        or reduction["duplicate_order_key_count"] != 0
    ):
        raise RuntimeError("business completion invariants failed")
    io_finished = process.io_counters()
    runtime = {
        "wall_seconds": time.monotonic() - started,
        "cpu_seconds": time.process_time() - cpu_started,
        "memory_rss_bytes": int(process.memory_info().rss),
        "read_bytes": max(0, int(io_finished.read_bytes - io_started.read_bytes)),
        "write_bytes": max(0, int(io_finished.write_bytes - io_started.write_bytes)),
        "doris_output_bytes": int(reduction["doris_output_bytes"]),
        "sql_seconds": float(reduction["sql_seconds"]),
    }
    result = {
        "schema_version": RUNNER_SCHEMA_VERSION,
        "status": "complete",
        "revision": expected_revision,
        "config_hash": config_hash,
        "completed_date_count": EXPECTED_DATE_COUNT,
        "failed_date_count": 0,
        **reduction,
        "runtime": runtime,
        "run_manifest_sha256": _sha256_file(root / "run_manifest.json"),
        "explanation_boundary": (
            "本结果只描述订单股数分布，不能据此识别算法交易、机构身份或未来收益。"
        ),
    }
    _atomic_write_json(root / "RESULT.json", result)
    complete_progress = {**progress_result, "status": "complete"}
    _atomic_write_json(progress, complete_progress)
    return {**result, "run_manifest": manifest}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    args = parser.parse_args(argv)
    result = run_distribution(
        config_path=args.config,
        output_root=args.output_root,
        scratch_root=args.scratch_root,
        expected_revision=args.expected_revision,
        progress_path=args.progress_path,
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
