"""Failure-isolated attention CLI wrapper over the shared daily scheduler."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .attention_panel import load_attention_universe, run_attention_panel
from .config import BenchConfig
from .paths import ensure_reuse_paths


@dataclass(frozen=True)
class AttentionDayFailure:
    date: str
    error: str


@dataclass(frozen=True)
class AttentionParallelRun:
    dates: tuple[str, ...]
    processed_dates: tuple[str, ...]
    skipped_dates: tuple[str, ...]
    failed_dates: tuple[str, ...]
    shard_paths: tuple[Path, ...]
    manifests: tuple[dict[str, object], ...]
    failures: tuple[AttentionDayFailure, ...]


def resolve_attention_concurrency(cfg: BenchConfig, *, override: int | None = 4) -> int:
    """Use the fixed four-date panel setting and validate it against personal quotas."""
    ensure_reuse_paths(lowlat_src=cfg.lowlat_src, snapshot_src=cfg.snapshot_src)
    from snapshot.scheduler import SchedulerSettings

    return SchedulerSettings.from_env(extract_workers=override).extract_workers


def run_attention_panel_parallel(
    cfg: BenchConfig,
    *,
    dates: Sequence[str],
    codes: Sequence[str] | None = None,
    workers: int | None = 4,
    compute_workers: int | None = 8,
    parser_threads_per_stream: int | None = 8,
    force: bool = False,
    benchmark_sresp: bool = False,
) -> AttentionParallelRun:
    """Run independent daily shards while retaining failures from individual dates."""
    requested_dates = tuple(sorted(dict.fromkeys(str(day) for day in dates)))
    if not requested_dates:
        raise ValueError("attention panel requires at least one explicit date")
    if benchmark_sresp and not force:
        raise ValueError("SRESP benchmark requires force=True to avoid cached timing")
    worker_count = resolve_attention_concurrency(cfg, override=workers)
    code_tuple = tuple(str(code) for code in codes) if codes else None

    failed: dict[str, AttentionDayFailure] = {}
    valid_dates: list[str] = []
    for day in requested_dates:
        try:
            load_attention_universe(cfg, [day])
        except Exception as exc:  # cached scope failure must not cancel other dates
            failed[day] = _day_failure(day, exc)
            print(f"[{day}] failed {failed[day].error}", flush=True)
        else:
            valid_dates.append(day)

    batch = None
    if valid_dates:
        try:
            batch = run_attention_panel(
                cfg,
                dates=valid_dates,
                codes=code_tuple,
                force=force,
                benchmark_sresp=benchmark_sresp,
                extract_workers=worker_count,
                compute_workers=compute_workers,
                parser_threads_per_stream=parser_threads_per_stream,
            )
        except Exception as exc:
            for day in valid_dates:
                failed[day] = _day_failure(day, exc)
                print(f"[{day}] failed {failed[day].error}", flush=True)
        else:
            for day in batch.processed_dates:
                print(f"[{day}] processed", flush=True)
            for day in batch.skipped_dates:
                print(f"[{day}] skipped", flush=True)

    processed_dates = batch.processed_dates if batch is not None else ()
    skipped_dates = batch.skipped_dates if batch is not None else ()
    return AttentionParallelRun(
        dates=requested_dates,
        processed_dates=processed_dates,
        skipped_dates=skipped_dates,
        failed_dates=tuple(day for day in requested_dates if day in failed),
        shard_paths=batch.shard_paths if batch is not None else (),
        manifests=batch.manifests if batch is not None else (),
        failures=tuple(failed[day] for day in requested_dates if day in failed),
    )


def _day_failure(day: str, exc: Exception) -> AttentionDayFailure:
    return AttentionDayFailure(date=day, error=f"{type(exc).__name__}: {exc}")
