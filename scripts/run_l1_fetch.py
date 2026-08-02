#!/usr/bin/env python3
"""Build the reference-data caches from the company Doris l1 database.

Replaces `python -m algobench.cli rqdata-fetch` as the default provider for
trading_calendar / instruments / daily_price / st_status / daily_price_adjusted
without querying L2.  The legacy explicit pilot availability scan is opt-in
only and is never required by the formal runner.  There is no formal RQData
fallback.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from typing import Sequence


def _repo_root() -> Path:
    configured = os.environ.get("SIRUI_REPO_ROOT")
    return (
        Path(configured).expanduser().resolve()
        if configured
        else Path(__file__).resolve().parents[1]
    )


REPO_ROOT = _repo_root()
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.anchors import l1_io  # noqa: E402
from algobench.anchors.l1_fetch import (  # noqa: E402
    build_trading_calendar,
    fetch_l1_reference,
)
from algobench.config import load_config  # noqa: E402
from algobench.paths import DEFAULT_CONFIG  # noqa: E402


def _bound_reference_end_to_latest_trading_day(
    cfg,
    *,
    query_runner=None,
) -> str:
    """Trim a non-trading ceiling before month-batched L1 queries run."""

    raw = cfg.raw
    rqdata = raw.get("rqdata")
    l1 = raw.get("l1")
    if not isinstance(rqdata, dict) or not isinstance(l1, dict):
        raise ValueError("L1 reference config requires mutable rqdata/l1 sections")
    start = str(l1.get("start_date", rqdata.get("start_date", "")))
    requested_end = str(l1.get("end_date", rqdata.get("end_date", "")))
    market = str(l1.get("calendar_market", "cn"))
    runner = query_runner or (
        lambda sql: l1_io.run_l1_query(
            sql,
            login_path=l1.get("login_path"),
            database=l1.get("database"),
        )
    )
    calendar = build_trading_calendar(
        runner(
            l1_io.sql_trading_days(
                start=start,
                end=requested_end,
                market=market,
            )
        )
    )
    latest = str(calendar["date"].max())
    if not (start <= latest <= requested_end):
        raise ValueError("resolved L1 trading-day bound is outside the request")
    rqdata["end_date"] = min(str(rqdata.get("end_date", latest)), latest)
    l1["end_date"] = min(str(l1.get("end_date", latest)), latest)
    l1["adjusted_end_date"] = min(
        str(l1.get("adjusted_end_date", latest)), latest
    )
    print(
        "l1-reference-end "
        f"requested={requested_end} resolved={latest}",
        flush=True,
    )
    return latest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--force", action="store_true")
    availability = parser.add_mutually_exclusive_group()
    availability.add_argument(
        "--skip-availability",
        action="store_true",
        help="explicitly keep the default of fetching L1 reference tables only",
    )
    availability.add_argument(
        "--include-pilot-availability",
        action="store_true",
        help=(
            "opt in to the legacy configured-stock/date L2 availability scan; "
            "not used by formal runs"
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    _bound_reference_end_to_latest_trading_day(cfg)
    result = fetch_l1_reference(
        cfg,
        force=args.force,
        include_availability=args.include_pilot_availability,
    )
    rows = sum(item.rows for item in [*result.records, *result.adjusted_records] if item.status != "failed")
    failed = [item for item in [*result.records, *result.adjusted_records] if item.status == "failed"]
    print(f"l1-fetch passed={result.passed} rows={rows} failed_batches={len(failed)}")
    print(f"manifest: {result.manifest_path}")
    print(f"adjusted manifest: {result.adjusted_manifest_path}")
    for warning in result.warnings:
        print(f"warning: {warning}")
    for item in failed:
        print(f"failed: {item.dataset}/{item.batch_key}: {item.error}")
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
