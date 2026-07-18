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

from algobench.anchors.l1_fetch import fetch_l1_reference  # noqa: E402
from algobench.config import load_config  # noqa: E402
from algobench.paths import DEFAULT_CONFIG  # noqa: E402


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
