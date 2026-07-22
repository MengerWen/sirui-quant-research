#!/usr/bin/env python3
"""Build resumable full-SZSE formal-factor daily shards."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys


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

from algobench.config import load_config  # noqa: E402
from algobench.formal_panel import (  # noqa: E402
    PHASE_BOUNDS,
    RESEARCH_END,
    RESEARCH_START,
    TRAIN_ARTIFACT_MODES,
    PAIR_SCORING_MODES,
    assert_szse_codes,
    run_formal_panel,
    run_formal_windows,
)
from algobench.formal_day_buckets import (  # noqa: E402
    DEFAULT_DERIVED_BUCKET_COUNT,
)
from algobench.formal_event_replay import EVENT_REPLAY_MODES  # noqa: E402
from algobench.paths import DEFAULT_FORMAL_EVALUATION_CONFIG  # noqa: E402


def _parse_codes(value: str) -> tuple[str, ...]:
    raw = tuple(part.strip() for part in str(value).split(",") if part.strip())
    if not raw:
        raise argparse.ArgumentTypeError("--codes requires at least one code")
    try:
        return assert_szse_codes(raw, label="--codes canary")
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", default=RESEARCH_START)
    parser.add_argument("--end", default=RESEARCH_END)
    parser.add_argument(
        "--workers",
        type=int,
        default=2,
        help=(
            "extraction executor pool size; complete RawDaySlice residency "
            "is independently fixed at two"
        ),
    )
    parser.add_argument(
        "--compute-workers",
        type=int,
        default=16,
        help="bounded concurrent compute tasks",
    )
    parser.add_argument(
        "--compute-queue-depth",
        type=int,
        default=32,
        help="fixed maximum number of submitted compute tasks",
    )
    parser.add_argument(
        "--parser-threads",
        type=int,
        default=4,
        help="Arrow parser thread-pool size",
    )
    parser.add_argument("--materialized-day-limit", type=int, default=2)
    parser.add_argument("--worker-internal-threads", type=int, default=1)
    parser.add_argument(
        "--stock-day-progress",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="emit one progress line after each completed stock-day",
    )
    parser.add_argument("--resume", action="store_true")
    parser.add_argument(
        "--output-root",
        type=Path,
        help=(
            "derived output root override; use a fresh independent root for "
            "canaries"
        ),
    )
    parser.add_argument(
        "--derived-scratch-root",
        type=Path,
        default=(
            Path(os.environ["SIRUI_DERIVED_SCRATCH_ROOT"])
            if os.environ.get("SIRUI_DERIVED_SCRATCH_ROOT")
            else None
        ),
        help=(
            "required local scratch root for owned calibration/placebo "
            "fragments; may also be set with SIRUI_DERIVED_SCRATCH_ROOT"
        ),
    )
    parser.add_argument(
        "--derived-bucket-count",
        type=int,
        default=DEFAULT_DERIVED_BUCKET_COUNT,
    )
    parser.add_argument("--phase", choices=tuple(PHASE_BOUNDS), default="all")
    parser.add_argument(
        "--train-artifact-mode",
        choices=TRAIN_ARTIFACT_MODES,
        default="full",
        help="training pair artifact contract; full remains the safe default",
    )
    parser.add_argument(
        "--pair-scoring-mode",
        choices=PAIR_SCORING_MODES,
        default="store",
        help="pair reduction path; store remains the safe default",
    )
    parser.add_argument(
        "--event-replay-mode",
        choices=EVENT_REPLAY_MODES,
        default="legacy",
        help="prestate/lifecycle replay path; legacy remains the safe default",
    )
    parser.add_argument(
        "--codes",
        type=_parse_codes,
        help="audited canary codes, comma-separated (for example 000725,300059)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=ALGOBENCH_ROOT / "configs" / "attention_ic_1d3d.yaml",
    )
    parser.add_argument(
        "--evaluation-config",
        type=Path,
        default=DEFAULT_FORMAL_EVALUATION_CONFIG,
        help="frozen factor-window and label-family configuration",
    )
    parser.add_argument(
        "--evaluation-id",
        action="append",
        dest="evaluation_ids",
        help=(
            "activate a configured evaluation; repeat to share one extraction "
            "across multiple formal windows"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    common = dict(
        start=args.start,
        end=args.end,
        workers=args.workers,
        compute_workers=args.compute_workers,
        compute_queue_depth=args.compute_queue_depth,
        parser_threads_per_stream=args.parser_threads,
        materialized_day_limit=args.materialized_day_limit,
        worker_internal_threads=args.worker_internal_threads,
        emit_stock_day_progress=args.stock_day_progress,
        resume=args.resume,
        phase=args.phase,
        codes=args.codes,
        output_root=args.output_root,
        train_artifact_mode=args.train_artifact_mode,
        pair_scoring_mode=args.pair_scoring_mode,
        event_replay_mode=args.event_replay_mode,
        derived_scratch_root=args.derived_scratch_root,
        derived_bucket_count=args.derived_bucket_count,
    )
    if args.evaluation_ids:
        result = run_formal_windows(
            cfg,
            evaluation_config=args.evaluation_config,
            evaluation_ids=tuple(args.evaluation_ids),
            build_labels=True,
            **common,
        )
        processed_count = sum(
            len(run.processed_dates) for run in result.window_runs.values()
        )
        skipped_count = sum(
            len(run.skipped_dates) for run in result.window_runs.values()
        )
        failed_dates = tuple(
            sorted(
                {
                    day
                    for run in (
                        *result.window_runs.values(),
                        *getattr(result, "label_runs", {}).values(),
                    )
                    for day in run.failed_dates
                }
            )
        )
        print(
            "formal-multiwindow "
            f"dates={len(result.dates)} windows={len(result.window_runs)} "
            f"processed={processed_count} skipped={skipped_count} "
            f"failed={len(failed_dates)}"
        )
    else:
        result = run_formal_panel(cfg, **common)
        failed_dates = result.failed_dates
        print(
            "formal-panel "
            f"dates={len(result.dates)} processed={len(result.processed_dates)} "
            f"skipped={len(result.skipped_dates)} failed={len(result.failed_dates)}"
        )
    scheduler_run = getattr(result, "scheduler_run", None)
    if scheduler_run is not None:
        settings = scheduler_run.settings
        print(
            "formal-panel-resources "
            f"cpu_quota={settings.quota.cpu_cores} "
            f"extract_workers={settings.extract_workers} "
            f"compute_workers={settings.compute_workers} "
            f"compute_queue_depth={settings.compute_queue_depth} "
            f"parser_threads_per_stream={settings.parser_threads_per_stream} "
            f"materialized_day_limit={settings.materialized_day_limit} "
            f"worker_internal_threads={settings.worker_internal_threads}"
        )
    for day in failed_dates:
        print(f"FAILED {day}", file=sys.stderr)
    return int(bool(failed_dates))


if __name__ == "__main__":
    raise SystemExit(main())
