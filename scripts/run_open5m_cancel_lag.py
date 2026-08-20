#!/usr/bin/env python3
"""Plan or execute the frozen Open5m SSE/SZSE cancel-lag study."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from typing import Mapping, Sequence

import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
for source in (
    REPO_ROOT / "因子" / "algobench" / "src",
    REPO_ROOT / "因子" / "lowlat" / "src",
    REPO_ROOT / "lv2_snapshot_workspace" / "src",
):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))

from algobench.cancel_lag_distribution import (  # noqa: E402
    CancelLagConsumer,
    aggregate_cancel_lag_days,
    completed_cancel_lag_dates,
    finalize_cancel_lag_day,
    load_cancel_lag_calendar,
    load_cancel_lag_study_config,
    load_cancel_lag_universe,
)
from algobench.cancel_lag_fast import (  # noqa: E402
    build_fast_task_records,
    reduce_cancel_lag_day_in_doris,
)
from snapshot.io import DataTimeInterval  # noqa: E402
from snapshot.query_plan import (  # noqa: E402
    QueryPlan,
    QueryTelemetry,
    append_query_telemetry,
)
from snapshot.scheduler import DailyScheduler, SchedulerSettings  # noqa: E402


DEFAULT_SOURCE_RUN = Path(
    "/home/wenjie/hdd-store/outputs/sirui/open5m_count_proxy_bank/"
    "open5m_full_history_20250102_20260630_20260808T205904CST_f80a443"
)
DEFAULT_DATE_CONTRACT = DEFAULT_SOURCE_RUN / "run/history_contract/INTERVAL_CONTRACT.json"
DEFAULT_REFERENCE_ROOT = Path("/home/wenjie/hdd-store/outputs/sirui/algobench")
DEFAULT_SSE_INSTRUMENTS_CACHE = Path(
    "/home/wenjie/hdd-store/outputs/sirui/open5m-cancel-lag-reference/"
    "xshg_instruments_20260630.parquet"
)
DEFAULT_PROGRESS_HOT_ROOT = Path("/tmp/sirui-open5m-cancel-lag-progress")
EXPECTED_EVIDENCE_DATE_COUNT = 359
EXPECTED_STUDY_DATE_COUNT = 116
STUDY_START = "2026-01-05"
STUDY_END = "2026-06-30"
REQUIRED_COLUMNS_BY_TABLE = {
    "order": (
        "seq",
        "channel_no",
        "code",
        "qty",
        "price",
        "data_time",
        "side",
        "order_id",
        "ord_type",
    ),
    "trade": (
        "seq",
        "channel_no",
        "code",
        "qty",
        "price",
        "data_time",
        "bid_id",
        "ask_id",
    ),
    "cancel": (
        "seq",
        "channel_no",
        "code",
        "qty",
        "data_time",
        "order_id",
    ),
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--extract-workers", type=int, required=True)
    parser.add_argument("--compute-workers", type=int, required=True)
    parser.add_argument("--parser-threads", type=int, required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    parser.add_argument("--compute-queue-depth", type=int, default=32)
    parser.add_argument("--materialized-day-limit", type=int, default=2)
    parser.add_argument(
        "--engine",
        choices=("fast_doris", "lifecycle"),
        default="fast_doris",
    )
    parser.add_argument(
        "--progress-hot-root",
        type=Path,
        default=Path(
            os.environ.get(
                "SIRUI_OPEN5M_PROGRESS_HOT_ROOT", DEFAULT_PROGRESS_HOT_ROOT
            )
        ),
    )
    parser.add_argument("--codes", nargs="*", default=None)
    parser.add_argument(
        "--source-date-contract",
        type=Path,
        default=Path(
            os.environ.get("SIRUI_OPEN5M_INTERVAL_CONTRACT", DEFAULT_DATE_CONTRACT)
        ),
    )
    parser.add_argument(
        "--reference-root",
        type=Path,
        default=Path(
            os.environ.get("SIRUI_REFERENCE_ALGOBENCH_ROOT", DEFAULT_REFERENCE_ROOT)
        ),
    )
    parser.add_argument(
        "--sse-instruments-cache",
        type=Path,
        default=Path(
            os.environ.get(
                "SIRUI_OPEN5M_SSE_INSTRUMENTS_CACHE",
                DEFAULT_SSE_INSTRUMENTS_CACHE,
            )
        ),
    )
    return parser


def load_accepted_study_dates(
    source_path: str | Path,
    *,
    reference_root: str | Path | None = None,
) -> tuple[tuple[str, ...], Path, str]:
    """Verify accepted full-history evidence and return its 2026H1 slice."""

    initial = Path(source_path).expanduser().resolve()
    queue = [initial]
    visited: set[Path] = set()
    candidates: list[tuple[tuple[str, ...], Path]] = []
    frozen_contracts: list[tuple[int, str, Path]] = []
    while queue:
        path = queue.pop(0)
        if path in visited or not path.is_file():
            continue
        visited.add(path)
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        count = payload.get("accepted_trading_date_count")
        digest = payload.get("accepted_trading_dates_sha256")
        if isinstance(count, int) and isinstance(digest, str):
            frozen_contracts.append((count, digest, path))
        for key in (
            "accepted_trading_dates",
            "requested_trading_dates",
            "data_complete_prefix_dates",
            "trading_dates",
        ):
            values = payload.get(key)
            if isinstance(values, list):
                dates = _canonical_dates(values)
                if dates:
                    candidates.append((dates, path))
        for nested_key, nested_value in _walk_mappings(payload):
            candidate_path = nested_value.get("path")
            if not isinstance(candidate_path, str) or not candidate_path:
                continue
            if not any(
                token in nested_key.lower()
                for token in ("complete", "calendar", "readiness", "date")
            ):
                continue
            resolved = Path(candidate_path).expanduser()
            if not resolved.is_absolute():
                resolved = path.parent / resolved
            queue.append(resolved.resolve())
    matches = [
        item for item in candidates if len(item[0]) == EXPECTED_EVIDENCE_DATE_COUNT
    ]
    if not matches:
        frozen = [
            item
            for item in frozen_contracts
            if item[0] == EXPECTED_EVIDENCE_DATE_COUNT
        ]
        if reference_root is None or not frozen:
            observed = sorted({len(item[0]) for item in candidates})
            raise ValueError(
                "accepted Open5m evidence does not expose the frozen 359-day "
                f"calendar or a verifiable calendar hash; observed counts={observed}"
            )
        full_dates = load_cancel_lag_calendar(
            reference_root, start="2025-01-02", end="2026-06-30"
        )
        expected_count, expected_digest, selected_path = frozen[0]
        if (
            len(full_dates) != expected_count
            or _sequence_hash(full_dates) != expected_digest
        ):
            raise ValueError(
                "accepted L1 calendar does not match the frozen 359-day evidence hash"
            )
    else:
        full_dates, selected_path = matches[0]
    if full_dates[0] != "2025-01-02" or full_dates[-1] != STUDY_END:
        raise ValueError("accepted 359-day evidence calendar has the wrong bounds")
    study_dates = tuple(
        day for day in full_dates if STUDY_START <= day <= STUDY_END
    )
    if (
        len(study_dates) != EXPECTED_STUDY_DATE_COUNT
        or study_dates[0] != STUDY_START
        or study_dates[-1] != STUDY_END
    ):
        raise ValueError("accepted evidence does not contain the frozen 116-day 2026H1 calendar")
    return study_dates, selected_path, _sha256_file(selected_path)


def build_research_manifest(
    *,
    args: argparse.Namespace,
    source_dates: Sequence[str],
    selected_dates: Sequence[str],
    date_source: Path,
    date_source_sha256: str,
    universe: pd.DataFrame,
    config_hash: str,
) -> dict[str, object]:
    universe_rows = [
        f"{row.date}|{row.market}|{row.code}"
        for row in universe.itertuples(index=False)
    ]
    per_market = {
        market: int(universe["market"].eq(market).sum())
        for market in ("szse", "sse")
    }
    daily_counts = {
        day: {
            market: int(
                (universe["date"].eq(day) & universe["market"].eq(market)).sum()
            )
            for market in ("szse", "sse")
        }
        for day in selected_dates
    }
    return {
        "schema_version": "open5m-cancel-lag-run-manifest-v1",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "mode": "execute" if args.execute else "manifest_only",
        "engine": args.engine,
        "config_path": str(Path(args.config).resolve()),
        "config_sha256": config_hash,
        "start": args.start,
        "end": args.end,
        "source_date_count": len(source_dates),
        "selected_date_count": len(selected_dates),
        "accepted_dates": list(selected_dates),
        "accepted_dates_sha256": _sequence_hash(selected_dates),
        "date_source_path": str(date_source),
        "date_source_sha256": date_source_sha256,
        "reference_root": str(Path(args.reference_root).resolve()),
        "sse_instruments_cache": {
            "path": str(Path(args.sse_instruments_cache).resolve()),
            "sha256": _sha256_file(Path(args.sse_instruments_cache).resolve()),
        },
        "stock_day_counts": {
            **per_market,
            "combined": int(len(universe)),
        },
        "daily_universe_counts": daily_counts,
        "universe_sha256": _sequence_hash(universe_rows),
        "resources": {
            "extract_workers": args.extract_workers,
            "compute_workers": args.compute_workers,
            "compute_queue_depth": args.compute_queue_depth,
            "parser_threads": args.parser_threads,
            "materialized_day_limit": args.materialized_day_limit,
            "worker_internal_threads": 1,
            "progress_hot_root": str(Path(args.progress_hot_root).resolve()),
            "progress_checkpoint_interval_seconds": 60,
        },
        "query_contract": {
            "tables": ["order", "trade", "cancel"],
            "queries_per_table_per_date_max": 1,
            "data_time_start_inclusive": "09:30:00",
            "data_time_end_exclusive": "09:35:00",
            "histogram_interval": "[09:30:00,09:35:00)",
            "quality_context_end_exclusive": "09:35:00",
            "fast_doris_generated_read_only_sql": args.engine == "fast_doris",
            "table_parallelism": 3 if args.engine == "lifecycle" else 1,
            "order_by_code_only": args.engine == "lifecycle",
            "columns_by_table": (
                REQUIRED_COLUMNS_BY_TABLE if args.engine == "lifecycle" else {}
            ),
            "raw_rows_persisted": False,
        },
    }


def build_cancel_lag_query_plan(day: str, codes: Sequence[str]) -> QueryPlan:
    """Build the lifecycle-oracle plan including pre-open context."""

    return QueryPlan.create(
        day,
        codes,
        tables=("order", "trade", "cancel"),
        data_time_upper_bound=f"{day} 09:35:00",
        columns_by_table=REQUIRED_COLUMNS_BY_TABLE,
        table_parallelism=3,
        order_by_code_only=True,
    )


def run(args: argparse.Namespace) -> int:
    started = time.perf_counter()
    config = load_cancel_lag_study_config(args.config)
    if args.start != config.start.isoformat() and args.start < config.start.isoformat():
        raise ValueError("--start is outside the frozen study range")
    if args.end > config.end.isoformat() or args.start > args.end:
        raise ValueError("--end is outside the frozen study range")
    source_dates, date_source, source_sha = load_accepted_study_dates(
        args.source_date_contract,
        reference_root=args.reference_root,
    )
    selected_dates = tuple(
        day for day in source_dates if args.start <= day <= args.end
    )
    if not selected_dates:
        raise ValueError("selected interval contains no accepted trading dates")
    universe = load_cancel_lag_universe(
        args.reference_root,
        selected_dates,
        extra_instruments_path=args.sse_instruments_cache,
    )
    coverage = universe.groupby(["date", "market"]).size().unstack(fill_value=0)
    for market in ("szse", "sse"):
        if market not in coverage or coverage[market].le(0).any():
            missing = [
                day for day in selected_dates
                if day not in coverage.index or int(coverage.loc[day].get(market, 0)) <= 0
            ]
            raise ValueError(
                f"{market} universe is empty on accepted study dates: {missing[:10]}"
            )
    if args.codes:
        requested_codes = {str(value).split(".", 1)[0].zfill(6) for value in args.codes}
        missing_codes = sorted(requested_codes - set(universe["code"].astype(str)))
        if missing_codes:
            raise ValueError(f"requested canary codes are outside the universe: {missing_codes}")
        universe = universe[universe["code"].astype(str).isin(requested_codes)].copy()
        expected_rows = len(selected_dates) * len(requested_codes)
        if len(universe) != expected_rows:
            raise ValueError("canary codes are not active on every selected date")

    output_root = Path(args.output_root).expanduser().resolve()
    scratch_root = Path(args.scratch_root).expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    scratch_root.mkdir(parents=True, exist_ok=True)
    manifest = build_research_manifest(
        args=args,
        source_dates=source_dates,
        selected_dates=selected_dates,
        date_source=date_source,
        date_source_sha256=source_sha,
        universe=universe,
        config_hash=config.config_hash,
    )
    manifest_path = output_root / "RESEARCH_MANIFEST.json"
    _atomic_write_json(manifest_path, manifest)
    if not args.execute:
        print(json.dumps({"status": "manifest_only", "manifest": str(manifest_path)}))
        return 0

    completed = set(
        completed_cancel_lag_dates(output_root, config_hash=config.config_hash)
    )
    plans = []
    for day in selected_dates:
        if day in completed:
            continue
        codes = tuple(
            universe.loc[universe["date"].eq(day), "code"].astype(str).tolist()
        )
        plans.append(build_cancel_lag_query_plan(day, codes))

    progress_path = Path(args.progress_path).expanduser().resolve()
    progress_hot_path = (
        Path(args.progress_hot_root).expanduser().resolve()
        / f"{output_root.name}.scheduler.jsonl"
    )
    progress_hot_path.parent.mkdir(parents=True, exist_ok=True)

    def finalize_day(_date_record: object, records: Sequence[object]) -> None:
        day = str(getattr(_date_record, "date"))
        finalize_cancel_lag_day(
            day, records, output_root=output_root, config_hash=config.config_hash
        )
        completed.add(day)
        _atomic_write_json(
            progress_path,
            {
                "schema_version": "open5m-cancel-lag-progress-v1",
                "completed_date_count": len(completed),
                "completed_dates": sorted(completed),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )

    if plans and args.engine == "fast_doris":
        for plan in plans:
            result = reduce_cancel_lag_day_in_doris(plan.date, plan.codes or ())
            records = build_fast_task_records(
                result,
                plan.codes or (),
                config_hash=config.config_hash,
            )
            finalize_day(type("FastDate", (), {"date": plan.date})(), records)
            interval = DataTimeInterval(None, f"{plan.date} 09:35:00")
            for table in ("order", "trade", "cancel"):
                append_query_telemetry(
                    QueryTelemetry(
                        date=plan.date,
                        table=table,
                        code_count=len(plan.codes or ()),
                        rows=0,
                        bytes_read=result.stdout_bytes,
                        first_row_seconds=0.0,
                        elapsed_seconds=result.elapsed_seconds,
                        peak_rss_bytes=0,
                        planned_tables=("order", "trade", "cancel"),
                        data_time_intervals=(interval,),
                        table_parallelism=1,
                    ),
                    output_root=output_root,
                )
            _append_jsonl(
                output_root / "performance/fast_doris_daily.jsonl",
                {
                    "schema_version": "open5m-cancel-lag-fast-doris-v1",
                    "date": plan.date,
                    "code_count": len(plan.codes or ()),
                    "elapsed_seconds": result.elapsed_seconds,
                    "stdout_bytes": result.stdout_bytes,
                    "result_rows": result.result_rows,
                    "input_rows_by_market": dict(result.input_rows_by_market),
                },
            )
    elif plans:
        settings = SchedulerSettings.from_env(
            extract_workers=args.extract_workers,
            compute_workers=args.compute_workers,
            compute_queue_depth=args.compute_queue_depth,
            parser_threads_per_stream=args.parser_threads,
            materialized_day_limit=args.materialized_day_limit,
            worker_internal_threads=1,
        )
        scheduler = DailyScheduler(
            settings,
            telemetry_sink=lambda item: append_query_telemetry(
                item, output_root=output_root
            ),
        )
        scheduler.register(
            "cancel_lag",
            CancelLagConsumer(str(Path(args.config).resolve()), str(output_root)),
        )
        scheduler.run(
            plans,
            manifest_path=output_root / "scheduler_manifest.jsonl",
            progress_path=output_root / "progress" / "scheduler.jsonl",
            progress_hot_path=progress_hot_path,
            progress_checkpoint_interval_seconds=60,
            on_day_complete=finalize_day,
        )
    if set(selected_dates) != completed:
        missing = sorted(set(selected_dates) - completed)
        raise RuntimeError(f"run ended without committed dates: {missing[:10]}")
    aggregate_cancel_lag_days(output_root, expected_dates=selected_dates)
    _atomic_write_json(
        output_root / "BUSINESS_RUN_COMPLETE.json",
        {
            "schema_version": "open5m-cancel-lag-business-run-v1",
            "status": "complete",
            "completed_date_count": len(completed),
            "wall_seconds": time.perf_counter() - started,
            "completed_at": datetime.now(timezone.utc).isoformat(),
        },
    )
    return 0


def _append_jsonl(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(
            json.dumps(dict(payload), ensure_ascii=False, sort_keys=True) + "\n"
        )


def _canonical_dates(values: Sequence[object]) -> tuple[str, ...]:
    dates = tuple(str(pd.Timestamp(value).date()) for value in values)
    if not dates or tuple(sorted(dict.fromkeys(dates))) != dates:
        return ()
    return dates


def _walk_mappings(payload: Mapping[str, object], prefix: str = ""):
    for key, value in payload.items():
        identity = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            yield identity, value
            yield from _walk_mappings(value, identity)


def _sequence_hash(values: Sequence[str]) -> str:
    return hashlib.sha256(("\n".join(values) + "\n").encode("utf-8")).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(dict(payload), ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    return run(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
