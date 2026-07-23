#!/usr/bin/env python3
"""Freeze the approved five-day L1 turnover-rate reconstruction."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.anchors.l1_io import L1QueryError  # noqa: E402
from algobench.anchors.l1_turnover import (  # noqa: E402
    CALIBRATION_DATES,
    fetch_l1_turnover_artifact,
)
from algobench.config import load_config  # noqa: E402
from algobench.paths import DEFAULT_CONFIG  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--start", default=CALIBRATION_DATES[0])
    parser.add_argument("--end", default=CALIBRATION_DATES[-1])
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    l1 = dict(cfg.raw.get("l1", {}))
    try:
        paths = fetch_l1_turnover_artifact(
            output_root=args.output_root,
            start_date=args.start,
            end_date=args.end,
            login_path=l1.get("login_path"),
            database=l1.get("database"),
        )
    except (KeyError, L1QueryError, OSError, TypeError, ValueError) as exc:
        print(f"L1 turnover reconstruction failed: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "manifest": str(paths.manifest),
                "parquet": str(paths.parquet),
                "query": str(paths.query),
            },
            ensure_ascii=True,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
