#!/usr/bin/env python3
"""Build the read-only Doris L1 XSHG instrument cache for the Open5m study."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGO_SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(ALGO_SRC) not in sys.path:
    sys.path.insert(0, str(ALGO_SRC))

from algobench.anchors.sse_instruments import build_sse_instrument_cache  # noqa: E402


DEFAULT_OUTPUT = Path(
    "/home/wenjie/hdd-store/outputs/sirui/open5m-cancel-lag-reference/"
    "xshg_instruments_20260630.parquet"
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--end", default="2026-06-30")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result = build_sse_instrument_cache(args.output, end=args.end)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
