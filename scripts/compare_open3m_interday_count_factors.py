#!/usr/bin/env python3
"""Compare existing open-3m count factors using two reconstructed L1 boundary states."""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Mapping, Sequence

import numpy as np
import pandas as pd
import pyarrow.parquet as pq


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_ROOT = REPO_ROOT / "因子" / "algobench"
SNAPSHOT_ROOT = REPO_ROOT / "lv2_snapshot_workspace"
for value in (ALGOBENCH_ROOT / "src", SNAPSHOT_ROOT / "src"):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

from algobench.anchors import l1_io  # noqa: E402
from algobench.anchors.l1_fetch import build_adjusted_daily  # noqa: E402
from algobench.interday_count_comparison import (  # noqa: E402
    DEFAULT_PERIODS,
    LABEL_COLUMNS,
    LABEL_D2_OPEN,
    LABEL_D2_VWAP_3M,
    assemble_interday_labels,
    collapse_l1_boundary_snapshots,
    daily_cross_sectional_ics,
    load_count_factor_metadata,
    next_trading_date_map,
    summarise_daily_ics,
)
from snapshot.io import (  # noqa: E402
    DataTimeInterval,
    StreamMetrics,
    iter_table_by_code,
    make_query_spec,
)
from snapshot.snapshot import build_trade_stat_boundary_snapshots  # noqa: E402


SCHEMA_VERSION = "open3m-interday-count-boundary-l1-v3"
BOUNDARY_SCHEMA_VERSION = "reconstructed-l1-trade-stat-boundaries-v1"
DEFAULT_REGISTRY = (
    REPO_ROOT / "PLAN" / "factor_preregister_2026q2_intraday_feasibility_v4.yaml"
)


def run_comparison(
    *,
    source_root: str | Path,
    output_root: str | Path,
    registry_path: str | Path = DEFAULT_REGISTRY,
    extract_workers: int = 8,
    parser_threads: int = 2,
    compute_workers: int = 16,
    retries: int = 2,
    resume: bool = True,
    extract_only: bool = False,
    max_extract_dates: int | None = None,
) -> Path:
    started = time.perf_counter()
    source = _resolve_algobench_root(source_root)
    output = Path(output_root).expanduser().resolve()
    output.mkdir(parents=True, exist_ok=True)
    registry = Path(registry_path).expanduser().resolve()
    if min(extract_workers, parser_threads, compute_workers) < 1:
        raise ValueError("worker and parser counts must be positive")

    factor_meta = load_count_factor_metadata(registry)
    if len(factor_meta) != 55 or set(factor_meta["aggregation"]) != {"count"}:
        raise ValueError("the active registry must contain exactly 55 count factors")
    panel_shards = _dated_shards(source / "panel_win0930_0933" / "shards")
    if not panel_shards:
        raise FileNotFoundError("the existing open3m factor panel is absent")
    _validate_panel_columns(panel_shards, factor_meta)
    panel_dates = tuple(panel_shards)
    panel_keys = _load_panel_keys(panel_shards)

    calendar_end = (pd.Timestamp(max(panel_dates)) + pd.Timedelta(days=10)).date().isoformat()
    reference, calendar, reference_audit = _load_company_l1_reference(
        start=min(panel_dates), end=calendar_end
    )
    date_mapping = next_trading_date_map(panel_dates, calendar)
    if any(target is None for target in date_mapping.values()):
        raise ValueError("company L1 calendar does not extend far enough to map every D1 to D2")
    required_dates = tuple(
        sorted(set(panel_dates).union(str(value) for value in date_mapping.values()))
    )
    missing_reference_dates = sorted(set(required_dates).difference(reference["date"].unique()))
    if missing_reference_dates:
        raise ValueError(f"company L1 daily reference lacks dates: {missing_reference_dates}")
    reference_root = output / "company_l1_reference"
    _atomic_write_parquet(reference, reference_root / "daily_adjustment.parquet")
    _atomic_write_json(reference_audit, reference_root / "audit.json")

    boundary_root = output / "reconstructed_l1_boundaries" / "shards"
    extraction_dates = required_dates
    if max_extract_dates is not None:
        if max_extract_dates < 1:
            raise ValueError("max_extract_dates must be positive")
        extraction_dates = extraction_dates[:max_extract_dates]
    _extract_boundary_shards(
        dates=extraction_dates,
        codes=tuple(sorted(panel_keys["code"].unique())),
        root=boundary_root,
        workers=extract_workers,
        parser_threads=parser_threads,
        retries=retries,
        resume=resume,
    )
    if extract_only:
        _atomic_write_json(
            {
                "status": "extract_only_complete",
                "schema_version": SCHEMA_VERSION,
                "dates": list(extraction_dates),
                "elapsed_seconds": time.perf_counter() - started,
            },
            output / "extract_only_manifest.json",
        )
        return output
    boundary_shards = _dated_shards(boundary_root)
    missing_boundaries = sorted(set(required_dates).difference(boundary_shards))
    if missing_boundaries:
        raise ValueError(f"boundary snapshot extraction is incomplete: {missing_boundaries[:5]}")
    boundary_rows = pd.concat(
        [pd.read_parquet(boundary_shards[day]) for day in required_dates],
        ignore_index=True,
    )
    l1_prices = collapse_l1_boundary_snapshots(boundary_rows)
    _validate_boundary_prices(l1_prices, required_dates)
    _atomic_write_parquet(
        l1_prices,
        output / "reconstructed_l1_boundaries" / "boundary_price_primitives.parquet",
    )

    labels = assemble_interday_labels(panel_keys, reference, l1_prices, date_mapping)
    labels_root = output / "labels"
    labels_path = labels_root / "open3m_d2_open_and_l1_snapshot_vwap0930_0933.parquet"
    _atomic_write_parquet(labels, labels_path)
    coverage = _label_audit(labels)
    _atomic_write_csv(coverage, labels_root / "label_coverage_by_date.csv")

    daily = _compute_daily_ic_shards(
        panel_shards=panel_shards,
        labels=labels,
        factor_meta=factor_meta,
        root=output / "daily_ic_shards",
        workers=compute_workers,
        resume=resume,
    )
    summary = summarise_daily_ics(daily)
    _validate_summary(summary, factor_meta)
    wide = _wide_comparison(summary, factor_meta)
    results = output / "results"
    _atomic_write_parquet(daily, results / "daily_ic.parquet")
    _atomic_write_parquet(summary, results / "comparison_table_long.parquet")
    _atomic_write_csv(summary, results / "comparison_table_long.csv")
    _atomic_write_csv(wide, results / "comparison_table_wide.csv")

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "status": "complete",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_seconds": time.perf_counter() - started,
        "git_revision": _git_revision(),
        "source_algobench_root": str(source),
        "factor_input": "existing open3m panel; count (_c) only",
        "label_price_source": "two L1 trade-stat boundary states reconstructed by snapshot workflow",
        "rqdata_used": False,
        "raw_trade_vwap_aggregation_used": False,
        "reconstruction_input": {
            "database": "l2",
            "table": "trade only",
            "columns": ["seq", "channel_no", "code", "qty", "price", "data_time"],
            "time_predicate": "data_time < 09:33:00",
            "order_table_read": False,
            "cancel_table_read": False,
            "reason": "selected L1 fields last/open/cum_vol/cum_amt do not depend on book depth",
        },
        "boundary_semantics": {
            "start": "pre-09:30 state (events with data_time < 09:30)",
            "end": "pre-09:33 state (events with data_time < 09:33)",
            "vwap": "(cum_amt_end-cum_amt_start)/(cum_vol_end-cum_vol_start)",
            "window": "[09:30,09:33)",
        },
        "adjustment_source": "company Doris l1 daily_bar + adjustment_factor",
        "panel_date_min": min(panel_dates),
        "panel_date_max": max(panel_dates),
        "target_date_max": max(str(value) for value in date_mapping.values()),
        "panel_dates": len(panel_dates),
        "panel_rows": len(panel_keys),
        "factor_count": len(factor_meta),
        "labels": list(LABEL_COLUMNS),
        "periods": [period.__dict__ for period in DEFAULT_PERIODS],
        "metric_definitions": {
            "IC": "mean of daily cross-sectional Pearson IC; equals mean_pearson",
            "Rank_IC": "mean of daily cross-sectional Spearman IC",
            "ICIR": "mean daily Rank_IC / sample std daily Rank_IC; not annualized; equals icir_raw",
        },
        "extract_workers": extract_workers,
        "parser_threads_per_worker": parser_threads,
        "compute_workers": compute_workers,
        "label_rows": len(labels),
        "daily_ic_rows": len(daily),
        "summary_rows": len(summary),
        "wide_rows": len(wide),
        "files": {
            "labels": str(labels_path),
            "comparison_long_csv": str(results / "comparison_table_long.csv"),
            "comparison_wide_csv": str(results / "comparison_table_wide.csv"),
            "daily_ic": str(results / "daily_ic.parquet"),
        },
    }
    _atomic_write_json(manifest, output / "run_manifest.json")
    _atomic_write_text(output / "README.md", _render_readme(summary, panel_dates, date_mapping))
    print(json.dumps(manifest, ensure_ascii=False, indent=2), flush=True)
    return output


def _load_company_l1_reference(
    *, start: str, end: str
) -> tuple[pd.DataFrame, list[str], dict[str, object]]:
    started = time.perf_counter()
    calendar_raw = l1_io.run_l1_query(l1_io.sql_trading_days(start=start, end=end))
    bars = l1_io.run_l1_query(
        l1_io.sql_daily_bar_price_reference(start=start, end=end)
    )
    factors = l1_io.run_l1_query(l1_io.sql_adjustment_factor(end=end))
    calendar = sorted(calendar_raw["date"].dropna().astype(str).unique())
    adjusted = build_adjusted_daily(bars, factors, anchor_date=end)
    raw_close = bars.loc[:, ["order_book_id", "date", "close"]].copy()
    raw_close["code"] = raw_close["order_book_id"].astype(str).str.slice(0, 6)
    raw_close["date"] = raw_close["date"].astype(str)
    raw_close["close_raw"] = pd.to_numeric(raw_close["close"], errors="coerce")
    raw_close = raw_close.loc[:, ["code", "date", "close_raw"]]
    adjusted["code"] = adjusted["code"].astype(str).str.slice(0, 6)
    adjusted["date"] = adjusted["date"].astype(str)
    prepared = adjusted.merge(
        raw_close, on=["code", "date"], how="left", validate="one_to_one"
    )
    prepared["adjustment_factor"] = np.where(
        pd.to_numeric(prepared["close_adj"], errors="coerce").gt(0)
        & prepared["close_raw"].gt(0),
        pd.to_numeric(prepared["close_adj"], errors="coerce") / prepared["close_raw"],
        np.nan,
    )
    prepared = prepared.loc[
        :, ["code", "date", "is_suspended", "adjustment_factor"]
    ].sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)
    if prepared.duplicated(["code", "date"]).any():
        raise ValueError("company L1 daily reference contains duplicate stock-day keys")
    audit = {
        "source": "company Doris l1",
        "start": start,
        "end": end,
        "calendar_days": len(calendar),
        "daily_rows": len(prepared),
        "factor_rows": len(factors),
        "elapsed_seconds": time.perf_counter() - started,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    return prepared, calendar, audit


def _extract_boundary_shards(
    *,
    dates: Sequence[str],
    codes: tuple[str, ...],
    root: Path,
    workers: int,
    parser_threads: int,
    retries: int,
    resume: bool,
) -> None:
    pending = [
        day
        for day in dates
        if not (
            resume
            and _valid_boundary_shard(
                root / f"date={day}.parquet",
                root / f"date={day}.manifest.json",
                day=day,
                codes=codes,
            )
        )
    ]
    if not pending:
        print("reconstructed L1 boundary shards already complete", flush=True)
        return
    print(
        f"extracting {len(pending)} days of two-state L1 snapshots with {workers} processes",
        flush=True,
    )
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(
                _extract_one_boundary_day,
                day,
                codes,
                str(root),
                parser_threads,
                retries,
            ): day
            for day in pending
        }
        for done, future in enumerate(as_completed(futures), start=1):
            manifest = future.result()
            if done % 10 == 0 or done == len(pending):
                print(
                    f"L1 boundaries {done}/{len(pending)} last={manifest['date']} "
                    f"codes={manifest['codes']} rows_read={manifest['query_rows']} "
                    f"seconds={manifest['elapsed_seconds']:.2f}",
                    flush=True,
                )


def _extract_one_boundary_day(
    day: str,
    codes: tuple[str, ...],
    root_text: str,
    parser_threads: int,
    retries: int,
) -> dict[str, object]:
    root = Path(root_text)
    destination = root / f"date={day}.parquet"
    manifest_path = root / f"date={day}.manifest.json"
    spec = make_query_spec(
        day,
        "trade",
        codes,
        columns=("seq", "channel_no", "code", "qty", "price", "data_time"),
        data_time_intervals=(DataTimeInterval(None, f"{day} 09:33:00"),),
    )
    last_error: BaseException | None = None
    for attempt in range(retries + 1):
        metrics = StreamMetrics()
        frames: list[pd.DataFrame] = []
        started = time.perf_counter()
        try:
            for code, trades in iter_table_by_code(
                spec, arrow_threads=parser_threads, metrics=metrics
            ):
                frames.append(
                    build_trade_stat_boundary_snapshots(
                        trades, code=code, date=day
                    )
                )
            result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
                columns=[
                    "code", "date", "boundary", "dt", "last_px", "open_px",
                    "high_px", "low_px", "cum_vol", "cum_amt", "n_trades",
                ]
            )
            if len(result) % 2 or result.duplicated(["code", "date", "boundary"]).any():
                raise ValueError("invalid reconstructed L1 boundary cardinality")
            _atomic_write_parquet(result, destination)
            manifest = {
                "schema_version": BOUNDARY_SCHEMA_VERSION,
                "status": "complete",
                "date": day,
                "source_gateway": "lv2_snapshot_workspace/src/snapshot/io.py",
                "snapshot_builder": "build_trade_stat_boundary_snapshots",
                "source_table": "trade",
                "order_table_read": False,
                "cancel_table_read": False,
                "query_interval": f"data_time < {day} 09:33:00",
                "boundaries": ["09:30:00 pre", "09:33:00 pre"],
                "window": "[09:30:00,09:33:00)",
                "codes": int(result["code"].nunique()),
                "requested_codes": len(codes),
                "requested_codes_sha256": hashlib.sha256("\n".join(codes).encode("utf-8")).hexdigest(),
                "rows": len(result),
                "query_rows": int(metrics.rows),
                "query_bytes": int(metrics.bytes_read),
                "peak_rss_bytes": int(metrics.peak_rss_bytes),
                "first_row_seconds": float(metrics.first_row_seconds),
                "elapsed_seconds": time.perf_counter() - started,
                "parquet_sha256": _sha256_file(destination),
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            _atomic_write_json(manifest, manifest_path)
            return manifest
        except BaseException as exc:  # noqa: BLE001 - retry one immutable day query.
            last_error = exc
            if attempt >= retries:
                raise
    assert last_error is not None
    raise last_error


def _compute_daily_ic_shards(
    *,
    panel_shards: Mapping[str, Path],
    labels: pd.DataFrame,
    factor_meta: pd.DataFrame,
    root: Path,
    workers: int,
    resume: bool,
) -> pd.DataFrame:
    existing = _dated_shards(root)
    pending = [
        day
        for day in panel_shards
        if not (
            resume
            and day in existing
            and _valid_parquet_rows(existing[day], len(factor_meta) * len(LABEL_COLUMNS))
        )
    ]
    grouped = {day: frame.copy() for day, frame in labels.groupby("date", sort=False)}
    if pending:
        print(f"computing {len(pending)} daily IC shards with {workers} processes", flush=True)
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(
                    _compute_one_daily_ic,
                    str(panel_shards[day]),
                    grouped.get(day, labels.iloc[0:0].copy()),
                    factor_meta,
                ): day
                for day in pending
            }
            for done, future in enumerate(as_completed(futures), start=1):
                day = futures[future]
                _atomic_write_parquet(future.result(), root / f"date={day}.parquet")
                if done % 20 == 0 or done == len(pending):
                    print(f"daily IC {done}/{len(pending)}", flush=True)
    shards = _dated_shards(root)
    missing = sorted(set(panel_shards).difference(shards))
    if missing:
        raise ValueError(f"daily IC shards are incomplete: {missing[:5]}")
    return pd.concat([pd.read_parquet(shards[day]) for day in panel_shards], ignore_index=True)


def _compute_one_daily_ic(
    panel_path: str,
    labels_day: pd.DataFrame,
    factor_meta: pd.DataFrame,
) -> pd.DataFrame:
    factor_columns = factor_meta["formal_column"].astype(str).tolist()
    panel = pd.read_parquet(panel_path, columns=["code", "date", *factor_columns])
    panel["code"] = panel["code"].astype(str).str.zfill(6)
    panel["date"] = pd.to_datetime(panel["date"], errors="coerce").dt.date.astype(str)
    labels_day = labels_day.copy()
    labels_day["code"] = labels_day["code"].astype(str).str.zfill(6)
    labels_day["date"] = pd.to_datetime(labels_day["date"], errors="coerce").dt.date.astype(str)
    return daily_cross_sectional_ics(panel, labels_day, factor_meta)


def _label_audit(labels: pd.DataFrame) -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    for day, group in labels.groupby("date", sort=True):
        rows.append(
            {
                "date": day,
                "target_date": group["target_date"].dropna().iloc[0]
                if group["target_date"].notna().any()
                else "",
                "factor_panel_rows": len(group),
                "valid_d1_l1_anchor": int(group["price_d1_l1_0933_close"].notna().sum()),
                "valid_d2_open_label": int(group[LABEL_D2_OPEN].notna().sum()),
                "valid_d2_l1_vwap_label": int(group[LABEL_D2_VWAP_3M].notna().sum()),
            }
        )
    return pd.DataFrame(rows)


def _wide_comparison(summary: pd.DataFrame, factor_meta: pd.DataFrame) -> pd.DataFrame:
    result = factor_meta.loc[
        :, ["record_id", "base_factor_id", "specification_id", "short_alias", "formal_column", "aggregation"]
    ].copy()
    aliases = {LABEL_D2_OPEN: "d2_open", LABEL_D2_VWAP_3M: "d2_l1_vwap0930_0933"}
    for period in DEFAULT_PERIODS:
        for label in LABEL_COLUMNS:
            selected = summary.loc[
                summary["period"].eq(period.period_id) & summary["label"].eq(label),
                ["record_id", "IC", "Rank_IC", "ICIR"],
            ].set_index("record_id")
            prefix = f"{period.period_id}__{aliases[label]}"
            for metric in ("IC", "Rank_IC", "ICIR"):
                result[f"{prefix}__{metric}"] = result["record_id"].map(selected[metric])
    return result


def _render_readme(
    summary: pd.DataFrame,
    panel_dates: Sequence[str],
    date_mapping: Mapping[str, str | None],
) -> str:
    counts = (
        summary.groupby(["period", "label"], sort=False)["n_days"]
        .agg(["min", "max"])
        .reset_index()
    )
    coverage_lines = [
        f"| {row.period} | {row.label} | {int(row.min)} | {int(row.max)} |"
        for row in counts.itertuples(index=False)
    ]
    return "\n".join(
        [
            "# Open3m 隔日 count 因子三版本比较",
            "",
            "- 因子：复用现有 D1 09:30–09:33 面板的 55 个 `_c`；不含 `_q/_a`。",
            "- 标签价格：现有 L2→L1 快照工作流的成交统计投影；没有用原始逐笔直接聚合 VWAP。",
            "- 每个股票日只有两个状态：严格早于 09:30，以及严格早于 09:33。",
            "- 3m VWAP：两个 L1 状态的累计成交额差 / 累计成交量差，对应 `[09:30,09:33)`。",
            "- 为最快执行，只读取 `trade`；所需的 last/open/cum_vol/cum_amt 与订单簿档位无关，因此不读 order/cancel、不生成全日网格。",
            "- D1 锚点：D1 09:33 前状态的 last；D2 open：D2 09:33 前状态的 open。",
            "- 跨日复权：公司 Doris L1 `daily_bar + adjustment_factor`，未调用 RQData。",
            "- `IC`：日度截面 Pearson IC 的时间均值；等于 `mean_pearson`。",
            "- `Rank_IC`：日度截面 Spearman IC 的时间均值。",
            "- `ICIR`：mean(daily Rank IC) / std(daily Rank IC, ddof=1)，未年化；等于 `icir_raw`。",
            "",
            f"D1 范围：{min(panel_dates)}–{max(panel_dates)}，{len(panel_dates)} 日；最后一个 D2 为 {date_mapping[max(panel_dates)]}。",
            "",
            "## 文件",
            "",
            "- `results/comparison_table_long.csv/parquet`：330 行主表；IC、Rank_IC、ICIR 相邻。",
            "- `results/comparison_table_wide.csv`：55 行横向比较表。",
            "- `results/daily_ic.parquet`：日度 IC 明细。",
            "- `labels/label_coverage_by_date.csv`：每日标签覆盖审计。",
            "",
            "## 有效 IC 日数范围",
            "",
            "| period | label | min_n_days | max_n_days |",
            "|---|---|---:|---:|",
            *coverage_lines,
            "",
        ]
    )


def _validate_boundary_prices(frame: pd.DataFrame, dates: Sequence[str]) -> None:
    if frame.duplicated(["code", "date"]).any():
        raise ValueError("collapsed L1 boundary prices contain duplicate keys")
    missing = sorted(set(dates).difference(frame["date"].unique()))
    if missing:
        raise ValueError(f"collapsed L1 boundary prices have no observations for: {missing}")
    if (frame["volume_l1_0930_0933"] < 0).any() or (
        frame["turnover_l1_0930_0933"] < -1e-6
    ).any():
        raise ValueError("L1 cumulative snapshot fields decreased across the window")


def _validate_summary(summary: pd.DataFrame, factor_meta: pd.DataFrame) -> None:
    expected = len(DEFAULT_PERIODS) * len(LABEL_COLUMNS) * len(factor_meta)
    if len(summary) != expected:
        raise ValueError(f"summary row count differs: expected {expected}, got {len(summary)}")
    if set(summary["aggregation"]) != {"count"}:
        raise ValueError("summary contains a non-count factor")
    if set(summary["record_id"]) != set(factor_meta["record_id"]):
        raise ValueError("summary factor inventory differs from the active count registry")
    for left, right in (("IC", "mean_pearson"), ("Rank_IC", "mean_rank_ic"), ("ICIR", "icir_raw")):
        if not np.allclose(summary[left], summary[right], equal_nan=True):
            raise ValueError(f"metric alias mismatch: {left} != {right}")
    columns = summary.columns.tolist()
    start = columns.index("IC")
    if columns[start : start + 3] != ["IC", "Rank_IC", "ICIR"]:
        raise ValueError("IC, Rank_IC and ICIR are not adjacent")


def _validate_panel_columns(
    panel_shards: Mapping[str, Path], factor_meta: pd.DataFrame
) -> None:
    expected = set(factor_meta["formal_column"].astype(str))
    for day in (min(panel_shards), max(panel_shards)):
        columns = set(pq.ParquetFile(panel_shards[day]).schema_arrow.names)
        missing = sorted(expected.difference(columns))
        if missing:
            raise ValueError(f"panel {day} is missing count columns: {missing[:3]}")


def _load_panel_keys(panel_shards: Mapping[str, Path]) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for day, path in panel_shards.items():
        frame = pd.read_parquet(path, columns=["code"])
        frame["code"] = frame["code"].astype(str).str.zfill(6)
        frame["date"] = day
        frames.append(frame)
    result = pd.concat(frames, ignore_index=True)
    if result.duplicated(["code", "date"]).any():
        raise ValueError("factor panel contains duplicate stock-day keys")
    return result


def _valid_boundary_shard(
    parquet_path: Path,
    manifest_path: Path,
    *,
    day: str,
    codes: Sequence[str],
) -> bool:
    if not parquet_path.is_file() or not manifest_path.is_file():
        return False
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        rows = pq.ParquetFile(parquet_path).metadata.num_rows
        return bool(
            manifest.get("status") == "complete"
            and manifest.get("schema_version") == BOUNDARY_SCHEMA_VERSION
            and manifest.get("date") == day
            and manifest.get("requested_codes_sha256")
            == hashlib.sha256("\n".join(codes).encode("utf-8")).hexdigest()
            and manifest.get("rows") == rows
            and rows % 2 == 0
            and manifest.get("parquet_sha256") == _sha256_file(parquet_path)
        )
    except (OSError, ValueError, json.JSONDecodeError):
        return False


def _valid_parquet_rows(path: Path, expected_rows: int) -> bool:
    try:
        return path.is_file() and pq.ParquetFile(path).metadata.num_rows == expected_rows
    except (OSError, ValueError):
        return False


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
    parser.add_argument("--output-root", required=True)
    parser.add_argument("--registry", default=str(DEFAULT_REGISTRY))
    parser.add_argument("--extract-workers", type=int, default=8)
    parser.add_argument("--parser-threads", type=int, default=2)
    parser.add_argument("--compute-workers", type=int, default=int(os.getenv("SIRUI_COMPUTE_WORKERS", "16")))
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--no-resume", action="store_true")
    parser.add_argument("--extract-only", action="store_true")
    parser.add_argument("--max-extract-dates", type=int)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    run_comparison(
        source_root=args.source_root,
        output_root=args.output_root,
        registry_path=args.registry,
        extract_workers=args.extract_workers,
        parser_threads=args.parser_threads,
        compute_workers=args.compute_workers,
        retries=args.retries,
        resume=not args.no_resume,
        extract_only=args.extract_only,
        max_extract_dates=args.max_extract_dates,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
