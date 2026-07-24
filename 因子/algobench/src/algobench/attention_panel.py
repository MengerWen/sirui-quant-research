"""Resumable, column-projected daily panel engine for PLAN 13 attention factors."""

from __future__ import annotations

import hashlib
import inspect
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

import pandas as pd
import pyarrow.parquet as pq

from .attention import (
    ATTENTION_FACTOR_COLUMNS,
    TRACE_NAMES,
    AttentionStockDayResult,
    build_attention_stock_day,
    factor_registry_hash,
)
from .config import BenchConfig
from .paths import (
    attention_panel_period_manifest_path,
    attention_panel_shard_manifest_path,
    attention_panel_shard_path,
    attention_panel_snapshot_path,
    ensure_reuse_paths,
    rqdata_raw_path,
)
from .universe import ATTENTION_UNIVERSE_COLUMNS, build_attention_universe


TABLE_NAMES = ("order", "trade", "cancel")
LEGACY_WINDOW_VERSION = "legacy_continuous_v0"


@dataclass(frozen=True)
class AttentionPanelRun:
    dates: tuple[str, ...]
    processed_dates: tuple[str, ...]
    skipped_dates: tuple[str, ...]
    shard_paths: tuple[Path, ...]
    manifests: tuple[dict[str, object], ...]


StockDayBuilder = Callable[..., AttentionStockDayResult]


@dataclass(frozen=True)
class AttentionPanelConsumer:
    """Picklable attention-factor consumer for a shared stock-day slice."""

    cfg: BenchConfig
    metadata: dict[tuple[str, str], dict[str, object]]
    stock_day_builder: StockDayBuilder
    benchmark_sresp: bool
    window_version: str

    def __post_init__(self) -> None:
        from .event_windows import FORMAL_WINDOW_VERSION

        allowed = {LEGACY_WINDOW_VERSION, FORMAL_WINDOW_VERSION}
        if self.window_version not in allowed:
            raise ValueError(
                f"window_version must be one of {sorted(allowed)}, "
                f"got {self.window_version!r}"
            )

    def __call__(self, item):
        from snapshot.scheduler import ConsumerOutput

        from .data import events_from_tables
        from .event_windows import FORMAL_WINDOW_VERSION, split_event_windows

        event_started = time.perf_counter()
        if self.window_version == FORMAL_WINDOW_VERSION:
            full_day_events = events_from_tables(
                item.order,
                item.trade,
                item.cancel,
                self.cfg,
                continuous_only=False,
                passthrough_vendor_side=True,
            )
            event_windows = split_event_windows(full_day_events)
            factor_events = event_windows.evidence_events
            event_window_rows = event_windows.row_counts
        else:
            # Preserve the historical 27-column baseline exactly.  Formal
            # score_v1 consumers must opt into FORMAL_WINDOW_VERSION and use
            # independently versioned output paths.
            factor_events = events_from_tables(
                item.order,
                item.trade,
                item.cancel,
                self.cfg,
            )
            event_window_rows = {LEGACY_WINDOW_VERSION: len(factor_events)}
        event_seconds = time.perf_counter() - event_started
        factor_started = time.perf_counter()
        builder_kwargs = {"code": item.code, "date": item.date, "cfg": self.cfg}
        if self.benchmark_sresp:
            builder_kwargs["benchmark_sresp"] = True
        result = self.stock_day_builder(
            factor_events,
            **builder_kwargs,
        )
        factor_seconds = time.perf_counter() - factor_started
        row = result.row.copy()
        for column, value in self.metadata.get((item.date, item.code), {}).items():
            if column not in {"code", "date"}:
                row[column] = value
        return ConsumerOutput(
            artifact_paths=(
                str(attention_panel_shard_path(self.cfg.output_root, item.date)),
            ),
            payload={
                "row": row,
                "table_rows": {
                    "order": len(item.order),
                    "trade": len(item.trade),
                    "cancel": len(item.cancel),
                },
                "event_seconds": event_seconds,
                "factor_seconds": factor_seconds,
                "event_window_rows": event_window_rows,
            },
        )


def authoritative_table_columns(cfg: BenchConfig) -> dict[str, tuple[str, ...]]:
    """Return the only allowed raw schema authority: snapshot.io.TABLE_COLUMNS."""
    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    from snapshot.io import TABLE_COLUMNS

    if set(TABLE_COLUMNS) != set(TABLE_NAMES):
        raise RuntimeError(f"snapshot.io.TABLE_COLUMNS tables changed: {sorted(TABLE_COLUMNS)}")
    return {name: tuple(TABLE_COLUMNS[name]) for name in TABLE_NAMES}


def expected_attention_dates(
    cfg: BenchConfig,
    *,
    start_date: str,
    end_date: str,
) -> list[str]:
    start = str(start_date)
    end = str(end_date)
    raw_root = rqdata_raw_path(cfg.output_root)
    calendar = _read_parquet_files(
        sorted((raw_root / "trading_calendar").rglob("*.parquet")),
        columns=["date"],
    )
    if calendar.empty:
        raise FileNotFoundError("cached trading_calendar is required for attention panel")
    calendar_dates = set(calendar["date"].map(_normalise_date))
    availability_dates = {
        path.name.split("=", 1)[1]
        for path in (raw_root / "doris_l2_availability").glob("date=*")
        if path.is_dir() and "=" in path.name
    }
    return sorted(day for day in calendar_dates & availability_dates if start <= day <= end)


def period_dates(cfg: BenchConfig, period: str) -> list[str]:
    periods = cfg.raw.get("evaluation", {}).get("periods", {})
    if period not in periods:
        raise ValueError(f"unknown attention period: {period!r}")
    bounds = periods[period]
    if not isinstance(bounds, (list, tuple)) or len(bounds) != 2:
        raise ValueError(f"invalid evaluation.periods.{period}: {bounds!r}")
    dates = expected_attention_dates(cfg, start_date=str(bounds[0]), end_date=str(bounds[1]))
    if not dates:
        raise FileNotFoundError(f"no cached trading/L2 dates found for attention period {period}")
    return dates


def load_attention_universe(cfg: BenchConfig, dates: Sequence[str]) -> pd.DataFrame:
    requested = sorted(dict.fromkeys(str(day) for day in dates))
    if not requested:
        return pd.DataFrame(columns=ATTENTION_UNIVERSE_COLUMNS)
    raw_root = rqdata_raw_path(cfg.output_root)
    instruments = _read_parquet_files(
        sorted((raw_root / "instruments").rglob("*.parquet")),
        columns=["code", "exchange", "security_type", "board_type", "listed_date", "de_listed_date"],
    )
    availability_paths = [
        path
        for day in requested
        for path in sorted((raw_root / "doris_l2_availability" / f"date={day}").glob("*.parquet"))
    ]
    availability = _read_parquet_files(availability_paths, columns=["code", "date"])
    st_paths = _paths_overlapping_dates(raw_root / "st_status", requested)
    st_status = _read_parquet_files(st_paths, columns=["code", "date", "is_st"])
    if not st_status.empty:
        st_status["date"] = st_status["date"].map(_normalise_date)
        st_status = st_status[st_status["date"].isin(requested)].copy()
    if instruments.empty:
        raise FileNotFoundError("cached instruments is required for attention panel")
    if availability.empty:
        raise FileNotFoundError(f"cached doris_l2_availability is missing for dates={requested}")
    return build_attention_universe(
        instruments=instruments,
        l2_availability=availability,
        st_status=st_status,
    )


def run_attention_panel(
    cfg: BenchConfig,
    *,
    dates: Sequence[str],
    codes: Sequence[str] | None = None,
    force: bool = False,
    stock_day_builder: StockDayBuilder = build_attention_stock_day,
    benchmark_sresp: bool = False,
    extract_workers: int | None = 4,
    compute_workers: int | None = 8,
    parser_threads_per_stream: int | None = 8,
    extraction_executor_factory=None,
    compute_executor_factory=None,
) -> AttentionPanelRun:
    requested_dates = tuple(sorted(dict.fromkeys(str(day) for day in dates)))
    if not requested_dates:
        raise ValueError("attention panel requires at least one explicit date")
    if benchmark_sresp and not force:
        raise ValueError("SRESP benchmark requires force=True to avoid cached timing")
    if benchmark_sresp and stock_day_builder is not build_attention_stock_day:
        raise ValueError("SRESP benchmark requires the default attention stock-day builder")
    universe = load_attention_universe(cfg, requested_dates)
    code_filter = {_normalise_code(code) for code in codes or []}
    if code_filter:
        universe = universe[universe["code"].isin(code_filter)].copy()
    unknown = code_filter.difference(set(universe["code"]))
    if unknown:
        raise ValueError(f"requested codes are not eligible on any requested date: {sorted(unknown)}")

    processed: list[str] = []
    skipped: list[str] = []
    shard_paths: list[Path] = []
    manifests: list[dict[str, object]] = []
    contexts: dict[str, dict[str, object]] = {}
    plans = []
    consumer_metadata: dict[tuple[str, str], dict[str, object]] = {}
    for day in requested_dates:
        day_universe = universe[universe["date"].astype(str).eq(day)].copy()
        expected_codes = day_universe["code"].astype(str).sort_values().tolist()
        fingerprint = _day_fingerprint(cfg, day, expected_codes)
        shard_path = attention_panel_shard_path(cfg.output_root, day)
        manifest_path = attention_panel_shard_manifest_path(cfg.output_root, day)
        if not force and _completed_shard_matches(shard_path, manifest_path, fingerprint):
            skipped.append(day)
            shard_paths.append(shard_path)
            manifests.append(_read_json(manifest_path))
            continue
        metadata = day_universe.set_index("code").to_dict(orient="index")
        contexts[day] = {
            "expected_codes": expected_codes,
            "fingerprint": fingerprint,
            "shard_path": shard_path,
            "manifest_path": manifest_path,
            "metadata": metadata,
        }
        consumer_metadata.update(
            {(day, code): dict(values) for code, values in metadata.items()}
        )
        if expected_codes:
            ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
            from snapshot.query_plan import QueryPlan

            plans.append(QueryPlan.create(day, expected_codes))

    scheduler_run = None
    if plans:
        from snapshot.query_plan import append_query_telemetry
        from snapshot.scheduler import DailyScheduler, SchedulerSettings

        settings = SchedulerSettings.from_env(
            extract_workers=extract_workers,
            compute_workers=compute_workers,
            parser_threads_per_stream=parser_threads_per_stream,
        )
        scheduler_kwargs = {
            "telemetry_sink": lambda row: append_query_telemetry(
                row, output_root=cfg.output_root
            )
        }
        if extraction_executor_factory is not None:
            scheduler_kwargs["extraction_executor_factory"] = extraction_executor_factory
        if compute_executor_factory is not None:
            scheduler_kwargs["compute_executor_factory"] = compute_executor_factory
        elif stock_day_builder is not build_attention_stock_day:
            scheduler_kwargs["compute_executor_factory"] = ThreadPoolExecutor
        scheduler = DailyScheduler(settings, **scheduler_kwargs)
        scheduler.register(
            "algobench",
            AttentionPanelConsumer(
                cfg=cfg,
                metadata=consumer_metadata,
                stock_day_builder=stock_day_builder,
                benchmark_sresp=benchmark_sresp,
                window_version=LEGACY_WINDOW_VERSION,
            ),
        )
        scheduler_run = scheduler.run(
            plans,
            manifest_path=Path(cfg.output_root)
            / "attention"
            / f"scheduler_{requested_dates[0]}_{requested_dates[-1]}.jsonl",
            retain_successful_payloads_on_failure=True,
        )

    task_records = (
        {
            (task.date, task.code): task
            for task in scheduler_run.tasks
            if task.consumer == "algobench"
        }
        if scheduler_run is not None
        else {}
    )
    date_records = (
        {record.date: record for record in scheduler_run.dates}
        if scheduler_run is not None
        else {}
    )
    for day in requested_dates:
        if day not in contexts:
            continue
        context = contexts[day]
        expected_codes = context["expected_codes"]
        fingerprint = context["fingerprint"]
        shard_path = context["shard_path"]
        manifest_path = context["manifest_path"]
        metadata = context["metadata"]
        rows: list[pd.DataFrame] = []
        scanned_rows = {name: 0 for name in TABLE_NAMES}
        date_record = date_records.get(day)
        scan_seconds = float(date_record.elapsed_seconds) if date_record else 0.0
        factor_seconds = 0.0
        stock_day_factor_seconds: list[float] = []
        for code in expected_codes:
            task = task_records.get((day, code))
            if task is None:
                rows.append(
                    _error_row(
                        code,
                        day,
                        cfg,
                        (
                            date_record.error
                            if date_record is not None
                            else "scheduler produced no stock task record"
                        ),
                        metadata.get(code, {}),
                    )
                )
                continue
            if task.status == "done":
                payload = task.payload
                rows.append(payload["row"])
                for table, count in payload["table_rows"].items():
                    scanned_rows[table] += int(count)
                scan_seconds += float(payload["event_seconds"])
                factor_elapsed = float(payload["factor_seconds"])
            elif task.status == "skipped_no_data":
                factor_started = time.perf_counter()
                try:
                    result = stock_day_builder(
                        pd.DataFrame(), code=code, date=day, cfg=cfg
                    )
                    row = result.row.copy()
                    for column, value in metadata.get(code, {}).items():
                        if column not in {"code", "date"}:
                            row[column] = value
                except Exception as exc:
                    row = _error_row(code, day, cfg, exc, metadata.get(code, {}))
                rows.append(row)
                factor_elapsed = time.perf_counter() - factor_started
            else:
                rows.append(
                    _error_row(code, day, cfg, task.error, metadata.get(code, {}))
                )
                factor_elapsed = float(task.elapsed_seconds)
            factor_seconds += factor_elapsed
            stock_day_factor_seconds.append(factor_elapsed)

        panel = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()
        if not panel.empty:
            panel["code"] = panel["code"].map(_normalise_code)
            panel["date"] = panel["date"].map(_normalise_date)
            if panel.duplicated(["code", "date"]).any():
                raise RuntimeError(f"duplicate attention panel keys for {day}")
            panel = panel.sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)
        if len(panel) != len(expected_codes):
            raise RuntimeError(
                f"attention shard {day} lost tasks: expected={len(expected_codes)} output={len(panel)}"
            )
        write_started = time.perf_counter()
        _atomic_write_parquet(panel, shard_path)
        write_seconds = time.perf_counter() - write_started
        elapsed = scan_seconds + factor_seconds + write_seconds
        counts = panel.get("factor_status", pd.Series(dtype=str)).astype(str).value_counts().to_dict()
        stock_day_timing = _timing_distribution(stock_day_factor_seconds)
        manifest = {
            **fingerprint,
            "date": day,
            "expected_codes": expected_codes,
            "output_rows": int(len(panel)),
            "ok_count": int(counts.get("ok", 0)),
            "empty_count": int(counts.get("empty", 0)),
            "error_count": int(counts.get("error", 0)),
            "scanned_rows": scanned_rows,
            "timing_seconds": {
                "scan_and_event_build": float(scan_seconds),
                "factor_build": float(factor_seconds),
                "shard_write": float(write_seconds),
            },
            "stock_day_factor_timing_seconds": stock_day_timing,
            "benchmark_sresp": bool(benchmark_sresp),
            "elapsed_seconds": float(elapsed),
            "created_at": pd.Timestamp.now(tz="Asia/Shanghai").isoformat(),
        }
        _atomic_write_json(manifest, manifest_path)
        processed.append(day)
        shard_paths.append(shard_path)
        manifests.append(manifest)
    return AttentionPanelRun(
        dates=requested_dates,
        processed_dates=tuple(processed),
        skipped_dates=tuple(skipped),
        shard_paths=tuple(shard_paths),
        manifests=tuple(manifests),
    )


def load_attention_period(cfg: BenchConfig, *, period: str) -> pd.DataFrame:
    dates = period_dates(cfg, period)
    universe = load_attention_universe(cfg, dates)
    rows: list[pd.DataFrame] = []
    for day in dates:
        expected_codes = (
            universe.loc[universe["date"].astype(str).eq(day), "code"].astype(str).sort_values().tolist()
        )
        expected = _day_fingerprint(cfg, day, expected_codes)
        shard = attention_panel_shard_path(cfg.output_root, day)
        manifest_path = attention_panel_shard_manifest_path(cfg.output_root, day)
        if not shard.exists() or not manifest_path.exists():
            raise FileNotFoundError(f"required attention shard/manifest is missing for {period} {day}")
        manifest = _read_json(manifest_path)
        if not _manifest_matches(manifest, expected):
            raise RuntimeError(f"stale attention shard fingerprint for {period} {day}")
        frame = pd.read_parquet(shard)
        if len(frame) != len(expected_codes):
            raise RuntimeError(f"attention shard row count mismatch for {period} {day}")
        if frame.duplicated(["code", "date"]).any() or not frame["date"].astype(str).eq(day).all():
            raise RuntimeError(f"attention shard key/date mismatch for {period} {day}")
        if sorted(frame["code"].astype(str).tolist()) != expected_codes:
            raise RuntimeError(f"attention shard code set mismatch for {period} {day}")
        rows.append(frame)
    panel = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()
    if not panel.empty and panel.duplicated(["code", "date"]).any():
        raise RuntimeError(f"duplicate attention period keys: {period}")
    return panel.sort_values(["date", "code"], kind="mergesort").reset_index(drop=True)


def merge_attention_period(cfg: BenchConfig, *, period: str) -> tuple[Path, Path]:
    panel = load_attention_period(cfg, period=period)
    snapshot = attention_panel_snapshot_path(cfg.output_root, period)
    manifest_path = attention_panel_period_manifest_path(cfg.output_root, period)
    _atomic_write_parquet(panel, snapshot)
    bounds = cfg.raw["evaluation"]["periods"][period]
    manifest = {
        "period": period,
        "covered_start": str(bounds[0]),
        "covered_end": str(bounds[1]),
        "is_full_research_window": False,
        "rows": int(len(panel)),
        "dates": int(panel["date"].nunique()) if not panel.empty else 0,
        "codes": int(panel["code"].nunique()) if not panel.empty else 0,
        "error_count": int(panel["factor_status"].astype(str).eq("error").sum()) if not panel.empty else 0,
        "config_hash": cfg.config_hash,
        "factor_registry_hash": factor_registry_hash(),
    }
    _atomic_write_json(manifest, manifest_path)
    return snapshot, manifest_path


def _day_fingerprint(cfg: BenchConfig, date: str, expected_codes: Sequence[str]) -> dict[str, object]:
    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    from snapshot.io import TABLE_COLUMNS
    from snapshot.paths import DB_LOGIN_PATH, DB_NAME

    attention_source = Path(inspect.getsourcefile(build_attention_stock_day) or "")
    code_hash = hashlib.sha256(attention_source.read_bytes()).hexdigest()[:16]
    payload = {
        "date": date,
        "config_hash": cfg.config_hash,
        "factor_registry_hash": factor_registry_hash(),
        "attention_code_hash": code_hash,
        "source": {
            "engine": "Apache Doris",
            "database": DB_NAME,
            "login_path": DB_LOGIN_PATH,
            "query_scope": "one exact date and the full eligible universe per table SELECT",
            "table_columns": {name: list(TABLE_COLUMNS[name]) for name in TABLE_NAMES},
        },
        "expected_codes": list(expected_codes),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return {**payload, "fingerprint": hashlib.sha256(encoded).hexdigest()}


def _completed_shard_matches(
    shard: Path,
    manifest_path: Path,
    expected: dict[str, object],
) -> bool:
    if not shard.exists() or not manifest_path.exists():
        return False
    try:
        manifest = _read_json(manifest_path)
    except (OSError, json.JSONDecodeError):
        return False
    return _manifest_matches(manifest, expected)


def _manifest_matches(manifest: dict[str, object], expected: dict[str, object]) -> bool:
    keys = (
        "fingerprint",
        "config_hash",
        "factor_registry_hash",
        "attention_code_hash",
        "source",
        "expected_codes",
    )
    return all(manifest.get(key) == expected.get(key) for key in keys)


def _error_row(
    code: str,
    date: str,
    cfg: BenchConfig,
    exc: Exception | str,
    metadata: dict[str, object],
) -> pd.DataFrame:
    row: dict[str, object] = {
        "code": _normalise_code(code),
        "date": _normalise_date(date),
        "factor_status": "error",
        "factor_error": str(exc) if isinstance(exc, str) else f"{type(exc).__name__}: {exc}",
        "order_count": 0,
        "submit_qty_total": 0.0,
        "amount_weight_total": 0.0,
        "amount_weight_coverage": float("nan"),
        **{f"{trace}_order_count": 0 for trace in TRACE_NAMES},
        "config_hash": cfg.config_hash,
        "factor_registry_hash": factor_registry_hash(),
        **{column: float("nan") for column in ATTENTION_FACTOR_COLUMNS},
    }
    row.update({key: value for key, value in metadata.items() if key not in {"code", "date"}})
    return pd.DataFrame([row])


def _read_parquet_files(paths: Iterable[Path], *, columns: Sequence[str]) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for path in paths:
        try:
            available = set(pq.ParquetFile(path).schema_arrow.names)
            selected = [column for column in columns if column in available]
            frame = pq.ParquetFile(path).read(columns=selected).to_pandas()
        except (FileNotFoundError, OSError, ValueError):
            continue
        for column in columns:
            if column not in frame:
                frame[column] = pd.NA
        frames.append(frame[list(columns)])
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=list(columns))


def _paths_overlapping_dates(root: Path, dates: Sequence[str]) -> list[Path]:
    lower = min(dates)
    upper = max(dates)
    selected: list[Path] = []
    for path in sorted(root.rglob("*.parquet")):
        ranges = re.findall(r"\d{4}-\d{2}-\d{2}", path.name)
        if len(ranges) >= 2 and (ranges[1] < lower or ranges[0] > upper):
            continue
        selected.append(path)
    return selected


def _timing_distribution(values: Sequence[float]) -> dict[str, float | int]:
    measured = pd.Series(list(values), dtype="float64")
    if measured.empty:
        return {"count": 0, "p50": 0.0, "p90": 0.0, "p99": 0.0, "max": 0.0}
    return {
        "count": int(len(measured)),
        "p50": float(measured.quantile(0.50)),
        "p90": float(measured.quantile(0.90)),
        "p99": float(measured.quantile(0.99)),
        "max": float(measured.max()),
    }


def _normalise_code(value: object) -> str:
    text = value.decode("ascii", errors="ignore") if isinstance(value, (bytes, bytearray)) else str(value)
    digits = "".join(char for char in text.split(".", 1)[0] if char.isdigit())
    return digits[-6:].zfill(6) if digits else ""


def _normalise_date(value: object) -> str:
    parsed = pd.to_datetime(value, errors="coerce")
    return "" if pd.isna(parsed) else parsed.date().isoformat()


def _atomic_write_parquet(frame: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(f"{path}.tmp")
    frame.to_parquet(temporary, index=False)
    os.replace(temporary, path)


def _atomic_write_json(payload: dict[str, object], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(f"{path}.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def _read_json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))
