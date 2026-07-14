"""Failure-isolated by-day multiprocessing for attention panel shards."""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .attention_panel import AttentionPanelRun, run_attention_panel
from .config import BenchConfig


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


def resolve_attention_workers(cfg: BenchConfig, *, override: int | None = None) -> int:
    """Resolve the CLI override or configured worker count, defaulting to one."""
    value = cfg.raw.get("runtime", {}).get("attention_workers", 1) if override is None else override
    try:
        workers = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("runtime.attention_workers must be a positive integer") from exc
    if workers <= 0:
        raise ValueError("runtime.attention_workers must be a positive integer")
    return workers


def run_attention_panel_parallel(
    cfg: BenchConfig,
    *,
    dates: Sequence[str],
    codes: Sequence[str] | None = None,
    workers: int | None = None,
    force: bool = False,
    benchmark_sresp: bool = False,
) -> AttentionParallelRun:
    """Run independent daily shards while retaining failures from individual dates."""
    requested_dates = tuple(sorted(dict.fromkeys(str(day) for day in dates)))
    if not requested_dates:
        raise ValueError("attention panel requires at least one explicit date")
    if benchmark_sresp and not force:
        raise ValueError("SRESP benchmark requires force=True to avoid cached timing")
    worker_count = resolve_attention_workers(cfg, override=workers)
    code_tuple = tuple(str(code) for code in codes) if codes else None

    completed: dict[str, AttentionPanelRun] = {}
    failed: dict[str, AttentionDayFailure] = {}
    if worker_count == 1:
        for day in requested_dates:
            try:
                completed[day] = _run_one_date(cfg, day, code_tuple, force, benchmark_sresp)
            except Exception as exc:  # a bad date is data, not batch control flow
                failed[day] = _day_failure(day, exc)
                print(f"[{day}] failed {failed[day].error}", flush=True)
            else:
                print(f"[{day}] {_day_status(completed[day])}", flush=True)
    else:
        with ProcessPoolExecutor(max_workers=worker_count) as executor:
            futures = {
                executor.submit(
                    _run_one_date,
                    cfg,
                    day,
                    code_tuple,
                    force,
                    benchmark_sresp,
                ): day
                for day in requested_dates
            }
            for future in as_completed(futures):
                day = futures[future]
                try:
                    completed[day] = future.result()
                except Exception as exc:  # preserve other futures after one date fails
                    failed[day] = _day_failure(day, exc)
                    print(f"[{day}] failed {failed[day].error}", flush=True)
                else:
                    print(f"[{day}] {_day_status(completed[day])}", flush=True)

    processed_dates = tuple(
        day for day in requested_dates if day in completed and completed[day].processed_dates
    )
    skipped_dates = tuple(
        day for day in requested_dates if day in completed and completed[day].skipped_dates
    )
    successful_dates = tuple(day for day in requested_dates if day in completed)
    return AttentionParallelRun(
        dates=requested_dates,
        processed_dates=processed_dates,
        skipped_dates=skipped_dates,
        failed_dates=tuple(day for day in requested_dates if day in failed),
        shard_paths=tuple(completed[day].shard_paths[0] for day in successful_dates),
        manifests=tuple(completed[day].manifests[0] for day in successful_dates),
        failures=tuple(failed[day] for day in requested_dates if day in failed),
    )


def _run_one_date(
    cfg: BenchConfig,
    day: str,
    codes: tuple[str, ...] | None,
    force: bool,
    benchmark_sresp: bool,
) -> AttentionPanelRun:
    return run_attention_panel(
        cfg,
        dates=[day],
        codes=codes,
        force=force,
        benchmark_sresp=benchmark_sresp,
    )


def _day_failure(day: str, exc: Exception) -> AttentionDayFailure:
    return AttentionDayFailure(date=day, error=f"{type(exc).__name__}: {exc}")


def _day_status(result: AttentionPanelRun) -> str:
    if result.processed_dates:
        return "processed"
    if result.skipped_dates:
        return "skipped"
    return "completed"
