#!/usr/bin/env python3
"""Build frozen, window-isolated historical observations from replay artifacts.

The input directory contains causal derived shards named
``event_prestate.parquet``, ``lifecycle.parquet`` and
``market_impacts.parquet``.  This command never queries L2 again and rejects
all return, label, target, forward, future and IC-looking columns.
"""

from __future__ import annotations

import argparse
import hashlib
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
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.formal_evaluation_specs import load_formal_evaluation_specs  # noqa: E402
from algobench.historical_baselines import (  # noqa: E402
    build_hist_observations,
    write_hist_observations,
)
from algobench.paths import (  # noqa: E402
    DEFAULT_FORMAL_EVALUATION_CONFIG,
    DEFAULT_OUTPUT_ROOT,
)


_FORBIDDEN_COLUMN = re.compile(
    r"(?:return|label|target|forward|future|收益|(^|_)ic($|_))", re.IGNORECASE
)
DERIVED_KINDS = ("event_prestate", "lifecycle", "market_impacts")


def load_derived_kind(root: str | Path, kind: str) -> pd.DataFrame:
    if kind not in DERIVED_KINDS:
        raise ValueError(f"unsupported derived observation kind: {kind!r}")
    source = Path(root).expanduser().resolve()
    paths = sorted(source.rglob(f"{kind}.parquet"))
    if not paths:
        raise FileNotFoundError(f"no {kind}.parquet shards below {source}")
    frame = pd.concat([pd.read_parquet(path) for path in paths], ignore_index=True)
    forbidden = sorted(
        str(column)
        for column in frame.columns
        if _FORBIDDEN_COLUMN.search(str(column))
    )
    if forbidden:
        raise ValueError(f"{kind} contains forbidden outcome columns: {forbidden}")
    return frame


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument(
        "--evaluation-config",
        type=Path,
        default=DEFAULT_FORMAL_EVALUATION_CONFIG,
    )
    parser.add_argument("--window-id", required=True)
    parser.add_argument(
        "--derived-root",
        type=Path,
        default=None,
        help="root containing causal event_prestate/lifecycle/market_impacts shards",
    )
    parser.add_argument("--liquidity-membership", type=Path, default=None)
    parser.add_argument("--observation-root", type=Path, default=None)
    parser.add_argument("--source-revision", default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        specs = load_formal_evaluation_specs(args.evaluation_config)
        try:
            window_spec = specs.factor_windows[args.window_id]
        except KeyError as exc:
            raise ValueError(f"unknown window-id: {args.window_id!r}") from exc
        calibration_root = args.output_root / "calibration" / window_spec.window_id
        derived_root = args.derived_root or calibration_root / "sufficient" / "observation_primitives"
        liquidity_path = args.liquidity_membership or (
            args.output_root
            / "calibration"
            / "liquidity"
            / "liquidity_group_2026q2_calibweek_v1.parquet"
        )
        observation_root = args.observation_root or (
            calibration_root / "historical" / "observations"
        )
        liquidity = pd.read_parquet(liquidity_path)
        result = build_hist_observations(
            load_derived_kind(derived_root, "event_prestate"),
            load_derived_kind(derived_root, "lifecycle"),
            load_derived_kind(derived_root, "market_impacts"),
            liquidity,
            window_spec=window_spec,
        )
        written = write_hist_observations(
            result,
            observation_root,
            source_revision=args.source_revision,
            liquidity_membership_hash=file_sha256(liquidity_path),
        )
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(f"historical observation build failed: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "window_id": window_spec.window_id,
                "window_spec_hash": window_spec.spec_hash,
                "row_counts": {
                    kind: int(len(frame)) for kind, frame in result.frames().items()
                },
                "written_paths": [str(path) for path in written],
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
