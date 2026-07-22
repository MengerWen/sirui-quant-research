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
import gc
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
    RESEARCH_END,
    RESEARCH_START,
    TRAIN_END,
    TRAIN_START,
    build_frozen_hist_baseline_kind,
    build_hist_baseline_kind,
    write_frozen_hist_baseline_kind,
    write_frozen_hist_baseline_manifest,
    write_hist_baseline_kind,
    write_hist_baseline_manifests,
)
from algobench.paths import DEFAULT_OUTPUT_ROOT  # noqa: E402
from algobench.paths import DEFAULT_FORMAL_EVALUATION_CONFIG  # noqa: E402
from algobench.formal_evaluation_specs import (  # noqa: E402
    load_formal_evaluation_specs,
)
from algobench.formal_study import load_formal_study  # noqa: E402


_FORBIDDEN_COLUMN = re.compile(
    r"(?:return|label|target|forward|future|收益|(^|_)ic($|_))", re.IGNORECASE
)


def load_observation_kind(root: str | Path, kind: str) -> pd.DataFrame:
    """Load one normalized observation kind while rejecting outcome data."""

    if kind not in BASELINE_KINDS:
        raise ValueError(f"unsupported historical baseline kind: {kind!r}")
    source = Path(root).expanduser().resolve()
    paths = sorted(source.rglob(f"{kind}.parquet"))
    if not paths:
        raise FileNotFoundError(
            f"no {kind}.parquet observation shards below {source}"
        )
    frame = pd.concat(
        [pd.read_parquet(path) for path in paths],
        ignore_index=True,
    )
    forbidden = sorted(
        column for column in frame.columns if _FORBIDDEN_COLUMN.search(str(column))
    )
    if forbidden:
        raise ValueError(
            f"{kind} observations contain forbidden label/return/target/IC columns: "
            f"{forbidden}"
        )
    return frame


def load_observation_root(root: str | Path) -> dict[str, pd.DataFrame]:
    """Compatibility loader; the CLI intentionally uses one kind at a time."""

    return {
        kind: load_observation_kind(root, kind) for kind in BASELINE_KINDS
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--observation-root",
        type=Path,
        default=None,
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
    parser.add_argument(
        "--evaluation-config",
        type=Path,
        default=DEFAULT_FORMAL_EVALUATION_CONFIG,
    )
    parser.add_argument("--study-config", type=Path, default=None)
    parser.add_argument("--window-id")
    parser.add_argument("--min-stock-activity-days", type=int, default=3)
    parser.add_argument("--min-group-activity-days", type=int, default=100)
    parser.add_argument("--min-stock-condition-observations", type=int, default=50)
    parser.add_argument("--min-group-condition-observations", type=int, default=200)
    parser.add_argument("--min-stock-activity-distinct-dates", type=int, default=3)
    parser.add_argument("--min-group-activity-distinct-dates", type=int, default=3)
    parser.add_argument("--min-stock-condition-distinct-dates", type=int, default=3)
    parser.add_argument("--min-group-condition-distinct-dates", type=int, default=3)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    window_spec = None
    if args.window_id:
        specs = load_formal_evaluation_specs(args.evaluation_config)
        try:
            window_spec = specs.factor_windows[args.window_id]
        except KeyError as exc:
            raise ValueError(f"unknown window-id: {args.window_id!r}") from exc
        if args.observation_root is not None:
            raise ValueError(
                "--observation-root cannot be combined with --window-id; "
                "the windowed path is derived from --output-root"
            )
    observation_root = args.observation_root
    if observation_root is None:
        observation_root = args.output_root / "hist_baselines" / "observations"
        if window_spec is not None:
            observation_root = (
                args.output_root
                / "calibration"
                / window_spec.window_id
                / "historical"
                / "observations"
            )
    study = load_formal_study(args.study_config) if args.study_config else None
    if study is not None and args.evaluation_config.resolve() != study.evaluation_config:
        raise ValueError("--evaluation-config differs from --study-config")
    config = BaselineBuildConfig(
        min_stock_activity_days=args.min_stock_activity_days,
        min_group_activity_days=args.min_group_activity_days,
        min_stock_condition_observations=args.min_stock_condition_observations,
        min_group_condition_observations=args.min_group_condition_observations,
        min_stock_activity_distinct_dates=args.min_stock_activity_distinct_dates,
        min_group_activity_distinct_dates=args.min_group_activity_distinct_dates,
        min_stock_condition_distinct_dates=args.min_stock_condition_distinct_dates,
        min_group_condition_distinct_dates=args.min_group_condition_distinct_dates,
        train_start=(study.calibration.start if study else TRAIN_START),
        train_end=(study.calibration.end if study else TRAIN_END),
        research_start=(study.evaluation.start if study else RESEARCH_START),
        research_end=(study.evaluation.end if study else RESEARCH_END),
    )
    try:
        summaries = []
        row_counts: dict[str, int] = {}
        paths: list[Path] = []
        if study is not None:
            if window_spec is None:
                raise ValueError("--study-config requires --window-id")
            frozen_artifacts: dict[str, tuple[Path, Path]] = {}
            for kind in BASELINE_KINDS:
                observations = load_observation_kind(observation_root, kind)
                frame, size_references = build_frozen_hist_baseline_kind(
                    kind,
                    observations,
                    config=config,
                )
                artifact_paths = write_frozen_hist_baseline_kind(
                    frame,
                    size_references,
                    kind=kind,
                    output_root=args.output_root,
                    window_spec=window_spec,
                )
                frozen_artifacts[kind] = artifact_paths
                paths.extend(artifact_paths)
                row_counts[kind] = int(len(frame))
                del observations, frame, size_references
                gc.collect()
            paths.append(
                write_frozen_hist_baseline_manifest(
                    output_root=args.output_root,
                    window_spec=window_spec,
                    config=config,
                    artifacts=frozen_artifacts,
                )
            )
        else:
            for kind in BASELINE_KINDS:
                observations = load_observation_kind(
                    observation_root,
                    kind,
                )
                frame = build_hist_baseline_kind(
                    kind,
                    observations,
                    config=config,
                )
                summary = write_hist_baseline_kind(
                    frame,
                    kind=kind,
                    output_root=args.output_root,
                    window_spec=window_spec,
                )
                summaries.append(summary)
                paths.extend(summary.paths)
                row_counts[kind] = int(len(frame))
                del observations, frame
                gc.collect()
            manifest_paths = write_hist_baseline_manifests(
                tuple(summaries),
                config=config,
                output_root=args.output_root,
                window_spec=window_spec,
            )
            paths.extend(manifest_paths)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print(f"historical baseline build failed: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "config": asdict(config),
                "activity_rows": row_counts["activity"],
                "cancel_intensity_rows": row_counts["cancel_intensity"],
                "lifetime_rows": row_counts["lifetime"],
                "response_latency_rows": row_counts["response_latency"],
                "written_paths": len(paths),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
