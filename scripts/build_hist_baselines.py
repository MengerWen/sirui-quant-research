#!/usr/bin/env python3
"""Build strict-prior-day formal historical baselines from offline observations.

The input root must contain normalized parquet shards named ``activity.parquet``,
``cancel_intensity.parquet``, ``lifetime.parquet``, and
``response_latency.parquet``.  This entry point never opens Doris or RQData and
never reads a return, label, target, or IC column.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import sys
from typing import Sequence

import pandas as pd


def _repo_root() -> Path:
    configured = os.environ.get("SIRUI_REPO_ROOT")
    return (
        Path(configured).expanduser().resolve()
        if configured
        else Path(__file__).resolve().parents[1]
    )


REPO_ROOT = _repo_root()
ALGOBENCH_ROOT = REPO_ROOT / "因子" / "algobench"
SRC = ALGOBENCH_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.historical_baselines import (  # noqa: E402
    BASELINE_KINDS,
    BaselineBuildConfig,
    build_hist_baselines,
    write_hist_baselines,
)
from algobench.paths import DEFAULT_OUTPUT_ROOT  # noqa: E402


_FORBIDDEN_COLUMN = re.compile(
    r"(?:return|label|target|forward|future|收益|(^|_)ic($|_))", re.IGNORECASE
)


def load_observation_root(root: str | Path) -> dict[str, pd.DataFrame]:
    """Load every normalized observation shard while rejecting outcome data."""

    source = Path(root).expanduser().resolve()
    loaded: dict[str, pd.DataFrame] = {}
    for kind in BASELINE_KINDS:
        paths = sorted(source.rglob(f"{kind}.parquet"))
        if not paths:
            raise FileNotFoundError(
                f"no {kind}.parquet observation shards below {source}"
            )
        frame = pd.concat([pd.read_parquet(path) for path in paths], ignore_index=True)
        forbidden = sorted(
            column for column in frame.columns if _FORBIDDEN_COLUMN.search(str(column))
        )
        if forbidden:
            raise ValueError(
                f"{kind} observations contain forbidden label/return/target/IC columns: "
                f"{forbidden}"
            )
        loaded[kind] = frame
    return loaded


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--observation-root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT / "hist_baselines" / "observations",
        help=(
            "root containing normalized activity/cancel_intensity/lifetime/"
            "response_latency parquet shards"
        ),
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT,
        help="SIRUI_OUTPUT_ROOT-derived output root",
    )
    parser.add_argument("--min-stock-activity-days", type=int, default=20)
    parser.add_argument("--min-group-activity-days", type=int, default=100)
    parser.add_argument("--min-stock-condition-observations", type=int, default=50)
    parser.add_argument("--min-group-condition-observations", type=int, default=200)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config = BaselineBuildConfig(
        min_stock_activity_days=args.min_stock_activity_days,
        min_group_activity_days=args.min_group_activity_days,
        min_stock_condition_observations=args.min_stock_condition_observations,
        min_group_condition_observations=args.min_group_condition_observations,
    )
    try:
        observations = load_observation_root(args.observation_root)
        result = build_hist_baselines(
            observations["activity"],
            observations["cancel_intensity"],
            observations["lifetime"],
            response_observations=observations["response_latency"],
            config=config,
        )
        paths = write_hist_baselines(result, output_root=args.output_root)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(f"historical baseline build failed: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "config": asdict(config),
                "activity_rows": int(len(result.activity)),
                "cancel_intensity_rows": int(len(result.cancel_intensity)),
                "lifetime_rows": int(len(result.lifetime)),
                "response_latency_rows": int(len(result.response_latency)),
                "written_paths": len(paths),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
