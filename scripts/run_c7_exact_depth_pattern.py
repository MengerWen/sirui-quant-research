#!/usr/bin/env python3
"""Run the actual-only C7 exact-depth descriptive study."""

from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence

import numpy as np
import pandas as pd
import psutil
import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
for source_root in (
    REPO_ROOT / "scripts",
    REPO_ROOT / "因子/algobench/src",
    REPO_ROOT / "因子/lowlat/src",
    REPO_ROOT / "lv2_snapshot_workspace/src",
):
    sys.path.insert(0, str(source_root))

from algobench.config import load_config  # noqa: E402
from algobench.event_prestate import (  # noqa: E402
    attach_lagged_opponent_depth,
    build_depth_checkpoints,
    build_event_prestate,
)
from algobench.event_prestate_accel import (  # noqa: E402
    build_event_prestate_with_depth_accelerated,
    count_lagged_opponent_depth_accelerated,
)
from algobench.event_windows import split_event_windows  # noqa: E402
from algobench.execution_geometry_pattern import (  # noqa: E402
    build_exact_quantity_frequencies,
    build_joint_relation_execution,
    build_order_type_price_reach_table,
    validate_pattern_bundle,
)
from algobench.execution_geometry_pattern_history import (  # noqa: E402
    commit_day_shard,
    day_identity,
    reduce_daily_shards,
    sha256_file,
    validate_history_dates,
)
from algobench.execution_geometry_prescreen import (  # noqa: E402
    classify_execution_geometry_events,
    classify_execution_geometry_fused,
)
from algobench.formal_evaluation_specs import load_formal_evaluation_specs  # noqa: E402
from algobench.formal_reference import load_formal_dates, load_formal_universe  # noqa: E402
from run_open5m_new_factor_prescreen import (  # noqa: E402
    PRESCREEN_QUERY_COLUMNS,
    _canonical_prescreen_channel_block,
)
from snapshot.events import build_event_stream  # noqa: E402
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code  # noqa: E402
from render_c7_exact_depth_pattern_report import render_report  # noqa: E402


STAGE_IDS = (
    "l2_query_extract",
    "parse_normalize",
    "event_prestate_and_checkpoints",
    "execution_geometry",
    "daily_sparse_aggregation",
    "write_render_validate_hash",
)
LAG_OFFSETS_MS = (-10000, -5000, -3000, -1000, -500, -100, 0, 100, 500, 1000, 3000, 5000, 10000)
C7_PRESTATE_COLUMNS = (
    "date",
    "code",
    "channel_no",
    "seq",
    "event_leg",
    "action_order_id",
    "action_side",
    "ord_type",
    "price_tick",
    "best_bid_tick_pre",
    "best_ask_tick_pre",
    "opponent_best_qty_pre",
    "bid_prices_topn_pre",
    "ask_prices_topn_pre",
    "pre_state_complete_pre",
)


def _git_revision() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True
    ).strip()


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def load_pattern_config(path: str | Path) -> dict[str, object]:
    source = Path(path).resolve()
    raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("C7 config must be a mapping")
    required = {
        "analysis_mode": "actual_only",
        "research_mode": "descriptive_only",
        "market": "mkt_szse",
    }
    if any(raw.get(key) != value for key, value in required.items()):
        raise ValueError("C7 config must remain actual_only descriptive_only mkt_szse")
    date_range = raw.get("date_range")
    window = raw.get("window")
    if not isinstance(date_range, Mapping) or dict(date_range) != {
        "start": "2024-01-01", "end": "2026-06-30", "expected_trading_days": 601
    }:
        raise ValueError("C7 date range is not frozen")
    if not isinstance(window, Mapping) or dict(window) != {
        "start": "09:30:00", "end_exclusive": "09:35:00"
    }:
        raise ValueError("C7 Open5m window is not frozen")
    if tuple(int(value) for value in raw.get("lag_offsets_ms", ())) != LAG_OFFSETS_MS:
        raise ValueError("C7 lag offsets are not frozen")
    return dict(raw)


def build_c7_query_plan(
    *, day: str, codes: Sequence[str], table_parallelism: int,
    stream_query_shards_by_table: Mapping[str, int] | None = None,
) -> QueryPlan:
    universe = tuple(str(code) for code in codes)
    if not universe or any(len(code) != 6 or code[0] not in {"0", "3"} for code in universe):
        raise ValueError("C7 query requires point-in-time SZSE ordinary A shares")
    return QueryPlan.create(
        day,
        universe,
        tables=("order", "trade", "cancel"),
        data_time_upper_bound=f"{day} 09:35:10",
        columns_by_table=PRESCREEN_QUERY_COLUMNS,
        table_parallelism=int(table_parallelism),
        order_by_code_only=True,
        stream_query_shards_by_table=stream_query_shards_by_table,
    )


def _load_day_universe(day: str) -> tuple[str, ...]:
    reference = load_config(
        REPO_ROOT / "因子/algobench/configs/open5m_count_proxy_factor_matrix_v2.yaml"
    )
    universe = load_formal_universe(reference, [day])
    codes = tuple(sorted(universe["code"].astype(str).unique()))
    if not codes or any(code[0] not in {"0", "3"} for code in codes):
        raise ValueError("accepted point-in-time XSHE ordinary-A universe is empty or invalid")
    return codes


_DAY_SOURCE_END = object()


class _DirectDay:
    """Stream the first non-prefetched day without an extra thread queue."""

    def __init__(
        self,
        *,
        day: str,
        runtime: Mapping[str, object],
        batch_codes: int,
    ) -> None:
        self.day = day
        self._runtime = dict(runtime)
        self._batch_codes = int(batch_codes)
        self._universe = _load_day_universe(day)
        self._plan = build_c7_query_plan(
            day=day,
            codes=self._universe,
            table_parallelism=int(self._runtime["table_parallelism"]),
            stream_query_shards_by_table={
                str(key): int(value)
                for key, value in dict(
                    self._runtime["stream_query_shards_by_table"]
                ).items()
            },
        )

    def universe(self) -> tuple[str, ...]:
        return self._universe

    def batches(
        self,
    ) -> Iterator[tuple[tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame], ...]]:
        pending: list[tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]] = []
        for raw in iter_raw_day_by_code(
            self._plan,
            backend=str(self._runtime["parser_backend"]),
            arrow_threads=int(self._runtime["parser_threads_per_query"]),
        ):
            pending.append((raw.order, raw.trade, raw.cancel))
            if len(pending) >= self._batch_codes:
                yield tuple(pending)
                pending.clear()
        if pending:
            yield tuple(pending)

    def close(self) -> None:
        return None


class _PrefetchedDay:
    """Bounded producer that overlaps one day's query with prior-day replay."""

    def __init__(
        self,
        *,
        day: str,
        runtime: Mapping[str, object],
        batch_codes: int,
        queue_batches: int,
    ) -> None:
        self.day = day
        self._runtime = dict(runtime)
        self._batch_codes = int(batch_codes)
        self._queue: queue.Queue[object] = queue.Queue(
            maxsize=int(queue_batches)
        )
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._universe: tuple[str, ...] | None = None
        self._error: BaseException | None = None
        self._thread = threading.Thread(
            target=self._produce,
            name=f"c7-query-{day}",
            daemon=True,
        )
        self._thread.start()

    def _put(self, item: object) -> bool:
        while not self._stop.is_set():
            try:
                self._queue.put(item, timeout=0.2)
                return True
            except queue.Full:
                continue
        return False

    def _produce(self) -> None:
        try:
            universe = _load_day_universe(self.day)
            self._universe = universe
            plan = build_c7_query_plan(
                day=self.day,
                codes=universe,
                table_parallelism=int(self._runtime["table_parallelism"]),
                stream_query_shards_by_table={
                    str(key): int(value)
                    for key, value in dict(
                        self._runtime["stream_query_shards_by_table"]
                    ).items()
                },
            )
            self._ready.set()
            pending: list[tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]] = []
            for raw in iter_raw_day_by_code(
                plan,
                backend=str(self._runtime["parser_backend"]),
                arrow_threads=int(self._runtime["parser_threads_per_query"]),
            ):
                if self._stop.is_set():
                    return
                pending.append((raw.order, raw.trade, raw.cancel))
                if len(pending) >= self._batch_codes:
                    if not self._put(tuple(pending)):
                        return
                    pending.clear()
            if pending and not self._put(tuple(pending)):
                return
        except BaseException as exc:
            self._error = exc
        finally:
            self._ready.set()
            self._put(_DAY_SOURCE_END)

    def universe(self) -> tuple[str, ...]:
        self._ready.wait()
        if self._universe is None:
            if self._error is not None:
                raise self._error
            raise RuntimeError(f"C7 query source for {self.day} did not initialize")
        return self._universe

    def batches(
        self,
    ) -> Iterator[tuple[tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame], ...]]:
        self.universe()
        while True:
            item = self._queue.get()
            if item is _DAY_SOURCE_END:
                if self._error is not None:
                    raise self._error
                return
            yield item  # type: ignore[misc]

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.0)


def _warm_replay_worker() -> int:
    """Start process-pool workers before any query thread exists."""

    time.sleep(0.05)
    return os.getpid()


def _joint(geometry: pd.DataFrame) -> pd.DataFrame:
    status = geometry["geometry_status"].astype(str)
    return geometry.loc[
        geometry["q_relation"].isin(("Q<D", "Q=D", "Q>D"))
        & status.isin(("blocked_by_best", "exact_best_depletion", "penetrated_next_level"))
        & pd.to_numeric(geometry["trade_message_count"]).gt(0)
    ].reset_index(drop=True)


def build_lagged_match_counts(geometry: pd.DataFrame) -> pd.DataFrame:
    joint = _joint(geometry)
    rows: list[dict[str, object]] = []
    for offset in LAG_OFFSETS_MS:
        token = f"lag_{'m' if offset < 0 else 'p' if offset > 0 else 'z'}{abs(offset)}ms"
        observable = joint[f"lag_observable_{token}"].fillna(False).astype(bool)
        q = pd.to_numeric(joint.loc[observable, "submit_qty"]).to_numpy(dtype=np.int64)
        d = pd.to_numeric(
            joint.loc[observable, f"opponent_best_qty_{token}"]
        ).to_numpy(dtype=np.int64)
        rows.append(
            {
                "offset_ms": int(offset),
                "is_future_descriptive": bool(offset > 0),
                "eligible_orders": int(len(joint)),
                "observable_orders": int(observable.sum()),
                "exact_qty_match_orders": int(np.count_nonzero(q == d)),
                "q_lt_d_orders": int(np.count_nonzero(q < d)),
                "q_eq_d_orders": int(np.count_nonzero(q == d)),
                "q_gt_d_orders": int(np.count_nonzero(q > d)),
            }
        )
    result = pd.DataFrame(rows)
    for column in result.columns:
        if column.endswith("_orders") or column == "offset_ms":
            result[column] = result[column].astype("int64")
    result["exact_qty_match_mass"] = np.divide(
        result["exact_qty_match_orders"], result["observable_orders"],
        out=np.zeros(len(result), dtype=float), where=result["observable_orders"].ne(0),
    )
    return result


def _build_code_geometry(
    raw_frames: tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame],
    *, day: str, window_spec: object,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, float | int]]:
    parse_started = time.monotonic()
    events = build_event_stream(*raw_frames)
    parse_seconds = time.monotonic() - parse_started
    geometry_parts: list[pd.DataFrame] = []
    lag_parts: list[pd.DataFrame] = []
    prestate_seconds = 0.0
    geometry_seconds = 0.0
    for _, channel_events in events.groupby("channel_no", sort=False, observed=True):
        canonical = _canonical_prescreen_channel_block(
            channel_events.reset_index(drop=True), window_spec=window_spec
        )
        windows = split_event_windows(canonical)
        started = time.monotonic()
        accelerated = build_event_prestate_with_depth_accelerated(
            windows,
            top_n=2,
            event_prestate_columns=C7_PRESTATE_COLUMNS,
            emitted_event_legs=("order",),
            emit_execution_geometry=True,
        )
        if accelerated is None:
            prestate = build_event_prestate(
                windows,
                top_n=2,
                projected_columns=C7_PRESTATE_COLUMNS,
                emitted_event_legs=("order",),
            )
            checkpoints = build_depth_checkpoints(windows, top_n=2)
            fused_geometry = None
        else:
            prestate, checkpoints, fused_geometry = accelerated
        prestate_seconds += time.monotonic() - started
        started = time.monotonic()
        geometry = (
            classify_execution_geometry_events(windows, prestate)
            if fused_geometry is None
            else classify_execution_geometry_fused(
                windows.canonical_block.frame,
                prestate,
                fused_geometry,
            )
        )
        if not geometry.empty:
            joint = _joint(geometry)
            if accelerated is None:
                geometry = attach_lagged_opponent_depth(
                    geometry, checkpoints, offsets_ms=LAG_OFFSETS_MS
                )
                lag_parts.append(build_lagged_match_counts(geometry))
            else:
                lag_parts.append(count_lagged_opponent_depth_accelerated(
                    joint,
                    checkpoints,
                    offsets_ms=LAG_OFFSETS_MS,
                ))
            geometry_parts.append(geometry)
        geometry_seconds += time.monotonic() - started
    geometry = pd.concat(geometry_parts, ignore_index=True) if geometry_parts else pd.DataFrame()
    lagged = _pool_lag_tables(lag_parts) if lag_parts else pd.DataFrame()
    return geometry, lagged, {
        "parse_seconds": parse_seconds,
        "prestate_seconds": prestate_seconds,
        "geometry_seconds": geometry_seconds,
        "event_rows": len(events),
    }


def _build_sparse_tables(
    geometry: pd.DataFrame,
    *,
    lagged_counts: pd.DataFrame | None = None,
) -> dict[str, pd.DataFrame]:
    """Reduce one in-memory geometry block before crossing a process boundary."""

    return {
        "joint_counts.parquet": build_joint_relation_execution(geometry),
        "qty_frequency_exact.parquet": build_exact_quantity_frequencies(geometry),
        "lagged_match_counts.parquet": (
            build_lagged_match_counts(geometry)
            if lagged_counts is None
            else lagged_counts
        ),
        "order_type_price_reach.parquet": build_order_type_price_reach_table(geometry),
    }


def _build_batch_sparse_tables(
    raw_batch: tuple[tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame], ...],
    *,
    day: str,
    window_spec: object,
) -> tuple[dict[str, pd.DataFrame], dict[str, float | int]]:
    """Pool a bounded stock batch before returning sufficient statistics."""

    geometry_parts: list[pd.DataFrame] = []
    lag_parts: list[pd.DataFrame] = []
    totals: dict[str, float | int] = {
        "parse_seconds": 0.0,
        "prestate_seconds": 0.0,
        "geometry_seconds": 0.0,
        "event_rows": 0,
        "geometry_rows": 0,
    }
    for raw_frames in raw_batch:
        geometry, lagged, metrics = _build_code_geometry(
            raw_frames,
            day=day,
            window_spec=window_spec,
        )
        for key in (
            "parse_seconds", "prestate_seconds", "geometry_seconds",
            "event_rows",
        ):
            totals[key] += metrics[key]
        if not geometry.empty:
            geometry_parts.append(geometry)
            totals["geometry_rows"] += len(geometry)
        if not lagged.empty:
            lag_parts.append(lagged)
    geometry = (
        pd.concat(geometry_parts, ignore_index=True)
        if geometry_parts
        else pd.DataFrame()
    )
    aggregate_started = time.monotonic()
    lagged = _pool_lag_tables(lag_parts) if lag_parts else pd.DataFrame()
    tables = (
        _build_sparse_tables(geometry, lagged_counts=lagged)
        if not geometry.empty
        else {}
    )
    totals["aggregate_seconds"] = time.monotonic() - aggregate_started
    return tables, totals


def _pooled_mass(
    frame: pd.DataFrame,
    *,
    groups: Sequence[str],
) -> pd.DataFrame:
    result = frame.copy()
    denominator = result.groupby(list(groups), dropna=False)["order_count"].transform("sum")
    result["order_mass"] = np.divide(
        result["order_count"].to_numpy(dtype=float),
        denominator.to_numpy(dtype=float),
        out=np.zeros(len(result), dtype=float),
        where=denominator.to_numpy(dtype=float) != 0,
    )
    return result


def _pool_lag_tables(parts: Sequence[pd.DataFrame]) -> pd.DataFrame:
    raw = pd.concat(parts, ignore_index=True)
    keys = ["offset_ms", "is_future_descriptive"]
    values = [column for column in raw if column.endswith("_orders")]
    result = raw.groupby(keys, as_index=False)[values].sum()
    for column in values:
        result[column] = result[column].astype("int64")
    result["exact_qty_match_mass"] = np.divide(
        result["exact_qty_match_orders"],
        result["observable_orders"],
        out=np.zeros(len(result), dtype=float),
        where=result["observable_orders"].ne(0),
    )
    return result


def _combine_sparse_tables(
    parts: Sequence[dict[str, pd.DataFrame]],
) -> dict[str, pd.DataFrame]:
    """Pool worker-local sufficient statistics without rebuilding geometry."""

    names = (
        "joint_counts.parquet",
        "qty_frequency_exact.parquet",
        "lagged_match_counts.parquet",
        "order_type_price_reach.parquet",
    )
    collected = {
        name: [part[name] for part in parts if name in part and not part[name].empty]
        for name in names
    }
    if any(not frames for frames in collected.values()):
        missing = [name for name, frames in collected.items() if not frames]
        raise ValueError(f"C7 sparse workers produced no rows for: {missing}")

    joint_keys = ["scope_type", "scope_value", "q_relation", "execution_status"]
    joint = (
        pd.concat(collected["joint_counts.parquet"], ignore_index=True)
        .groupby(joint_keys, as_index=False, dropna=False)["order_count"]
        .sum()
    )
    joint["order_count"] = joint["order_count"].astype("int64")
    joint = _pooled_mass(joint, groups=joint_keys[:2])

    qty_keys = [
        "scope_type", "scope_value", "event_subset", "quantity_role", "qty"
    ]
    qty = (
        pd.concat(collected["qty_frequency_exact.parquet"], ignore_index=True)
        .groupby(qty_keys, as_index=False, dropna=False)["order_count"]
        .sum()
    )
    qty["order_count"] = qty["order_count"].astype("int64")
    qty = _pooled_mass(qty, groups=qty_keys[:-1])
    qty = qty.sort_values(
        [*qty_keys[:-1], "order_count", "qty"],
        ascending=[True] * (len(qty_keys) - 1) + [False, True],
    ).reset_index(drop=True)
    qty["qty_rank"] = qty.groupby(qty_keys[:-1]).cumcount().add(1).astype("int64")

    lag = _pool_lag_tables(collected["lagged_match_counts.parquet"])

    reach_raw = pd.concat(
        collected["order_type_price_reach.parquet"], ignore_index=True
    )
    reach_keys = [
        "dimension_type", "side", "dimension_value", "q_relation", "execution_status"
    ]
    reach = reach_raw.groupby(
        reach_keys, as_index=False, dropna=False
    )["order_count"].sum()
    reach["order_count"] = reach["order_count"].astype("int64")
    reach = _pooled_mass(
        reach,
        groups=["dimension_type", "side", "dimension_value"],
    )

    tables = {
        "joint_counts.parquet": joint,
        "qty_frequency_exact.parquet": qty,
        "lagged_match_counts.parquet": lag,
        "order_type_price_reach.parquet": reach,
    }
    validate_pattern_bundle(
        {
            "joint_relation_execution": joint,
            "qty_frequency_exact": qty,
            "order_type_price_reach": reach,
        }
    )
    return tables


@dataclass
class StageMetric:
    stage_id: str
    wall_seconds: float
    cpu_seconds: float
    peak_rss_bytes: int
    input_rows: int
    output_rows: int


@contextmanager
def _stage(metrics: list[StageMetric], stage_id: str, *, input_rows: int = 0) -> Iterator[dict[str, int]]:
    started = time.monotonic()
    cpu_started = time.process_time()
    counts = {"output_rows": 0}
    try:
        yield counts
    finally:
        metrics.append(
            StageMetric(
                stage_id=stage_id,
                wall_seconds=time.monotonic() - started,
                cpu_seconds=time.process_time() - cpu_started,
                peak_rss_bytes=psutil.Process().memory_info().rss,
                input_rows=int(input_rows), output_rows=int(counts["output_rows"]),
            )
        )


def _write_daily_tables(root: Path, geometry: pd.DataFrame) -> dict[str, pd.DataFrame]:
    tables = _build_sparse_tables(geometry)
    validate_pattern_bundle(
        {
            "joint_relation_execution": tables["joint_counts.parquet"],
            "qty_frequency_exact": tables["qty_frequency_exact.parquet"],
            "order_type_price_reach": tables["order_type_price_reach.parquet"],
        }
    )
    for name, frame in tables.items():
        frame.to_parquet(root / name, index=False)
    return tables


def _write_sparse_tables(
    root: Path,
    tables: Mapping[str, pd.DataFrame],
) -> None:
    for name, frame in tables.items():
        frame.to_parquet(root / name, index=False)


def run_day(
    *, day: str, output_root: Path, config_path: Path,
    expected_revision: str,
    executor: ProcessPoolExecutor,
    raw_source: _DirectDay | _PrefetchedDay | None,
    on_query_complete: Callable[[], None] | None = None,
    universe_codes: Sequence[str] | None = None,
) -> tuple[Path, list[StageMetric], dict[str, object]]:
    config = load_pattern_config(config_path)
    runtime = dict(config["runtime"])
    universe = tuple(
        universe_codes
        or (raw_source.universe() if raw_source is not None else _load_day_universe(day))
    )
    identity = day_identity(
        revision=expected_revision, config_sha256=sha256_file(config_path),
        date=day, universe_codes=universe,
    )
    existing = output_root / "daily" / f"date={day}"
    if existing.exists():
        return existing, [], identity
    if raw_source is None:
        raise ValueError("raw_source is required for an incomplete C7 day")
    metrics: list[StageMetric] = []
    specs = load_formal_evaluation_specs(
        REPO_ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
    )
    futures: set[Future[tuple[dict[str, pd.DataFrame], dict[str, float | int]]]] = set()
    parts: list[tuple[dict[str, pd.DataFrame], dict[str, float | int]]] = []
    raw_rows = 0
    workers = min(int(runtime["replay_workers"]), len(universe))
    batch_codes = int(runtime.get("replay_batch_codes", 32))
    if batch_codes <= 0:
        raise ValueError("replay_batch_codes must be positive")
    max_in_flight = max(workers, workers * 2)

    def collect(*, block: bool) -> None:
        if not futures:
            return
        done, _ = wait(
            futures,
            return_when=FIRST_COMPLETED,
            timeout=None if block else 0,
        )
        for future in done:
            futures.remove(future)
            parts.append(future.result())

    with _stage(metrics, "l2_query_extract") as counts:
        for raw_batch in raw_source.batches():
            raw_rows += sum(
                len(frame)
                for frames in raw_batch
                for frame in frames
            )
            futures.add(executor.submit(
                _build_batch_sparse_tables,
                raw_batch,
                day=day,
                window_spec=specs.factor_windows["open5m_v1"],
            ))
            collect(block=False)
            if len(futures) >= max_in_flight:
                collect(block=True)
        counts["output_rows"] = raw_rows
    if on_query_complete is not None:
        on_query_complete()
    with _stage(metrics, "parse_normalize", input_rows=raw_rows) as counts:
        while futures:
            collect(block=True)
        counts["output_rows"] = sum(int(meta["event_rows"]) for _, meta in parts)
    with _stage(metrics, "event_prestate_and_checkpoints", input_rows=raw_rows) as counts:
        counts["output_rows"] = sum(int(meta["geometry_rows"]) for _, meta in parts)
    with _stage(metrics, "execution_geometry", input_rows=raw_rows) as counts:
        geometry_rows = sum(int(meta["geometry_rows"]) for _, meta in parts)
        if geometry_rows == 0:
            raise ValueError("C7 day produced no order-attributable execution geometry")
        counts["output_rows"] = geometry_rows
    day_tables: dict[str, pd.DataFrame] = {}
    with _stage(metrics, "daily_sparse_aggregation", input_rows=geometry_rows) as counts:
        day_tables.update(_combine_sparse_tables([tables for tables, _ in parts if tables]))
        def build(staging: Path) -> None:
            _write_sparse_tables(staging, day_tables)
        shard = commit_day_shard(output_root=output_root, identity=identity, build=build)
        counts["output_rows"] = sum(len(frame) for frame in day_tables.values())
    return shard, metrics, identity


def _artifact_hashes(root: Path, names: Sequence[str]) -> dict[str, str]:
    missing = [name for name in names if not (root / name).is_file()]
    if missing:
        raise FileNotFoundError(f"required C7 artifacts are missing: {missing}")
    return {name: sha256_file(root / name) for name in names}


def run(args: argparse.Namespace) -> dict[str, object]:
    if _git_revision() != args.expected_revision:
        raise RuntimeError("working revision does not match --expected-revision")
    config_path = args.config.resolve()
    config = load_pattern_config(config_path)
    output_root = args.output_root.resolve()
    scratch_root = args.scratch_root.resolve()
    progress_path = (args.progress_path or output_root / "progress.json").resolve()
    if progress_path != output_root / "progress.json":
        raise ValueError("progress path must be OUTPUT_ROOT/progress.json")
    output_root.mkdir(parents=True, exist_ok=True)
    scratch_root.mkdir(parents=True, exist_ok=True)
    business_started = time.monotonic()
    cpu_started = time.process_time()
    started_at = datetime.now(timezone.utc).isoformat()

    reference = load_config(
        REPO_ROOT / "因子/algobench/configs/open5m_count_proxy_factor_matrix_v2.yaml"
    )
    if args.date == args.end:
        dates = (args.date,)
    else:
        dates = validate_history_dates(load_formal_dates(
            reference, start_date=args.date, end_date=args.end
        ))
    all_metrics: list[StageMetric] = []
    identities = []
    runtime = dict(config["runtime"])
    replay_workers = int(runtime["replay_workers"])
    batch_codes = int(runtime.get("replay_batch_codes", 32))
    queue_batches = int(runtime.get("prefetch_queue_batches", 2))
    if replay_workers <= 0 or batch_codes <= 0 or queue_batches <= 0:
        raise ValueError("C7 worker and bounded-prefetch settings must be positive")
    context = multiprocessing.get_context("spawn" if os.name == "nt" else "fork")
    prefetched_source: _PrefetchedDay | None = None

    def source_for(day: str) -> _PrefetchedDay:
        return _PrefetchedDay(
            day=day,
            runtime=runtime,
            batch_codes=batch_codes,
            queue_batches=queue_batches,
        )

    def direct_source_for(day: str) -> _DirectDay:
        return _DirectDay(
            day=day,
            runtime=runtime,
            batch_codes=batch_codes,
        )

    with ProcessPoolExecutor(
        max_workers=replay_workers,
        mp_context=context,
    ) as executor:
        warm_started = time.monotonic()
        warm_cpu_started = time.process_time()
        warm_futures = [
            executor.submit(_warm_replay_worker)
            for _ in range(replay_workers)
        ]
        for future in warm_futures:
            future.result()
        all_metrics.append(
            StageMetric(
                stage_id="l2_query_extract",
                wall_seconds=time.monotonic() - warm_started,
                cpu_seconds=time.process_time() - warm_cpu_started,
                peak_rss_bytes=psutil.Process().memory_info().rss,
                input_rows=0,
                output_rows=0,
            )
        )
        try:
            for index, day in enumerate(dates):
                existing = output_root / "daily" / f"date={day}"
                source = prefetched_source
                prefetched_source = None
                if existing.exists():
                    if source is not None:
                        source.close()
                    source = None
                    universe_codes = _load_day_universe(day)
                else:
                    if source is None or source.day != day:
                        if source is not None:
                            source.close()
                        source = direct_source_for(day)
                    universe_codes = None

                def begin_next_query() -> None:
                    nonlocal prefetched_source
                    if index + 1 >= len(dates):
                        return
                    next_day = dates[index + 1]
                    next_shard = output_root / "daily" / f"date={next_day}"
                    if not next_shard.exists():
                        prefetched_source = source_for(next_day)

                try:
                    shard, metrics, identity = run_day(
                        day=day,
                        output_root=output_root,
                        config_path=config_path,
                        expected_revision=args.expected_revision,
                        executor=executor,
                        raw_source=source,
                        on_query_complete=(
                            begin_next_query if source is not None else None
                        ),
                        universe_codes=universe_codes,
                    )
                finally:
                    if source is not None:
                        source.close()
                all_metrics.extend(metrics)
                identities.append(identity)
                _write_json(progress_path, {
                    "schema_version": "c7-exact-depth-progress-v1",
                    "status": "running",
                    "completed_dates": index + 1,
                    "total_dates": len(dates),
                    "last_date": day,
                    "last_shard": str(shard),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                })
        finally:
            if prefetched_source is not None:
                prefetched_source.close()

    manifest = {
        "schema_version": "c7-exact-depth-run-manifest-v1",
        "revision": args.expected_revision, "config_sha256": sha256_file(config_path),
        "dates": list(dates), "date_count": len(dates), "market": "mkt_szse",
        "window": "[09:30:00,09:35:00)", "analysis_mode": "actual_only",
        "research_mode": "descriptive_only", "started_at": started_at,
    }
    _write_json(output_root / "run_manifest.json", manifest)
    write_started = time.monotonic()
    write_cpu_started = time.process_time()
    reduce_daily_shards(output_root=output_root, dates=dates)
    render_report(run_root=output_root)
    quality = pd.DataFrame([
        {"date": identity["date"], "universe_count": identity["universe_count"],
         "universe_sha256": identity["universe_sha256"]}
        for identity in identities
    ])
    (output_root / "quality").mkdir(exist_ok=True)
    quality.to_parquet(output_root / "quality/daily_quality.parquet", index=False)
    all_metrics.append(
        StageMetric(
            stage_id="write_render_validate_hash",
            wall_seconds=time.monotonic() - write_started,
            cpu_seconds=time.process_time() - write_cpu_started,
            peak_rss_bytes=psutil.Process().memory_info().rss,
            input_rows=len(dates),
            output_rows=7,
        )
    )
    performance = output_root / "performance"
    performance.mkdir(exist_ok=True)
    stage_frame = pd.DataFrame(asdict(metric) for metric in all_metrics)
    if stage_frame.empty:
        stage_frame = pd.DataFrame(columns=[field for field in StageMetric.__dataclass_fields__])
    stage_frame.to_parquet(performance / "stage_metrics.parquet", index=False)
    evidence_names = (
        "run_manifest.json", "quality/daily_quality.parquet",
        "tables/joint_relation_execution.parquet", "tables/qty_frequency_exact.parquet",
        "tables/lagged_depth_match.parquet", "tables/order_type_price_reach.parquet",
        "tables/daily_pattern.parquet", "c7_exact_depth_pattern.html",
        "performance/stage_metrics.parquet",
    )
    artifact_hashes = _artifact_hashes(output_root, evidence_names)
    evidence = output_root / "evidence/SHA256SUMS"
    evidence.parent.mkdir(exist_ok=True)
    evidence.write_text(
        "".join(f"{digest}  {name}\n" for name, digest in artifact_hashes.items()),
        encoding="utf-8",
    )
    correctness = validate_run_outputs(output_root)
    elapsed = time.monotonic() - business_started
    result = {
        "schema_version": "c7-exact-depth-pattern-result-v1", "status": "complete",
        "revision": args.expected_revision, "config_sha256": sha256_file(config_path),
        "date": dates[0] if len(dates) == 1 else None,
        "date_count": len(dates), "cold_end_to_end_wall_seconds": elapsed,
        "cpu_seconds": time.process_time() - cpu_started,
        "peak_rss_bytes": max([psutil.Process().memory_info().rss, *[m.peak_rss_bytes for m in all_metrics]]),
        "correctness": correctness, "artifacts": artifact_hashes,
    }
    _write_json(output_root / "RESULT.json", result)
    artifact_hashes["RESULT.json"] = sha256_file(output_root / "RESULT.json")
    _write_json(performance / "run_summary.json", result)
    with evidence.open("a", encoding="utf-8") as stream:
        stream.write(f"{artifact_hashes['RESULT.json']}  RESULT.json\n")
        stream.write(f"{sha256_file(performance / 'run_summary.json')}  performance/run_summary.json\n")
    _write_json(progress_path, {
        "schema_version": "c7-exact-depth-progress-v1", "status": "complete",
        "completed_dates": len(dates), "total_dates": len(dates),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    })
    return result


def validate_run_outputs(root: str | Path) -> dict[str, bool]:
    path = Path(root)
    joint = pd.read_parquet(path / "tables/joint_relation_execution.parquet")
    qty = pd.read_parquet(path / "tables/qty_frequency_exact.parquet")
    lag = pd.read_parquet(path / "tables/lagged_depth_match.parquet")
    all_joint = joint.query("scope_type == 'all' and scope_value == 'all'")
    q_equal = int(all_joint.loc[all_joint["q_relation"].eq("Q=D"), "order_count"].sum())
    qty_equal = int(qty.query(
        "scope_type == 'all' and scope_value == 'all' and event_subset == 'ratio_exact_submit_qty'"
    )["order_count"].sum())
    lag_zero = int(lag.loc[lag["offset_ms"].eq(0), "exact_qty_match_orders"].sum())
    return {
        "joint_conservation": int(all_joint["order_count"].sum()) >= q_equal,
        "exact_quantity_conservation": q_equal == qty_equal,
        "lag_zero_conservation": q_equal == lag_zero,
        "report_traceability": (path / "c7_exact_depth_pattern.html").is_file(),
        "forbidden_outputs_absent": not any(
            token in file.name.casefold()
            for file in path.rglob("*") if file.is_file()
            for token in ("factor", "return", "null")
        ),
    }


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser(description=__doc__)
    value.add_argument("--config", type=Path, required=True)
    value.add_argument("--output-root", type=Path, required=True)
    value.add_argument("--scratch-root", type=Path, required=True)
    value.add_argument("--expected-revision", required=True)
    value.add_argument("--date", required=True)
    value.add_argument("--end", required=True)
    value.add_argument("--progress-path", type=Path)
    return value


def main(argv: Sequence[str] | None = None) -> int:
    payload = run(parser().parse_args(argv))
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
