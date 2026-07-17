#!/usr/bin/env python3
"""Approval-gated Doris streaming benchmark.

The default invocation is a dry run: it validates and prints an exact benchmark
plan without opening a database connection. Live execution requires all of
``--execute``, the fixed approval token, an approval reference, an approved time
window, and an output path. Only aggregate telemetry is written; raw rows and
query stdout are never persisted.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import time
from typing import Any, Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT_SRC = REPO_ROOT / "lv2_snapshot_workspace" / "src"
if str(SNAPSHOT_SRC) not in sys.path:
    sys.path.insert(0, str(SNAPSHOT_SRC))

from snapshot.io import (  # noqa: E402
    StreamMetrics,
    iter_table_by_code,
    make_query_spec,
    validate_codes,
    validate_explicit_dates,
    validate_table,
)


APPROVAL_TOKEN = "LIVE-DORIS-BENCHMARK-APPROVED"
TABLE_ORDER = ("order", "trade", "cancel")
MAX_CONNECTIONS = 6


@dataclass(frozen=True)
class DayJob:
    date: str
    tables: tuple[str, ...]
    codes: tuple[str, ...] | None
    backend: str
    arrow_threads: int
    parser_block_size: int


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def _dedupe(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))


def _run_day(job: DayJob) -> dict[str, Any]:
    queries: list[dict[str, Any]] = []
    for table in job.tables:
        metrics = StreamMetrics()
        code_count = 0
        spec = make_query_spec(job.date, validate_table(table), job.codes)
        for _code, frame in iter_table_by_code(
            spec,
            backend=job.backend,
            arrow_threads=job.arrow_threads if job.backend == "pyarrow" else None,
            parser_block_size=job.parser_block_size,
            metrics=metrics,
        ):
            code_count += 1
            del frame
        queries.append(
            {
                "date": job.date,
                "table": table,
                "codes_returned": code_count,
                **asdict(metrics),
            }
        )
    return {"date": job.date, "queries": queries}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Validate an exact Doris benchmark plan; add the approval gate flags "
            "to execute it and save aggregate JSON telemetry."
        )
    )
    parser.add_argument(
        "--date",
        action="append",
        required=True,
        dest="dates",
        metavar="YYYY-MM-DD",
        help="exact approved date; repeat for multiple dates",
    )
    parser.add_argument(
        "--table",
        action="append",
        required=True,
        choices=TABLE_ORDER,
        dest="tables",
        help="approved table; repeat to benchmark tables sequentially per date",
    )
    parser.add_argument(
        "--codes",
        nargs="+",
        help="optional exact six-digit universe; omit only for approved full-market runs",
    )
    parser.add_argument("--backend", choices=("pyarrow", "pandas"), default="pyarrow")
    parser.add_argument("--concurrency", type=_positive_int, default=16)
    parser.add_argument("--arrow-threads", type=_positive_int, default=2)
    parser.add_argument("--parser-block-mib", type=_positive_int, default=32)
    parser.add_argument(
        "--cpu-quota",
        type=_positive_int,
        default=int(os.environ.get("SIRUI_CPU_QUOTA", "16")),
        help="explicit quota used for validation; no machine resource probing",
    )
    parser.add_argument("--execute", action="store_true", help="open live Doris connections")
    parser.add_argument("--approval-token", help=f"must equal {APPROVAL_TOKEN!r}")
    parser.add_argument("--approval-reference", help="ticket/message identifying user approval")
    parser.add_argument("--approved-window", help="approved execution time window")
    parser.add_argument("--output", type=Path, help="JSON telemetry path; required with --execute")
    return parser


def _validated_plan(args: argparse.Namespace, parser: argparse.ArgumentParser) -> dict[str, Any]:
    dates = tuple(validate_explicit_dates(args.dates))
    tables = tuple(table for table in TABLE_ORDER if table in _dedupe(args.tables))
    codes = None if args.codes is None else validate_codes(args.codes)
    active_connections = min(args.concurrency, len(dates))
    if args.concurrency > MAX_CONNECTIONS:
        parser.error(f"--concurrency may not exceed {MAX_CONNECTIONS}")
    parser_cores = args.arrow_threads if args.backend == "pyarrow" else 1
    estimated_cores = active_connections * (1 + parser_cores)
    if estimated_cores > args.cpu_quota:
        parser.error(
            "connection + parser core budget exceeds --cpu-quota: "
            f"{estimated_cores} > {args.cpu_quota}"
        )
    if args.execute:
        if args.approval_token != APPROVAL_TOKEN:
            parser.error("live execution requires the exact --approval-token")
        if not args.approval_reference or not args.approved_window:
            parser.error("live execution requires --approval-reference and --approved-window")
        if args.output is None:
            parser.error("live execution requires --output")
        if args.output.suffix.lower() != ".json":
            parser.error("--output must be a .json telemetry file")
    return {
        "dates": dates,
        "tables": tables,
        "codes": codes,
        "backend": args.backend,
        "concurrency": active_connections,
        "arrow_threads": args.arrow_threads,
        "parser_block_size": args.parser_block_mib << 20,
        "cpu_quota": args.cpu_quota,
        "estimated_connection_and_parser_cores": estimated_cores,
    }


def _execute(plan: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    jobs = [
        DayJob(
            date=date,
            tables=plan["tables"],
            codes=plan["codes"],
            backend=plan["backend"],
            arrow_threads=plan["arrow_threads"],
            parser_block_size=plan["parser_block_size"],
        )
        for date in plan["dates"]
    ]
    started = time.perf_counter()
    days: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=plan["concurrency"]) as pool:
        futures = {pool.submit(_run_day, job): job.date for job in jobs}
        for future in as_completed(futures):
            days.append(future.result())
    wall_seconds = time.perf_counter() - started
    days.sort(key=lambda item: item["date"])
    queries = [query for day in days for query in day["queries"]]
    total_bytes = sum(int(query["bytes_read"]) for query in queries)
    return {
        "schema_version": 1,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "approval": {
            "reference": args.approval_reference,
            "window": args.approved_window,
        },
        "plan": {
            **plan,
            "dates": list(plan["dates"]),
            "tables": list(plan["tables"]),
            "codes": None if plan["codes"] is None else list(plan["codes"]),
        },
        "summary": {
            "wall_seconds": wall_seconds,
            "rows": sum(int(query["rows"]) for query in queries),
            "bytes_read": total_bytes,
            "aggregate_mib_per_second": (
                total_bytes / (1 << 20) / wall_seconds if wall_seconds else 0.0
            ),
            "peak_worker_rss_bytes": max(
                (int(query["peak_rss_bytes"]) for query in queries), default=0
            ),
        },
        "days": days,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    plan = _validated_plan(args, parser)
    if not args.execute:
        print(json.dumps({"mode": "dry-run", "plan": plan}, ensure_ascii=False, indent=2))
        return 0
    result = _execute(plan, args)
    assert args.output is not None
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(args.output)
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
