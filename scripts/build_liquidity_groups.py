#!/usr/bin/env python3
"""Freeze 2026Q2 liquidity groups from the locked five-day L1 cache."""

from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import sys
from typing import Sequence


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from algobench.config import load_config  # noqa: E402
from algobench.anchors.l1_turnover import (  # noqa: E402
    TURNOVER_FORMULA,
    load_l1_turnover_artifact,
)
from algobench.formal_reference import (  # noqa: E402
    load_formal_dates,
    load_formal_tradability,
    load_formal_universe,
)
from algobench.liquidity_groups import (  # noqa: E402
    CALIBRATION_DATES,
    EVALUATION_END,
    EVALUATION_START,
    build_liquidity_groups,
    write_liquidity_group_artifacts,
)
from algobench.paths import DEFAULT_CONFIG, DEFAULT_OUTPUT_ROOT  # noqa: E402


def build_from_locked_reference(
    *,
    reference_output_root: str | Path,
    turnover_manifest: str | Path,
    output_root: str | Path,
    config_path: str | Path = DEFAULT_CONFIG,
) -> dict[str, object]:
    cfg = replace(
        load_config(config_path),
        output_root=Path(reference_output_root).expanduser().resolve(),
    )
    calibration_dates = tuple(
        load_formal_dates(
            cfg,
            start_date=CALIBRATION_DATES[0],
            end_date=CALIBRATION_DATES[-1],
        )
    )
    if calibration_dates != CALIBRATION_DATES:
        raise ValueError(
            f"locked L1 calendar does not contain the five frozen dates: {calibration_dates}"
        )
    evaluation_dates = tuple(
        load_formal_dates(
            cfg,
            start_date=EVALUATION_START,
            end_date=EVALUATION_END,
        )
    )
    universe = load_formal_universe(cfg, calibration_dates)
    tradability = load_formal_tradability(
        cfg,
        start_date=CALIBRATION_DATES[0],
        end_date=CALIBRATION_DATES[-1],
    )
    if tradability.duplicated(["date", "code"]).any():
        raise ValueError("locked L1 tradability contains duplicate date/code rows")
    universe = universe.merge(
        tradability,
        on=["date", "code"],
        how="left",
        validate="one_to_one",
    )
    universe["is_tradable"] = ~universe["is_suspended"].fillna(True).astype(bool)
    turnover_manifest_path = Path(turnover_manifest).expanduser().resolve()
    turnover = load_l1_turnover_artifact(turnover_manifest_path)
    result = build_liquidity_groups(
        turnover,
        universe,
        evaluation_dates=evaluation_dates,
    )
    turnover_manifest_hash = hashlib.sha256(
        turnover_manifest_path.read_bytes()
    ).hexdigest()
    paths = write_liquidity_group_artifacts(
        result,
        output_root,
        source_provenance={
            "formula": TURNOVER_FORMULA,
            "manifest": str(turnover_manifest_path),
            "manifest_sha256": turnover_manifest_hash,
        },
    )
    return {
        "membership": str(paths.membership),
        "evaluation_mapping": str(paths.evaluation_mapping),
        "manifest": str(paths.manifest),
        "membership_hash": result.membership_hash,
        "input_hash": result.input_hash,
        "group_counts": dict(result.group_counts),
        "turnover_manifest": str(turnover_manifest_path),
        "turnover_manifest_sha256": turnover_manifest_hash,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference-output-root", type=Path, required=True)
    parser.add_argument("--turnover-manifest", type=Path, required=True)
    parser.add_argument(
        "--output-root",
        type=Path,
        default=DEFAULT_OUTPUT_ROOT / "calibration" / "liquidity",
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        payload = build_from_locked_reference(
            reference_output_root=args.reference_output_root,
            turnover_manifest=args.turnover_manifest,
            output_root=args.output_root,
            config_path=args.config,
        )
    except (KeyError, OSError, TypeError, ValueError) as exc:
        print(f"liquidity group build failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
