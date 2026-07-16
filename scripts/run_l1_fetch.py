#!/usr/bin/env python3
"""Build the reference-data caches from the company Doris l1 database.

Replaces `python -m algobench.cli rqdata-fetch` as the default provider for
trading_calendar / instruments / daily_price / st_status / daily_price_adjusted
and the explicit Doris L2 availability scan.  RQData stays available as the
fallback provider.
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
    parser.add_argument(
        "--skip-availability",
        action="store_true",
        help="skip the explicit Doris L2 availability scan (reference tables only)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    result = fetch_l1_reference(
        cfg,
        force=args.force,
        include_availability=not args.skip_availability,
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
