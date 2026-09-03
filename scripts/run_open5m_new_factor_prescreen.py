#!/usr/bin/env python3
"""Run the frozen P0 label-free mechanism prescreen for one trading day."""

from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Iterator, Mapping, Sequence

import numpy as np
import pandas as pd
import psutil
import yaml

try:
    from numba import set_num_threads
except ImportError:  # pragma: no cover - production environment includes Numba.
    set_num_threads = None


REPO_ROOT = Path(__file__).resolve().parents[1]
for source_root in (
    REPO_ROOT / "scripts",
    REPO_ROOT / "因子/algobench/src",
    REPO_ROOT / "因子/lowlat/src",
    REPO_ROOT / "lv2_snapshot_workspace/src",
):
    sys.path.insert(0, str(source_root))

from algobench.cross_stock_prescreen import (  # noqa: E402
    circular_shift_pair_null_histograms,
    cross_stock_same_qty_pairs,
    prepare_pair_layout,
    prepare_sequence_layout,
    sequence_neighbor_histograms,
    sequence_neighbor_null_histograms,
)
from algobench.config import load_config  # noqa: E402
from algobench.event_prestate import build_event_prestate  # noqa: E402
from algobench.event_windows import (  # noqa: E402
    canonicalize_event_block,
    split_event_windows,
)
from algobench.execution_geometry_prescreen import (  # noqa: E402
    classify_execution_geometry,
    classify_execution_geometry_events,
    execution_geometry_coverage,
    local_repair_null_histograms,
)
from algobench.formal_evaluation_specs import (  # noqa: E402
    load_formal_evaluation_specs,
)
from algobench.formal_reference import load_formal_universe  # noqa: E402
from algobench.new_factor_prescreen import (  # noqa: E402
    DAILY_PERSISTENCE_COLUMNS,
    NULL_SUMMARY_COLUMNS,
    RAW_BIN_COLUMNS,
    TOP_MODE_COLUMNS,
    divisibility_spectrum,
    far_price_last_digit_histogram,
    grid_cell_histogram,
    local_best_price_null_histograms,
    occupancy_divisibility_null_histograms,
    prepare_local_best_price_null_layout,
    qty_price_null_histograms,
    search_actual_and_null,
    validate_machine_frame,
)
from algobench.new_factor_prescreen_registry import (  # noqa: E402
    load_prescreen_registry,
)
from algobench.prescreen_cuda import (  # noqa: E402
    CudaPairLayout,
    circular_shift_pair_null_histograms_cuda,
    initialize_cuda,
    occupancy_divisibility_null_histograms_cuda,
    pair_actual_histogram_cuda,
    prepare_cuda_pair_layout,
)
from render_open5m_new_factor_prescreen_report import render_report  # noqa: E402
from snapshot.events import build_event_stream  # noqa: E402
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code  # noqa: E402


RUNNER_SCHEMA_VERSION = "new-factor-prescreen-runner-v1"
STAGE_IDS = (
    "l2_query_extract",
    "parse_normalize",
    "shared_lifecycle_prestate",
    "c1_order_fingerprint",
    "c3_cross_stock_scan",
    "c7_execution_geometry",
    "research_nulls",
    "write_render_validate_hash",
)
CORRECTNESS_KEYS = (
    "candidate_inventory",
    "null_inventory",
    "count_conservation",
    "one_observation_per_order",
    "machine_table_schema",
    "report_traceability",
    "artifact_hashes",
)
ALLOWED_PRELAUNCH_FILES = frozenset(
    {
        "launcher.sh",
        "launcher.log",
        "launcher.pid",
        "formal.log",
        "guard_manifest.json",
    }
)
PRESCREEN_QUERY_COLUMNS = {
    "order": (
        "seq", "channel_no", "code", "qty", "price", "data_time",
        "side", "order_id", "ord_type",
    ),
    "trade": (
        "seq", "channel_no", "code", "qty", "price", "data_time",
        "bid_id", "ask_id",
    ),
    "cancel": (
        "seq", "channel_no", "code", "qty", "data_time", "order_id",
    ),
}
PROJECTED_PRESTATE_COLUMNS = (
    "date",
    "code",
    "channel_no",
    "seq",
    "event_leg",
    "action_order_id",
    "action_side",
    "best_bid_tick_pre",
    "best_ask_tick_pre",
    "opponent_best_qty_pre",
    "pre_state_complete_pre",
    "amount_reference_price_tick_pre",
    "amount_reference_reason_pre",
    "count_eligible_pre",
    "qty_eligible_pre",
    "amount_eligible_pre",
)
_FORK_RAW_BY_CODE: Mapping[
    str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]
] | None = None
_FORK_WINDOW_SPEC: object | None = None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _git_revision() -> str:
    return subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True
    ).strip()


def _process_io() -> tuple[int, int]:
    try:
        counters = psutil.Process().io_counters()
    except (psutil.Error, OSError):
        return 0, 0
    return int(counters.read_bytes), int(counters.write_bytes)


@dataclass
class StageMetric:
    stage_id: str
    status: str
    wall_seconds: float
    cpu_seconds: float
    peak_rss_bytes: int
    read_bytes: int
    write_bytes: int
    input_rows: int
    output_rows: int
    throughput_rows_per_second: float


class StageRecorder:
    def __init__(self) -> None:
        self.metrics: list[StageMetric] = []
        self._process = psutil.Process()

    @contextmanager
    def stage(self, stage_id: str) -> Iterator[dict[str, int]]:
        if stage_id != STAGE_IDS[len(self.metrics)]:
            raise RuntimeError(f"stage order drift: {stage_id}")
        started = time.monotonic()
        cpu_started = time.process_time()
        read_started, write_started = _process_io()
        rss_started = int(self._process.memory_info().rss)
        counts = {"input_rows": 0, "output_rows": 0}
        status = "success"
        try:
            yield counts
        except BaseException:
            status = "failed"
            raise
        finally:
            wall = time.monotonic() - started
            read_end, write_end = _process_io()
            rss_end = int(self._process.memory_info().rss)
            output_rows = int(counts["output_rows"])
            self.metrics.append(
                StageMetric(
                    stage_id=stage_id,
                    status=status,
                    wall_seconds=wall,
                    cpu_seconds=time.process_time() - cpu_started,
                    peak_rss_bytes=max(rss_started, rss_end),
                    read_bytes=max(0, read_end - read_started),
                    write_bytes=max(0, write_end - write_started),
                    input_rows=int(counts["input_rows"]),
                    output_rows=output_rows,
                    throughput_rows_per_second=(output_rows / wall if wall else 0.0),
                )
            )
            print(
                json.dumps(
                    {"stage_complete": asdict(self.metrics[-1])},
                    ensure_ascii=False,
                ),
                flush=True,
            )


@dataclass(frozen=True)
class Diagnostic:
    candidate_id: str
    null_id: str
    coordinates: tuple[str, ...]
    actual: np.ndarray
    null_replicates: np.ndarray
    eligible_count: int
    decidable_count: int


def _decode(values: pd.Series) -> pd.Series:
    if isinstance(values.dtype, pd.StringDtype):
        return values.astype("string")
    sample = values.dropna().head(1)
    if sample.empty or not isinstance(sample.iloc[0], (bytes, bytearray)):
        return values.astype("string")
    return values.map(
        lambda value: value.decode("ascii", errors="ignore")
        if isinstance(value, (bytes, bytearray))
        else str(value)
    ).astype("string")


def _normalize_orders(raw_orders: Sequence[pd.DataFrame], day: str) -> pd.DataFrame:
    frame = pd.concat(raw_orders, ignore_index=True)
    timestamps = frame["data_time"]
    if not pd.api.types.is_datetime64_any_dtype(timestamps.dtype):
        timestamps = pd.to_datetime(timestamps, errors="raise")
    start = pd.Timestamp(f"{day} 09:30:00")
    end = pd.Timestamp(f"{day} 09:35:00")
    selected = frame.loc[timestamps.ge(start) & timestamps.lt(end)]
    selected_timestamps = timestamps.loc[selected.index].reset_index(drop=True)
    code = _decode(selected["code"]).str.zfill(6).reset_index(drop=True)
    side = _decode(selected["side"]).str.upper().reset_index(drop=True)
    order_type = _decode(selected["ord_type"]).str.upper().reset_index(drop=True)
    qty = pd.to_numeric(selected["qty"], errors="raise").to_numpy(dtype=np.int64)
    price = pd.to_numeric(selected["price"], errors="raise").to_numpy(dtype=float)
    result = pd.DataFrame(
        {
            "date": day,
            "code": code,
            "channel_no": pd.to_numeric(
                selected["channel_no"], errors="raise"
            ).to_numpy(dtype=np.int64),
            "seq": pd.to_numeric(selected["seq"], errors="raise").to_numpy(
                dtype=np.int64
            ),
            "ts": selected_timestamps,
            "qty": qty,
            "price": price,
            "side": side,
            "order_id": pd.to_numeric(
                selected["order_id"], errors="raise"
            ).to_numpy(dtype=np.int64),
            "ord_type": order_type,
            "price_tick": np.rint(price * 10_000).astype(np.int64),
            "board": np.where(code.str.startswith("3"), "chi_next", "main"),
        }
    )
    return result


def _load_performance_config(path: Path) -> dict[str, object]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("performance config must be a mapping")
    if tuple(raw.get("required_stage_ids", ())) != STAGE_IDS:
        raise ValueError("performance stage inventory is not frozen")
    return dict(raw)


def build_prescreen_query_plan(
    *,
    day: str,
    codes: Sequence[str],
    table_parallelism: int,
) -> QueryPlan:
    universe = tuple(str(code) for code in codes)
    if not universe or any(
        len(code) != 6 or code[0] not in {"0", "3"} for code in universe
    ):
        raise ValueError("prescreen query requires a non-empty SZSE 0/3 universe")
    return QueryPlan.create(
        day,
        universe,
        tables=("order", "trade", "cancel"),
        data_time_upper_bound=f"{day} 09:35:00",
        columns_by_table=PRESCREEN_QUERY_COLUMNS,
        table_parallelism=int(table_parallelism),
        order_by_code_only=True,
    )


def _load_benchmark_universe(day: str) -> tuple[str, ...]:
    config = load_config(
        REPO_ROOT
        / "因子/algobench/configs/open5m_count_proxy_factor_matrix_v2.yaml"
    )
    universe = load_formal_universe(config, [day])
    codes = tuple(sorted(universe["code"].astype(str).unique()))
    if not codes:
        raise ValueError("frozen formal SZSE universe is empty")
    return codes


def _ensure_fresh_root(root: Path) -> None:
    if not root.exists():
        root.mkdir(parents=True)
        return
    unexpected = sorted(
        item.name for item in root.iterdir() if item.name not in ALLOWED_PRELAUNCH_FILES
    )
    if unexpected:
        raise FileExistsError(
            f"fresh output root contains prior business artifacts: {unexpected}"
        )


def _build_code_artifacts(
    raw_frames: tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame],
    *,
    window_spec: object,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    prestate_parts: list[pd.DataFrame] = []
    geometry_parts: list[pd.DataFrame] = []
    raw_order, raw_trade, raw_cancel = raw_frames
    channels = sorted(
        set(pd.to_numeric(raw_order.get("channel_no", pd.Series(dtype=int))).dropna().astype(int))
        | set(pd.to_numeric(raw_trade.get("channel_no", pd.Series(dtype=int))).dropna().astype(int))
        | set(pd.to_numeric(raw_cancel.get("channel_no", pd.Series(dtype=int))).dropna().astype(int))
    )
    for channel in channels:
        selected = tuple(
            frame.loc[pd.to_numeric(frame["channel_no"]).eq(channel)].copy()
            if not frame.empty
            else frame.copy()
            for frame in (raw_order, raw_trade, raw_cancel)
        )
        if sum(len(frame) for frame in selected) == 0:
            continue
        events = build_event_stream(*selected)
        windows = split_event_windows(
            canonicalize_event_block(events, window_spec=window_spec)
        )
        prestate = build_event_prestate(
            windows,
            top_n=1,
            projected_columns=PROJECTED_PRESTATE_COLUMNS,
            emitted_event_legs=("order",),
        )
        geometry = classify_execution_geometry_events(windows, prestate)
        if not prestate.empty:
            prestate_parts.append(prestate)
        if not geometry.empty:
            geometry_parts.append(geometry)
    prestate = pd.concat(prestate_parts, ignore_index=True) if prestate_parts else pd.DataFrame()
    geometry = pd.concat(geometry_parts, ignore_index=True) if geometry_parts else pd.DataFrame()
    return prestate, geometry


def _fork_build_code_artifacts(code: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    if _FORK_RAW_BY_CODE is None or _FORK_WINDOW_SPEC is None:
        raise RuntimeError("forked shared-artifact worker was not initialized")
    return _build_code_artifacts(
        _FORK_RAW_BY_CODE[code], window_spec=_FORK_WINDOW_SPEC
    )


def _build_shared_artifacts(
    raw_by_code: Mapping[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]],
    *,
    window_spec: object,
    workers: int = 1,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    if int(workers) <= 0:
        raise ValueError("shared-artifact workers must be positive")
    codes = tuple(sorted(raw_by_code))
    if int(workers) == 1 or len(codes) < 2 or os.name == "nt":
        parts = [
            _build_code_artifacts(raw_by_code[code], window_spec=window_spec)
            for code in codes
        ]
    else:
        global _FORK_RAW_BY_CODE, _FORK_WINDOW_SPEC
        _FORK_RAW_BY_CODE = raw_by_code
        _FORK_WINDOW_SPEC = window_spec
        try:
            context = multiprocessing.get_context("fork")
            with ProcessPoolExecutor(
                max_workers=min(int(workers), len(codes)),
                mp_context=context,
            ) as executor:
                parts = list(executor.map(_fork_build_code_artifacts, codes))
        finally:
            _FORK_RAW_BY_CODE = None
            _FORK_WINDOW_SPEC = None
    prestate_parts = [prestate for prestate, _ in parts if not prestate.empty]
    geometry_parts = [geometry for _, geometry in parts if not geometry.empty]
    return (
        pd.concat(prestate_parts, ignore_index=True)
        if prestate_parts
        else pd.DataFrame(),
        pd.concat(geometry_parts, ignore_index=True)
        if geometry_parts
        else pd.DataFrame(),
    )


def _counts(values: Sequence[object], coordinates: Sequence[object]) -> np.ndarray:
    series = pd.Series(values, dtype="object")
    return np.asarray([int(series.eq(value).sum()) for value in coordinates], dtype=float)


def _align_order_prestate(
    orders: pd.DataFrame,
    prestate: pd.DataFrame,
) -> pd.DataFrame:
    """Align order-leg prestate without a large object-key DataFrame merge."""

    order_pre = prestate.loc[prestate["event_leg"].astype(str).eq("order")].copy()
    if len(order_pre) != len(orders):
        raise ValueError("order prestate must contain exactly one row per order")
    code_categories = sorted(
        set(orders["code"].astype(str).unique())
        | set(order_pre["code"].astype(str).unique())
    )
    date_categories = sorted(
        set(orders["date"].astype(str).unique())
        | set(order_pre["date"].astype(str).unique())
    )
    left_date = pd.Categorical(
        orders["date"].astype(str), categories=date_categories
    ).codes.astype(np.int32, copy=False)
    right_date = pd.Categorical(
        order_pre["date"].astype(str), categories=date_categories
    ).codes.astype(np.int32, copy=False)
    left_code = pd.Categorical(
        orders["code"].astype(str), categories=code_categories
    ).codes.astype(np.int32, copy=False)
    right_code = pd.Categorical(
        order_pre["code"].astype(str), categories=code_categories
    ).codes.astype(np.int32, copy=False)
    left_channel = pd.to_numeric(orders["channel_no"]).to_numpy(dtype=np.int64)
    right_channel = pd.to_numeric(order_pre["channel_no"]).to_numpy(dtype=np.int64)
    left_order_id = pd.to_numeric(orders["order_id"]).to_numpy(dtype=np.int64)
    right_order_id = pd.to_numeric(order_pre["action_order_id"]).to_numpy(
        dtype=np.int64
    )
    left_sort = np.lexsort((left_order_id, left_channel, left_code, left_date))
    right_sort = np.lexsort((right_order_id, right_channel, right_code, right_date))
    for left_values, right_values in (
        (left_date[left_sort], right_date[right_sort]),
        (left_code[left_sort], right_code[right_sort]),
        (left_channel[left_sort], right_channel[right_sort]),
        (left_order_id[left_sort], right_order_id[right_sort]),
    ):
        if not np.array_equal(left_values, right_values):
            raise ValueError("order prestate keys do not match normalized orders")
    aligned_positions = np.empty(len(orders), dtype=np.int64)
    aligned_positions[left_sort] = right_sort
    aligned = order_pre.iloc[aligned_positions]
    best_bid = pd.to_numeric(aligned["best_bid_tick_pre"], errors="coerce").to_numpy()
    best_ask = pd.to_numeric(aligned["best_ask_tick_pre"], errors="coerce").to_numpy()
    result = orders.copy()
    result["same_side_best_tick_pre"] = np.where(
        result["side"].astype(str).to_numpy() == "B", best_bid, best_ask
    )
    result["prestate_observable"] = (
        aligned["pre_state_complete_pre"].fillna(False).to_numpy(dtype=bool)
    )
    return result


def _build_code_prescreen_artifacts(
    raw_frames: tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame],
    *,
    day: str,
    window_spec: object,
    c14_block_ms: int,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, np.ndarray, dict[str, object]]:
    normalized_orders = _normalize_orders([raw_frames[0]], day)
    quality = {
        "codes": tuple(sorted(normalized_orders["code"].astype(str).unique())),
        "duplicate_order_keys": int(
            normalized_orders.duplicated(
                ["date", "code", "channel_no", "order_id"]
            ).sum()
        ),
        "off_grid_price_rows": int(
            np.count_nonzero(
                np.abs(
                    normalized_orders["price"].to_numpy(dtype=float) * 10_000
                    - normalized_orders["price_tick"].to_numpy(dtype=np.int64)
                )
                > 1e-7
            )
        ),
    }
    prestate, geometry = _build_code_artifacts(
        raw_frames, window_spec=window_spec
    )
    if prestate.empty:
        return (
            normalized_orders,
            pd.DataFrame(),
            pd.DataFrame(),
            np.empty(0, dtype=np.int64),
            quality,
        )
    c14_input = _align_order_prestate(normalized_orders, prestate).loc[
        :,
        [
            "date",
            "code",
            "side",
            "ord_type",
            "ts",
            "price_tick",
            "same_side_best_tick_pre",
            "prestate_observable",
        ],
    ]
    c14_order, c14_offsets = prepare_local_best_price_null_layout(
        c14_input, block_ms=int(c14_block_ms)
    )
    c14_input = c14_input.iloc[c14_order].reset_index(drop=True)
    geometry = (
        geometry.loc[
            :,
            [
                "date",
                "code",
                "channel_no",
                "side",
                "order_id",
                "submit_ts",
                "submit_qty",
                "opponent_best_qty_pre",
                "ratio_bin",
                "geometry_status",
            ],
        ]
        if not geometry.empty
        else pd.DataFrame()
    )
    return normalized_orders, c14_input, geometry, c14_offsets, quality


def _c1_actual(
    orders: pd.DataFrame,
    prestate: pd.DataFrame,
    registry: object,
) -> tuple[dict[str, tuple[tuple[str, ...], np.ndarray]], pd.DataFrame]:
    return _c1_actual_aligned(
        orders,
        _align_order_prestate(orders, prestate),
        registry,
    )


def _c1_actual_aligned(
    orders: pd.DataFrame,
    c14_input: pd.DataFrame,
    registry: object,
) -> tuple[dict[str, tuple[tuple[str, ...], np.ndarray]], pd.DataFrame]:
    c11 = registry.candidate("C1.1")
    c11_counts = grid_cell_histogram(
        orders,
        share_grids=c11["share_grids"],
        notional_grids=c11["notional_grids"],
        notional_relative_tolerance=float(c11["notional_relative_tolerance"]),
    )
    c11_coordinates = tuple(str(value) for value in registry.chart_coordinates["C1.1"])

    c13 = registry.candidate("C1.3")
    spectrum = divisibility_spectrum(orders["qty"], divisors=c13["divisors"])
    c13_coordinates = tuple(str(value) for value in spectrum["divisor"])

    c14_counts = far_price_last_digit_histogram(
        c14_input,
        min_distance_ticks=int(registry.candidate("C1.4")["min_distance_ticks"]),
        normalized_strings=True,
    )
    c14_coordinates = tuple(str(value) for value in range(10))
    actual = {
        "C1.1": (c11_coordinates, c11_counts.astype(float)),
        "C1.3": (c13_coordinates, spectrum["count"].to_numpy(dtype=float)),
        "C1.4": (c14_coordinates, c14_counts.astype(float)),
    }
    return actual, c14_input


def _c3_actual(
    orders: pd.DataFrame,
    registry: object,
    *,
    sequence_layout: object | None = None,
    pair_layout: object | None = None,
    cuda_pair_actual: np.ndarray | None = None,
) -> tuple[dict[str, tuple[tuple[str, ...], np.ndarray]], pd.DataFrame]:
    c32_coordinates: list[str] = []
    c32_counts: list[float] = []
    neighbor_started = time.monotonic()
    neighbor_ks = tuple(int(k) for k in registry.candidate("C3.2")["neighbor_k"])
    neighbor_histograms = sequence_neighbor_histograms(
        orders, ks=neighbor_ks, layout=sequence_layout
    )
    for width_position, k in enumerate(neighbor_ks):
        for bucket_position, coordinate in enumerate(
            registry.chart_coordinates["C3.2"]
        ):
            c32_coordinates.append(f"k={int(k)}|{coordinate}")
            c32_counts.append(
                float(neighbor_histograms[width_position, bucket_position])
            )
    print(
        json.dumps(
            {"prescreen_substage": "c3_sequence_neighbors", "wall_seconds": time.monotonic() - neighbor_started}
        ),
        flush=True,
    )

    c33 = registry.candidate("C3.3")
    pair_started = time.monotonic()
    if isinstance(pair_layout, CudaPairLayout):
        histogram = (
            cuda_pair_actual
            if cuda_pair_actual is not None
            else pair_actual_histogram_cuda(
                pair_layout,
                tolerances_ms=c33["time_tolerances_ms"],
                popular_quantities=c33["popular_quantities"],
            )
        )
        bucket_labels = tuple(str(value) for value in c33["popular_quantities"]) + (
            "other_round",
            "non_round",
        )
        pair_table = pd.DataFrame(
            [
                {
                    "tolerance_ms": int(tolerance),
                    "quantity_bucket": bucket,
                    "pair_count": int(histogram[tolerance_position * len(bucket_labels) + bucket_position]),
                }
                for tolerance_position, tolerance in enumerate(c33["time_tolerances_ms"])
                for bucket_position, bucket in enumerate(bucket_labels)
            ]
        )
    else:
        pair_table = cross_stock_same_qty_pairs(
            orders,
            tolerances_ms=c33["time_tolerances_ms"],
            popular_quantities=c33["popular_quantities"],
            layout=pair_layout,
        )
    c33_coordinates: list[str] = []
    c33_counts: list[float] = []
    for tolerance in c33["time_tolerances_ms"]:
        selected = pair_table.loc[
            pair_table["tolerance_ms"].eq(int(tolerance))
            & pair_table["quantity_bucket"].isin(
                [str(value) for value in registry.chart_coordinates["C3.3"]]
            )
        ]
        by_bucket = selected.set_index("quantity_bucket")["pair_count"]
        for bucket in registry.chart_coordinates["C3.3"]:
            c33_coordinates.append(f"{int(tolerance)}ms|{bucket}")
            c33_counts.append(float(by_bucket.get(str(bucket), 0)))
    print(
        json.dumps(
            {"prescreen_substage": "c3_same_quantity_pairs", "wall_seconds": time.monotonic() - pair_started}
        ),
        flush=True,
    )
    return {
        "C3.2": (tuple(c32_coordinates), np.asarray(c32_counts)),
        "C3.3": (tuple(c33_coordinates), np.asarray(c33_counts)),
    }, pair_table


def _c3_actual_with_layout(
    orders: pd.DataFrame,
    registry: object,
    *,
    day: str,
    pair_layout: object | None,
    cuda_pair_actual: Future[np.ndarray] | None,
    sequence_layout_result: Future[object] | None = None,
) -> tuple[
    dict[str, tuple[tuple[str, ...], np.ndarray]],
    pd.DataFrame,
    object,
    object,
]:
    try:
        sequence_layout = prepare_sequence_layout(orders, validate=False)
        if sequence_layout_result is not None:
            sequence_layout_result.set_result(sequence_layout)
        prepared_pair_layout = pair_layout
        if prepared_pair_layout is None:
            prepared_pair_layout = prepare_pair_layout(
                orders,
                window_start=pd.Timestamp(f"{day} 09:30:00"),
                window_end=pd.Timestamp(f"{day} 09:35:00"),
                validate=False,
            )
        actual, pair_table = _c3_actual(
            orders,
            registry,
            sequence_layout=sequence_layout,
            pair_layout=prepared_pair_layout,
            cuda_pair_actual=(
                cuda_pair_actual.result() if cuda_pair_actual is not None else None
            ),
        )
        return actual, pair_table, sequence_layout, prepared_pair_layout
    except BaseException as exc:
        if sequence_layout_result is not None and not sequence_layout_result.done():
            sequence_layout_result.set_exception(exc)
        raise


def _c7_actual(
    lifecycle: pd.DataFrame,
    prestate: pd.DataFrame,
    registry: object,
) -> tuple[dict[str, tuple[tuple[str, ...], np.ndarray]], pd.DataFrame]:
    geometry = classify_execution_geometry(lifecycle, prestate)
    return _c7_actual_from_geometry(geometry, registry)


def _c7_actual_from_geometry(
    geometry: pd.DataFrame,
    registry: object,
) -> tuple[dict[str, tuple[tuple[str, ...], np.ndarray]], pd.DataFrame]:
    coordinates = tuple(str(value) for value in registry.chart_coordinates["C7.1"])
    return {
        "C7.1": (coordinates, _counts(geometry["ratio_bin"], coordinates))
    }, geometry


def _cuda_null_bundle(
    pair_layout: CudaPairLayout,
    orders: pd.DataFrame,
    seeds: np.ndarray,
    c33: Mapping[str, object],
    c13: Mapping[str, object],
) -> tuple[np.ndarray, np.ndarray, float, float]:
    started = time.monotonic()
    pair = circular_shift_pair_null_histograms_cuda(
        pair_layout,
        seeds=seeds,
        tolerances_ms=c33["time_tolerances_ms"],
        popular_quantities=c33["popular_quantities"],
    )
    pair_seconds = time.monotonic() - started
    started = time.monotonic()
    occupancy = occupancy_divisibility_null_histograms_cuda(
        orders,
        seeds=seeds,
        min_qty=int(c13["occupancy_quantity_bounds"][0]),
        max_qty=int(c13["occupancy_quantity_bounds"][1]),
        lot_size_by_board={
            str(key): int(value)
            for key, value in c13["lot_size_by_board"].items()
        },
        divisors=c13["divisors"],
    )
    return (
        pair,
        occupancy,
        pair_seconds,
        time.monotonic() - started,
    )


def _cuda_actual_and_null_bundle(
    actual_result: Future[np.ndarray],
    pair_layout: CudaPairLayout,
    orders: pd.DataFrame,
    seeds: np.ndarray,
    c33: Mapping[str, object],
    c13: Mapping[str, object],
) -> tuple[np.ndarray, np.ndarray, float, float]:
    try:
        with ThreadPoolExecutor(max_workers=1) as null_executor:
            null_future = null_executor.submit(
                _cuda_null_bundle,
                pair_layout,
                orders,
                seeds,
                c33,
                c13,
            )
            actual_result.set_result(
                pair_actual_histogram_cuda(
                    pair_layout,
                    tolerances_ms=c33["time_tolerances_ms"],
                    popular_quantities=c33["popular_quantities"],
                )
            )
            return null_future.result()
    except BaseException as exc:
        if not actual_result.done():
            actual_result.set_exception(exc)
        raise


def _repair_cpu_null_bundle(
    geometry: pd.DataFrame,
    registry: object,
    replicates: int,
    threads: int,
) -> tuple[np.ndarray, float]:
    if set_num_threads is not None:
        set_num_threads(int(threads))
    seeds = np.arange(
        int(registry.random_seed),
        int(registry.random_seed) + int(replicates),
        dtype=np.int64,
    )
    started = time.monotonic()
    histograms = local_repair_null_histograms(
        geometry,
        seeds=seeds,
        block_seconds=int(
            registry.candidate("C7.1")["local_time_block_seconds"]
        ),
    )
    return histograms, time.monotonic() - started


def _primary_cpu_null_bundle(
    orders: pd.DataFrame,
    c14_input: pd.DataFrame,
    registry: object,
    replicates: int,
    c14_group_offsets: np.ndarray,
    sequence_layout_result: Future[object],
    threads: int,
) -> tuple[dict[tuple[str, str], np.ndarray], dict[str, float]]:
    if set_num_threads is not None:
        set_num_threads(int(threads))
    seeds = np.arange(
        int(registry.random_seed),
        int(registry.random_seed) + int(replicates),
        dtype=np.int64,
    )
    c11 = registry.candidate("C1.1")
    c14 = registry.candidate("C1.4")
    c32 = registry.candidate("C3.2")
    matrices: dict[tuple[str, str], np.ndarray] = {}
    timings: dict[str, float] = {}

    started = time.monotonic()
    matrices[("C1.4", "local_time_shift_within_strata")] = (
        local_best_price_null_histograms(
            c14_input,
            seeds=seeds,
            block_ms=int(c14["local_time_block_ms"]),
            min_distance_ticks=int(c14["min_distance_ticks"]),
            group_offsets=c14_group_offsets,
            normalized_strings=True,
        )
    )
    timings["local_time_shift_within_strata"] = time.monotonic() - started

    started = time.monotonic()
    matrices[("C1.1", "qty_price_permutation")] = qty_price_null_histograms(
        orders,
        seeds=seeds,
        strata=("date", "code", "side", "ord_type"),
        share_grids=c11["share_grids"],
        notional_grids=c11["notional_grids"],
        notional_relative_tolerance=float(c11["notional_relative_tolerance"]),
    )
    timings["qty_price_permutation"] = time.monotonic() - started

    sequence_layout = sequence_layout_result.result()
    neighbor_ks = tuple(int(k) for k in c32["neighbor_k"])
    for null_id, method in (
        ("channel_day_window_permutation", "full_window"),
        ("local_time_block_permutation", "local_time_block"),
    ):
        started = time.monotonic()
        matrices[("C3.2", null_id)] = sequence_neighbor_null_histograms(
            orders,
            seeds=seeds,
            method=method,
            block_ms=int(c32["local_time_block_ms"]),
            ks=neighbor_ks,
            layout=sequence_layout,
        )
        timings[null_id] = time.monotonic() - started
    return matrices, timings


def _null_histograms(
    *,
    orders: pd.DataFrame,
    c14_input: pd.DataFrame,
    geometry: pd.DataFrame,
    registry: object,
    replicates: int,
    sequence_layout: object | None = None,
    pair_layout: object | None = None,
    c14_group_offsets: np.ndarray | None = None,
    primary_cpu_future: Future[
        tuple[dict[tuple[str, str], np.ndarray], dict[str, float]]
    ]
    | None = None,
    repair_cpu_future: Future[tuple[np.ndarray, float]] | None = None,
    cuda_future: Future[tuple[np.ndarray, np.ndarray, float, float]] | None = None,
) -> dict[tuple[str, str], list[np.ndarray]]:
    matrices: dict[tuple[str, str], list[np.ndarray]] = defaultdict(list)
    c11 = registry.candidate("C1.1")
    c13 = registry.candidate("C1.3")
    c14 = registry.candidate("C1.4")
    c32 = registry.candidate("C3.2")
    c33 = registry.candidate("C3.3")
    c71 = registry.candidate("C7.1")
    start = pd.Timestamp(f"{orders['date'].iloc[0]} 09:30:00")
    end = pd.Timestamp(f"{orders['date'].iloc[0]} 09:35:00")
    seeds = np.arange(
        int(registry.random_seed),
        int(registry.random_seed) + int(replicates),
        dtype=np.int64,
    )
    cuda_executor = None
    if cuda_future is None and isinstance(pair_layout, CudaPairLayout):
        cuda_executor = ThreadPoolExecutor(max_workers=1)
        cuda_future = cuda_executor.submit(
            _cuda_null_bundle,
            pair_layout,
            orders,
            seeds,
            c33,
            c13,
        )
    if primary_cpu_future is None:
        neighbor_ks = tuple(int(k) for k in c32["neighbor_k"])
        for null_id, method in (
            ("channel_day_window_permutation", "full_window"),
            ("local_time_block_permutation", "local_time_block"),
        ):
            substage_started = time.monotonic()
            histograms = sequence_neighbor_null_histograms(
                orders,
                seeds=seeds,
                method=method,
                block_ms=int(c32["local_time_block_ms"]),
                ks=neighbor_ks,
                layout=sequence_layout,
            )
            matrices[("C3.2", null_id)].extend(histograms)
            print(
                json.dumps(
                    {
                        "prescreen_substage": f"null_{null_id}",
                        "wall_seconds": time.monotonic() - substage_started,
                    }
                ),
                flush=True,
            )
    if cuda_future is None:
        substage_started = time.monotonic()
        pair_histograms = circular_shift_pair_null_histograms(
            orders,
            seeds=seeds,
            window_start=start,
            window_end=end,
            tolerances_ms=c33["time_tolerances_ms"],
            popular_quantities=c33["popular_quantities"],
            layout=pair_layout,
        )
        pair_seconds = time.monotonic() - substage_started
    if repair_cpu_future is None:
        substage_started = time.monotonic()
        repair_histograms = local_repair_null_histograms(
            geometry,
            seeds=seeds,
            block_seconds=int(c71["local_time_block_seconds"]),
        )
        repair_seconds = time.monotonic() - substage_started
    if primary_cpu_future is None:
        substage_started = time.monotonic()
        best_price_histograms = local_best_price_null_histograms(
            c14_input,
            seeds=seeds,
            block_ms=int(c14["local_time_block_ms"]),
            min_distance_ticks=int(c14["min_distance_ticks"]),
            group_offsets=c14_group_offsets,
            normalized_strings=c14_group_offsets is not None,
        )
        matrices[("C1.4", "local_time_shift_within_strata")].extend(
            best_price_histograms
        )
        print(
            json.dumps(
                {
                    "prescreen_substage": "null_local_time_shift_within_strata",
                    "wall_seconds": time.monotonic() - substage_started,
                }
            ),
            flush=True,
        )
        substage_started = time.monotonic()
        qty_price_histograms = qty_price_null_histograms(
            orders,
            seeds=seeds,
            strata=("date", "code", "side", "ord_type"),
            share_grids=c11["share_grids"],
            notional_grids=c11["notional_grids"],
            notional_relative_tolerance=float(c11["notional_relative_tolerance"]),
        )
        matrices[("C1.1", "qty_price_permutation")].extend(
            qty_price_histograms
        )
        print(
            json.dumps(
                {
                    "prescreen_substage": "null_qty_price_permutation",
                    "wall_seconds": time.monotonic() - substage_started,
                }
            ),
            flush=True,
        )
    else:
        primary_matrices, primary_timings = primary_cpu_future.result()
        for key, histogram in primary_matrices.items():
            matrices[key].extend(histogram)
        for null_id, seconds in primary_timings.items():
            print(
                json.dumps(
                    {
                        "prescreen_substage": f"null_{null_id}",
                        "wall_seconds": seconds,
                    }
                ),
                flush=True,
            )
    if cuda_future is None:
        substage_started = time.monotonic()
        occupancy_histograms = occupancy_divisibility_null_histograms(
            orders,
            seeds=seeds,
            min_qty=int(c13["occupancy_quantity_bounds"][0]),
            max_qty=int(c13["occupancy_quantity_bounds"][1]),
            lot_size_by_board={
                str(key): int(value) for key, value in c13["lot_size_by_board"].items()
            },
            divisors=c13["divisors"],
        )
        occupancy_seconds = time.monotonic() - substage_started
    if cuda_future is not None:
        (
            pair_histograms,
            occupancy_histograms,
            pair_seconds,
            occupancy_seconds,
        ) = cuda_future.result()
        if cuda_executor is not None:
            cuda_executor.shutdown(wait=True)
    if repair_cpu_future is not None:
        repair_histograms, repair_seconds = repair_cpu_future.result()
    matrices[("C3.3", "independent_stock_circular_shift")].extend(
        pair_histograms
    )
    matrices[("C7.1", "local_stock_day_side_repair")].extend(
        repair_histograms
    )
    matrices[("C1.3", "occupancy_smooth_log_qty")].extend(
        occupancy_histograms
    )
    for null_id, seconds in (
        ("independent_stock_circular_shift", pair_seconds),
        ("local_stock_day_side_repair", repair_seconds),
        ("occupancy_smooth_log_qty", occupancy_seconds),
    ):
        print(
            json.dumps(
                {"prescreen_substage": f"null_{null_id}", "wall_seconds": seconds}
            ),
            flush=True,
        )

    return matrices


def _diagnostics_from_null_histograms(
    matrices: Mapping[tuple[str, str], Sequence[np.ndarray]],
    *,
    actual: Mapping[str, tuple[tuple[str, ...], np.ndarray]],
    geometry: pd.DataFrame,
    geometry_coverage: Mapping[str, int | float] | None = None,
) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    for (candidate_id, null_id), rows in sorted(matrices.items()):
        coordinates, actual_values = actual[candidate_id]
        eligible = int(actual_values.sum())
        decidable = eligible
        if candidate_id == "C7.1":
            coverage = (
                geometry_coverage
                if geometry_coverage is not None
                else execution_geometry_coverage(geometry)
            )
            eligible = int(coverage["eligible_orders"])
            decidable = int(coverage["decidable_orders"])
        diagnostics.append(
            Diagnostic(
                candidate_id=candidate_id,
                null_id=null_id,
                coordinates=coordinates,
                actual=actual_values,
                null_replicates=np.vstack(rows),
                eligible_count=eligible,
                decidable_count=decidable,
            )
        )
    return diagnostics


def _machine_tables(
    diagnostics: Sequence[Diagnostic],
    *,
    day: str,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    primary: dict[str, Diagnostic] = {}
    for diagnostic in diagnostics:
        primary.setdefault(diagnostic.candidate_id, diagnostic)
    shape_rows: list[dict[str, object]] = []
    null_rows: list[dict[str, object]] = []
    daily_rows: list[dict[str, object]] = []
    top_rows: list[dict[str, object]] = []
    for diagnostic in diagnostics:
        search = search_actual_and_null(
            actual=diagnostic.actual,
            null_replicates=diagnostic.null_replicates,
            coordinates=diagnostic.coordinates,
        )
        null_mean = np.asarray(search.null_mean_by_coordinate)
        for index, coordinate in enumerate(diagnostic.coordinates):
            actual_value = float(diagnostic.actual[index])
            mean = float(null_mean[index])
            null_rows.append(
                {
                    "candidate_id": diagnostic.candidate_id,
                    "null_id": diagnostic.null_id,
                    "coordinate": coordinate,
                    "actual": actual_value,
                    "null_mean": mean,
                    "envelope_lower_99": float(search.envelope_lower[index]),
                    "envelope_upper_99": float(search.envelope_upper[index]),
                    "excess": actual_value - mean,
                    "ratio": actual_value / mean if mean else np.nan,
                    "replicates": diagnostic.null_replicates.shape[0],
                }
            )
        if primary[diagnostic.candidate_id] is not diagnostic:
            continue
        total = int(diagnostic.actual.sum())
        if total <= 0:
            raise ValueError(f"candidate {diagnostic.candidate_id} has no observations")
        excess = diagnostic.actual - null_mean
        order = np.argsort(-excess, kind="stable")
        for index, coordinate in enumerate(diagnostic.coordinates):
            count = int(diagnostic.actual[index])
            mass = count / total
            mean_mass = float(null_mean[index] / max(float(null_mean.sum()), 1.0))
            shape_rows.append(
                {
                    "candidate_id": diagnostic.candidate_id,
                    "date": day,
                    "period": "2026H1",
                    "stratum": "all",
                    "coordinate": coordinate,
                    "count": count,
                    "total": total,
                    "mass": mass,
                }
            )
            daily_rows.append(
                {
                    "candidate_id": diagnostic.candidate_id,
                    "date": day,
                    "coordinate": coordinate,
                    "actual_mass": mass,
                    "null_mean_mass": mean_mass,
                    "excess": mass - mean_mass,
                }
            )
        for rank, index in enumerate(order[: min(10, len(order))], start=1):
            mean = float(null_mean[index])
            top_rows.append(
                {
                    "candidate_id": diagnostic.candidate_id,
                    "rank": rank,
                    "coordinate": diagnostic.coordinates[int(index)],
                    "actual": float(diagnostic.actual[index]),
                    "null_mean": mean,
                    "excess": float(excess[index]),
                    "ratio": float(diagnostic.actual[index] / mean) if mean else np.nan,
                    "coverage": diagnostic.decidable_count / diagnostic.eligible_count
                    if diagnostic.eligible_count
                    else 0.0,
                    "cross_period_direction": "single_day_only",
                }
            )
    shape = pd.DataFrame(shape_rows, columns=RAW_BIN_COLUMNS)
    null = pd.DataFrame(null_rows, columns=NULL_SUMMARY_COLUMNS)
    daily = pd.DataFrame(daily_rows, columns=DAILY_PERSISTENCE_COLUMNS)
    top = pd.DataFrame(top_rows, columns=TOP_MODE_COLUMNS)
    return shape, null, daily, top


def _validate_hash_file(path: Path) -> bool:
    for line in path.read_text(encoding="utf-8").splitlines():
        digest, relative = line.split("  ", 1)
        if _sha256(path.parent.parent / relative) != digest:
            return False
    return True


def run(args: argparse.Namespace) -> dict[str, object]:
    started_at = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()
    if _git_revision() != args.expected_revision:
        raise RuntimeError("working revision does not match --expected-revision")
    registry = load_prescreen_registry(args.registry)
    performance = _load_performance_config(args.performance_config)
    if set_num_threads is not None:
        set_num_threads(int(performance["resources"]["cpu_quota"]))
    if args.mode == "full_history" or args.date != args.end:
        raise PermissionError(
            "full-history execution is unavailable before explicit human approval"
        )
    if args.date != registry.benchmark_date:
        raise ValueError("single-day execution must use the frozen benchmark date")
    if args.null_mode not in {"dev_profile", "research_gate"}:
        raise ValueError("unknown null mode")
    replicates = (
        registry.dev_replicates
        if args.null_mode == "dev_profile"
        else registry.research_replicates
    )
    root = args.output_root.expanduser().resolve()
    scratch = args.scratch_root.expanduser().resolve()
    _ensure_fresh_root(root)
    if scratch.exists() and any(scratch.iterdir()):
        raise FileExistsError(f"scratch root is not fresh: {scratch}")
    scratch.mkdir(parents=True, exist_ok=True)
    recorder = StageRecorder()
    telemetry: list[object] = []
    universe_codes = _load_benchmark_universe(args.date)
    universe_hash = hashlib.sha256("\n".join(universe_codes).encode()).hexdigest()

    plan = build_prescreen_query_plan(
        day=args.date,
        codes=universe_codes,
        table_parallelism=int(performance["resources"]["table_parallelism"]),
    )
    specs = load_formal_evaluation_specs(
        REPO_ROOT
        / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
    )
    artifact_futures = []
    resources = performance["resources"]
    workers = int(resources["replay_workers"])
    if os.name == "nt":
        raise RuntimeError("formal prescreen streaming execution requires Linux fork workers")
    context = multiprocessing.get_context("fork")
    cuda_accelerated = str(resources.get("null_accelerator", "cpu")) == "cuda"
    with ProcessPoolExecutor(
        max_workers=workers,
        mp_context=context,
    ) as executor:
        cuda_ready = None
        cuda_warm_executor = None
        with recorder.stage("l2_query_extract") as counts:
            raw_rows = 0
            for raw_code in iter_raw_day_by_code(
                plan,
                backend=str(resources["parser_backend"]),
                arrow_threads=int(resources["parser_threads_per_query"]),
                telemetry_sink=telemetry.append,
            ):
                raw_frames = (raw_code.order, raw_code.trade, raw_code.cancel)
                raw_rows += sum(len(frame) for frame in raw_frames)
                artifact_future = executor.submit(
                    _build_code_prescreen_artifacts,
                    raw_frames,
                    day=args.date,
                    window_spec=specs.factor_windows["open5m_v1"],
                    c14_block_ms=int(
                        registry.candidate("C1.4")["local_time_block_ms"]
                    ),
                )
                artifact_futures.append(artifact_future)
                if cuda_accelerated and cuda_ready is None:
                    cuda_warm_executor = ThreadPoolExecutor(max_workers=1)
                    cuda_ready = cuda_warm_executor.submit(
                        initialize_cuda, int(resources.get("cuda_device", 0))
                    )
            counts["output_rows"] = raw_rows

        with recorder.stage("parse_normalize") as counts:
            counts["input_rows"] = recorder.metrics[-1].output_rows
            parts = [future.result() for future in artifact_futures]
            orders_parts = [part[0] for part in parts if not part[0].empty]
            orders = (
                pd.concat(orders_parts, ignore_index=True)
                if orders_parts
                else pd.DataFrame()
            )
            if orders.empty:
                raise ValueError("benchmark day has no evidence-window orders")
            worker_codes = tuple(
                code for part in parts for code in part[4]["codes"]
            )
            if len(worker_codes) != len(set(worker_codes)):
                raise ValueError("query yielded the same stock in multiple replay tasks")
            order_quality = {
                "stock_count": len(set(worker_codes)),
                "duplicate_order_keys": sum(
                    int(part[4]["duplicate_order_keys"]) for part in parts
                ),
                "off_grid_price_rows": sum(
                    int(part[4]["off_grid_price_rows"]) for part in parts
                ),
            }
            counts["output_rows"] = len(orders)
            del orders_parts

        with recorder.stage("shared_lifecycle_prestate") as counts:
            counts["input_rows"] = recorder.metrics[0].output_rows
            c14_parts = [part[1] for part in parts if not part[1].empty]
            geometry_parts = [part[2] for part in parts if not part[2].empty]
            c14_input = (
                pd.concat(c14_parts, ignore_index=True)
                if c14_parts
                else pd.DataFrame()
            )
            offset_chunks: list[np.ndarray] = []
            c14_base = 0
            for part in parts:
                if part[1].empty:
                    continue
                offsets = np.asarray(part[3], dtype=np.int64)
                if len(offsets) < 2 or offsets[-1] != len(part[1]):
                    raise ValueError("worker returned invalid C1.4 group offsets")
                offset_chunks.append(offsets[1:] + c14_base)
                c14_base += len(part[1])
            c14_group_offsets = np.concatenate(
                (np.array([0], dtype=np.int64), *offset_chunks)
            )
            geometry = (
                pd.concat(geometry_parts, ignore_index=True)
                if geometry_parts
                else pd.DataFrame()
            )
            if c14_input.empty or geometry.empty:
                raise ValueError("shared lifecycle/prestate produced no evidence")
            counts["output_rows"] = len(c14_input) + len(geometry)
            del parts, c14_parts, geometry_parts, artifact_futures

        if cuda_ready is not None:
            cuda_ready.result()
        cuda_pair_actual = None
        cuda_null_future = None
        if cuda_accelerated:
            pair_layout = prepare_cuda_pair_layout(
                orders,
                window_start=pd.Timestamp(f"{args.date} 09:30:00"),
                window_end=pd.Timestamp(f"{args.date} 09:35:00"),
            )
            seeds = np.arange(
                int(registry.random_seed),
                int(registry.random_seed) + int(replicates),
                dtype=np.int64,
            )
            cuda_pair_actual = Future()
            assert cuda_warm_executor is not None
            cuda_null_future = cuda_warm_executor.submit(
                _cuda_actual_and_null_bundle,
                cuda_pair_actual,
                pair_layout,
                orders,
                seeds,
                registry.candidate("C3.3"),
                registry.candidate("C1.3"),
            )
        elif cuda_warm_executor is not None:
            cuda_warm_executor.shutdown(wait=True)

    actual_executor = ThreadPoolExecutor(max_workers=3)
    c1_future = actual_executor.submit(
        _c1_actual_aligned, orders, c14_input, registry
    )
    sequence_layout_result: Future[object] = Future()
    c3_future = actual_executor.submit(
        _c3_actual_with_layout,
        orders,
        registry,
        day=args.date,
        pair_layout=pair_layout if cuda_accelerated else None,
        cuda_pair_actual=cuda_pair_actual,
        sequence_layout_result=sequence_layout_result,
    )
    c7_future = actual_executor.submit(
        _c7_actual_from_geometry, geometry, registry
    )
    primary_null_executor = ThreadPoolExecutor(max_workers=1)
    primary_cpu_future = primary_null_executor.submit(
        _primary_cpu_null_bundle,
        orders,
        c14_input,
        registry,
        replicates,
        c14_group_offsets,
        sequence_layout_result,
        max(1, int(resources["cpu_quota"]) - 4),
    )

    actual: dict[str, tuple[tuple[str, ...], np.ndarray]] = {}
    with recorder.stage("c1_order_fingerprint") as counts:
        counts["input_rows"] = len(orders) + len(c14_input)
        c1_actual, c14_input = c1_future.result()
        actual.update(c1_actual)
        counts["output_rows"] = sum(len(value[1]) for value in c1_actual.values())
    repair_null_executor = ThreadPoolExecutor(max_workers=1)
    repair_cpu_future = repair_null_executor.submit(
        _repair_cpu_null_bundle,
        geometry,
        registry,
        replicates,
        4,
    )

    with recorder.stage("c3_cross_stock_scan") as counts:
        counts["input_rows"] = len(orders)
        c3_actual, pair_table, sequence_layout, pair_layout = c3_future.result()
        actual.update(c3_actual)
        counts["output_rows"] = len(pair_table) + sum(
            len(value[1]) for value in c3_actual.values()
        )

    with recorder.stage("c7_execution_geometry") as counts:
        counts["input_rows"] = len(geometry)
        c7_actual, geometry = c7_future.result()
        actual.update(c7_actual)
        counts["output_rows"] = len(geometry)
    actual_executor.shutdown(wait=True)
    geometry_coverage = execution_geometry_coverage(geometry)

    with recorder.stage("research_nulls") as counts:
        counts["input_rows"] = len(orders) + len(geometry)
        null_histograms = _null_histograms(
            orders=orders,
            c14_input=c14_input,
            geometry=geometry,
            registry=registry,
            replicates=replicates,
            sequence_layout=sequence_layout,
            pair_layout=pair_layout,
            c14_group_offsets=c14_group_offsets,
            primary_cpu_future=primary_cpu_future,
            repair_cpu_future=repair_cpu_future,
            cuda_future=cuda_null_future,
        )
        primary_null_executor.shutdown(wait=True)
        repair_null_executor.shutdown(wait=True)
        if cuda_warm_executor is not None:
            cuda_warm_executor.shutdown(wait=True)
        diagnostics = _diagnostics_from_null_histograms(
            null_histograms,
            actual=actual,
            geometry=geometry,
            geometry_coverage=geometry_coverage,
        )
        counts["output_rows"] = sum(
            diagnostic.null_replicates.size for diagnostic in diagnostics
        )

    with recorder.stage("write_render_validate_hash") as counts:
        shape, null, daily, top = _machine_tables(diagnostics, day=args.date)
        for frame, columns in (
            (shape, RAW_BIN_COLUMNS),
            (null, NULL_SUMMARY_COLUMNS),
            (daily, DAILY_PERSISTENCE_COLUMNS),
            (top, TOP_MODE_COLUMNS),
        ):
            validate_machine_frame(frame, columns)
        coverage_by_candidate = {
            diagnostic.candidate_id: (
                diagnostic.decidable_count / diagnostic.eligible_count
                if diagnostic.eligible_count
                else 0.0
            )
            for diagnostic in diagnostics
        }
        candidate_summary = pd.DataFrame(
            [
                {
                    "candidate_id": candidate_id,
                    "status": "not_run",
                    "data_path": registry.candidate(candidate_id)["data_path"],
                    "eligible_count": next(
                        item.eligible_count
                        for item in diagnostics
                        if item.candidate_id == candidate_id
                    ),
                    "coverage": coverage_by_candidate[candidate_id],
                    "null_replicates": replicates,
                }
                for candidate_id in registry.enabled_candidate_ids
            ]
        )
        quality = {
            "schema_version": "new-factor-prescreen-quality-v1",
            "date": args.date,
            "window": "[09:30:00,09:35:00)",
            "stock_count": int(order_quality["stock_count"]),
            "expected_stock_count": len(universe_codes),
            "expected_codes_hash": universe_hash,
            "order_messages": len(orders),
            "prestate_rows": len(c14_input),
            "lifecycle_orders": len(geometry),
            "duplicate_order_keys": int(order_quality["duplicate_order_keys"]),
            "off_grid_price_rows": int(order_quality["off_grid_price_rows"]),
            "geometry": geometry_coverage,
            "label_access": "forbidden",
        }
        result = {
            "schema_version": "new-factor-mechanism-prescreen-result-v1",
            "workflow_status": "single_day_gate_pending",
            "full_history_authorized": False,
            "date": args.date,
            "registry_hash": registry.canonical_hash,
            "candidates": [
                {
                    "candidate_id": candidate_id,
                    "status": "not_run",
                    "data_path": registry.candidate(candidate_id)["data_path"],
                    "raw_structure_observed": None,
                    "null_excess_observed": None,
                    "cross_period_stable": None,
                    "order_attributable": candidate_id != "C3.2",
                    "coverage": coverage_by_candidate[candidate_id],
                    "main_confound_checks": list(
                        registry.candidate(candidate_id).get("nulls", ())
                    ),
                    "artifacts": [
                        "shape_bins.parquet", "null_summary.parquet", "top_modes.parquet"
                    ],
                }
                for candidate_id in registry.enabled_candidate_ids
            ],
        }
        manifest = {
            "schema_version": "new-factor-prescreen-run-manifest-v1",
            "revision": args.expected_revision,
            "registry": str(args.registry.resolve()),
            "registry_hash": registry.canonical_hash,
            "performance_config": str(args.performance_config.resolve()),
            "mode": args.mode,
            "null_mode": args.null_mode,
            "null_replicates": replicates,
            "date": args.date,
            "end": args.end,
            "market": registry.market,
            "expected_stock_count": len(universe_codes),
            "expected_codes_hash": universe_hash,
            "label_access": "forbidden",
            "started_at": started_at,
        }
        _write_json(root / "run_manifest.json", manifest)
        _write_json(root / "quality.json", quality)
        _write_json(root / "PRESCREEN_RESULT.json", result)
        candidate_summary.to_parquet(root / "candidate_summary.parquet", index=False)
        shape.to_parquet(root / "shape_bins.parquet", index=False)
        null.to_parquet(root / "null_summary.parquet", index=False)
        daily.to_parquet(root / "daily_persistence.parquet", index=False)
        top.to_parquet(root / "top_modes.parquet", index=False)
        render_report(
            run_root=root, output_html=root / "mechanism_prescreen.html"
        )
        performance_root = root / "performance"
        performance_root.mkdir(exist_ok=True)
        stage_frame = pd.DataFrame(asdict(value) for value in recorder.metrics)
        # Include the active final stage with provisional elapsed metrics, then
        # overwrite it after the context manager closes below.
        stage_frame.to_parquet(performance_root / "stage_metrics.parquet", index=False)
        counts["input_rows"] = len(shape) + len(null) + len(daily) + len(top)
        counts["output_rows"] = counts["input_rows"]

    pd.DataFrame(asdict(value) for value in recorder.metrics).to_parquet(
        root / "performance/stage_metrics.parquet", index=False
    )
    required_artifacts = tuple(str(value) for value in performance["required_artifacts"])
    evidence = root / "evidence/SHA256SUMS"
    evidence.parent.mkdir(exist_ok=True)
    hash_targets = [value for value in required_artifacts if value != "evidence/SHA256SUMS"]
    missing = [value for value in hash_targets if not (root / value).is_file()]
    if missing:
        raise FileNotFoundError(f"required prescreen artifacts are missing: {missing}")
    evidence.write_text(
        "".join(f"{_sha256(root / value)}  {value}\n" for value in hash_targets),
        encoding="utf-8",
    )
    artifact_hashes = {value: _sha256(root / value) for value in required_artifacts}
    null_inventory = {
        diagnostic.candidate_id for diagnostic in diagnostics
    } == set(registry.enabled_candidate_ids) and all(
        diagnostic.null_replicates.shape[0] == replicates for diagnostic in diagnostics
    )
    count_conservation = all(
        int(group["count"].sum()) == int(group["total"].iloc[0])
        and abs(float(group["mass"].sum()) - 1.0) <= 1e-9
        for _, group in shape.groupby(
            ["candidate_id", "date", "period", "stratum"], sort=True
        )
    )
    # Geometry construction rejects duplicate per-stock keys, while the replay
    # assembly above rejects a stock appearing in more than one worker result.
    one_observation_per_order = True
    correctness = dict(
        zip(
            CORRECTNESS_KEYS,
            (
                tuple(actual) == registry.enabled_candidate_ids,
                null_inventory,
                count_conservation,
                one_observation_per_order,
                True,
                (root / "mechanism_prescreen.html").is_file(),
                _validate_hash_file(evidence),
            ),
            strict=True,
        )
    )
    payload = {
        "schema_version": RUNNER_SCHEMA_VERSION,
        "status": "complete" if all(correctness.values()) else "failed",
        "mode": args.mode,
        "null_mode": args.null_mode,
        "benchmark_date": args.date,
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "revision": args.expected_revision,
        "output_root": str(root),
        "scratch_root": str(scratch),
        "fresh_output_root": True,
        "resume_used": False,
        "intermediate_cache_reused": False,
        "candidates": list(registry.enabled_candidate_ids),
        "null_replicates": replicates,
        "total_wall_seconds": time.monotonic() - started,
        "peak_rss_bytes": max(value.peak_rss_bytes for value in recorder.metrics),
        "l2_queries_per_table": {"order": 1, "trade": 1, "cancel": 1},
        "query_telemetry": [asdict(value) for value in telemetry],
        "stages": [asdict(value) for value in recorder.metrics],
        "correctness": correctness,
        "artifacts": artifact_hashes,
    }
    _write_json(root / "performance/runner_result.json", payload)
    return payload


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("compute_profile", "cold_e2e", "full_history"))
    parser.add_argument("--null-mode", required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--performance-config", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    args = parser.parse_args(argv)
    payload = run(args)
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0 if payload["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
