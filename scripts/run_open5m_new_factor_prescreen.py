#!/usr/bin/env python3
"""Run the frozen P0 label-free mechanism prescreen for one trading day."""

from __future__ import annotations

import argparse
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager
import ctypes
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import gc
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Iterator, Mapping, Sequence
from uuid import uuid4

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
    cross_stock_same_qty_pairs,
    prepare_pair_layout,
    prepare_sequence_layout,
    sequence_neighbor_histograms,
)
from algobench.config import load_config  # noqa: E402
from algobench.event_prestate import build_event_prestate  # noqa: E402
from algobench.event_windows import (  # noqa: E402
    CanonicalEventBlock,
    CanonicalEventArrays,
    split_event_windows,
)
from algobench.execution_geometry_prescreen import (  # noqa: E402
    classify_execution_geometry,
    classify_execution_geometry_events,
    execution_geometry_coverage,
)
from algobench.formal_evaluation_specs import (  # noqa: E402
    load_formal_evaluation_specs,
)
from algobench.formal_reference import load_formal_universe  # noqa: E402
from algobench.formal_reference import load_formal_dates  # noqa: E402
from algobench.new_factor_prescreen import (  # noqa: E402
    ACTUAL_SUMMARY_COLUMNS,
    DAILY_PERSISTENCE_COLUMNS,
    RAW_BIN_COLUMNS,
    TOP_MODE_COLUMNS,
    divisibility_spectrum,
    far_price_last_digit_histogram,
    grid_cell_histogram,
    validate_machine_frame,
)
from algobench.new_factor_prescreen_registry import (  # noqa: E402
    load_prescreen_registry,
)
from algobench.new_factor_prescreen_history import (  # noqa: E402
    build_day_identity,
    commit_day_shard,
    load_full_history_config,
    period_for_date,
    reduce_daily_shards,
    validate_history_dates,
    verify_sha256sums,
)
from algobench.paths import rqdata_batch_manifest_path  # noqa: E402
from algobench.prescreen_cuda import (  # noqa: E402
    CudaPairLayout,
    initialize_cuda,
    pair_actual_histogram_cuda,
    prepare_cuda_pair_layout,
)
from render_open5m_new_factor_prescreen_report import render_report  # noqa: E402
from snapshot.events import build_event_stream  # noqa: E402
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code  # noqa: E402


RUNNER_SCHEMA_VERSION = "new-factor-prescreen-actual-only-runner-v1"
FULL_HISTORY_RUNNER_SCHEMA_VERSION = (
    "new-factor-prescreen-actual-only-full-history-runner-v1"
)
STAGE_IDS = (
    "l2_query_extract",
    "parse_normalize",
    "shared_lifecycle_prestate",
    "c1_order_fingerprint",
    "c3_cross_stock_scan",
    "c7_execution_geometry",
    "write_render_validate_hash",
)
CORRECTNESS_KEYS = (
    "candidate_inventory",
    "actual_inventory",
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


def _process_pool_context_name(mode: str, *, platform_name: str = os.name) -> str:
    if platform_name == "nt":
        raise RuntimeError("formal prescreen streaming execution requires Linux workers")
    return "forkserver" if mode == "full_history_day" else "fork"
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


@contextmanager
def _overlap_process_pool_cleanup(
    *,
    workers: int,
    context: multiprocessing.context.BaseContext,
    wait_on_success: bool = False,
) -> Iterator[ProcessPoolExecutor]:
    executor = ProcessPoolExecutor(max_workers=workers, mp_context=context)
    try:
        yield executor
    except BaseException:
        executor.shutdown(wait=True, cancel_futures=True)
        raise
    else:
        executor.shutdown(wait=wait_on_success)


@dataclass(frozen=True)
class ActualDiagnostic:
    candidate_id: str
    coordinates: tuple[str, ...]
    actual: np.ndarray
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
    frame = (
        raw_orders[0]
        if len(raw_orders) == 1
        else pd.concat(raw_orders, ignore_index=True)
    )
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
    side_values = side.to_numpy(dtype=object, copy=False)
    side_code = np.zeros(len(side), dtype=np.int8)
    side_code[side_values == "B"] = 1
    side_code[side_values == "S"] = -1
    order_type_values = order_type.to_numpy(dtype=object, copy=False)
    order_type_code = np.full(len(order_type), -1, dtype=np.int8)
    order_type_code[order_type_values == "L"] = 0
    order_type_code[order_type_values == "M"] = 1
    order_type_code[order_type_values == "U"] = 2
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
            "_side_code": side_code,
            "_ord_type_code": order_type_code,
        }
    )
    return result


def _load_performance_config(path: Path) -> dict[str, object]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError("performance config must be a mapping")
    if tuple(raw.get("required_stage_ids", ())) != STAGE_IDS:
        raise ValueError("performance stage inventory is not frozen")
    if (
        raw.get("analysis_mode") != "actual_only"
        or int(raw.get("randomization_replicates", -1)) != 0
    ):
        raise ValueError("performance analysis must disable randomization")
    return dict(raw)


def build_prescreen_query_plan(
    *,
    day: str,
    codes: Sequence[str],
    table_parallelism: int,
    stream_query_shards_by_table: Mapping[str, int] | None = None,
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
        stream_query_shards_by_table=stream_query_shards_by_table,
    )


def _load_day_universe(day: str) -> tuple[str, ...]:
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
    events = build_event_stream(*raw_frames)
    if events.empty:
        return pd.DataFrame(), pd.DataFrame()
    for _, channel_events in events.groupby(
        "channel_no", sort=False, observed=True
    ):
        canonical = _canonical_prescreen_channel_block(
            channel_events.reset_index(drop=True),
            window_spec=window_spec,
        )
        windows = split_event_windows(
            canonical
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


def _canonical_prescreen_channel_block(
    events: pd.DataFrame,
    *,
    window_spec: object,
) -> CanonicalEventBlock:
    """Create the frozen Open5m block without re-standardizing typed rows."""

    if events.empty:
        raise ValueError("prescreen channel block must not be empty")
    start_time = getattr(window_spec, "evidence_start", None)
    end_time = getattr(window_spec, "evidence_end_exclusive", None)
    if (
        start_time is None
        or end_time is None
        or start_time.isoformat() != "09:30:00"
        or end_time.isoformat() != "09:35:00"
    ):
        raise ValueError("prescreen channel block requires the frozen Open5m window")
    frame = events.rename(
        columns={"evtype": "etype", "price_i": "price_tick"}
    ).copy()
    channels = frame["channel_no"].to_numpy(dtype=np.int64, copy=False)
    if np.any(channels != channels[0]):
        raise ValueError("prescreen channel block requires one channel")
    sequences = frame["seq"].to_numpy(dtype=np.int64, copy=False)
    if len(sequences) > 1 and np.any(sequences[1:] < sequences[:-1]):
        raise ValueError("prescreen channel rows must be ordered by seq")
    codes = frame["code"].astype("string")
    if codes.isna().any() or codes.nunique(dropna=False) != 1:
        raise ValueError("prescreen channel block requires one stock")
    code = str(codes.iloc[0]).strip()
    if len(code) != 6 or not code.isdigit():
        raise ValueError("prescreen channel block requires a six-digit code")
    frame["code"] = code
    frame["side"] = frame["side"].fillna("").astype("string").str.upper()
    frame["ord_type"] = (
        frame["ord_type"].fillna("").astype("string").str.upper().str[:1]
    )
    frame["vendor_aggressor_side_raw"] = pd.Series(
        pd.NA, index=frame.index, dtype="object"
    )
    frame["vendor_cancel_side_raw"] = pd.Series(
        pd.NA, index=frame.index, dtype="object"
    )
    timestamps = frame["ts"]
    if not pd.api.types.is_datetime64_any_dtype(timestamps.dtype):
        timestamps = pd.to_datetime(timestamps, errors="raise")
        frame["ts"] = timestamps
    timestamp_values = timestamps.to_numpy(dtype="datetime64[ns]", copy=False)
    if np.isnat(timestamp_values).any():
        raise ValueError("prescreen channel block contains invalid timestamps")
    day = pd.Timestamp(timestamp_values[0]).normalize()
    day_start = day.to_datetime64()
    day_end = (day + pd.Timedelta(days=1)).to_datetime64()
    if np.any(timestamp_values < day_start) or np.any(timestamp_values >= day_end):
        raise ValueError("prescreen channel block requires one stock-day")
    start = (day + pd.Timedelta(hours=9, minutes=30)).to_datetime64()
    end = (day + pd.Timedelta(hours=9, minutes=35)).to_datetime64()
    context = np.flatnonzero(timestamp_values < start).astype(np.int64, copy=False)
    evidence = np.flatnonzero(
        (timestamp_values >= start) & (timestamp_values < end)
    ).astype(np.int64, copy=False)
    future = np.flatnonzero(timestamp_values >= end).astype(np.int64, copy=False)
    phase = pd.Series(pd.NA, index=frame.index, dtype="object")
    phase.iloc[evidence] = "cont"
    frame["phase"] = phase
    frame["event_pos"] = np.arange(len(frame), dtype=np.int64)
    frame["formal_view"] = "future_forbidden"
    frame.loc[context, "formal_view"] = "context"
    frame.loc[evidence, "formal_view"] = "evidence"
    event_type = frame["etype"].to_numpy(dtype=object, copy=False)
    kind = np.full(len(frame), -1, dtype=np.int8)
    kind[event_type == "order"] = 0
    kind[event_type == "trade"] = 1
    kind[event_type == "cancel"] = 2
    if np.any(kind < 0):
        raise ValueError("prescreen channel block contains an unknown event type")
    side_text = frame["side"].to_numpy(dtype=object, copy=False)
    side_code = np.zeros(len(frame), dtype=np.int8)
    side_code[side_text == "B"] = 1
    side_code[side_text == "S"] = -1
    if np.any((kind == 0) & (side_code == 0)):
        raise ValueError("prescreen order contains an unknown side")
    order_type_text = frame["ord_type"].to_numpy(dtype=object, copy=False)
    order_type_code = np.zeros(len(frame), dtype=np.int8)
    order_type_code[order_type_text == "M"] = 1
    order_type_code[order_type_text == "U"] = 2
    if np.any(
        (kind == 0)
        & (order_type_text != "L")
        & (order_type_text != "M")
        & (order_type_text != "U")
    ):
        raise ValueError("prescreen order contains an unknown order type")
    evidence_mask = np.zeros(len(frame), dtype=np.bool_)
    evidence_mask[evidence] = True
    event_arrays = CanonicalEventArrays(
        kind=kind,
        evidence=evidence_mask,
        seq=frame["seq"].to_numpy(dtype=np.int64, copy=False),
        event_pos=frame["event_pos"].to_numpy(dtype=np.int64, copy=False),
        ts_ns=timestamp_values.astype(np.int64, copy=False),
        qty=frame["qty"].to_numpy(dtype=np.int64, copy=False),
        price_tick=frame["price_tick"].to_numpy(dtype=np.int64, copy=False),
        order_id=frame["order_id"].to_numpy(dtype=np.int64, copy=False),
        bid_id=frame["bid_id"].to_numpy(dtype=np.int64, copy=False),
        ask_id=frame["ask_id"].to_numpy(dtype=np.int64, copy=False),
        side=side_code,
        ord_type=order_type_code,
    )
    return CanonicalEventBlock(
        frame=frame,
        context_positions=context,
        evidence_positions=evidence,
        future_positions=future,
        window_spec=window_spec,
        event_arrays=event_arrays,
    )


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
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[str, object]]:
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
            "_side_code",
            "_ord_type_code",
        ],
    ]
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
    return normalized_orders, c14_input, geometry, quality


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
    c11_started = time.monotonic()
    c11_counts = grid_cell_histogram(
        orders,
        share_grids=c11["share_grids"],
        notional_grids=c11["notional_grids"],
        notional_relative_tolerance=float(c11["notional_relative_tolerance"]),
    )
    print(
        json.dumps(
            {
                "prescreen_substage": "c1_grid_cells",
                "wall_seconds": time.monotonic() - c11_started,
            }
        ),
        flush=True,
    )
    c11_coordinates = tuple(str(value) for value in registry.chart_coordinates["C1.1"])

    c13 = registry.candidate("C1.3")
    c13_started = time.monotonic()
    spectrum = divisibility_spectrum(orders["qty"], divisors=c13["divisors"])
    print(
        json.dumps(
            {
                "prescreen_substage": "c1_divisibility",
                "wall_seconds": time.monotonic() - c13_started,
            }
        ),
        flush=True,
    )
    c13_coordinates = tuple(str(value) for value in spectrum["divisor"])

    c14_started = time.monotonic()
    c14_counts = far_price_last_digit_histogram(
        c14_input,
        min_distance_ticks=int(registry.candidate("C1.4")["min_distance_ticks"]),
        normalized_strings=True,
    )
    print(
        json.dumps(
            {
                "prescreen_substage": "c1_far_price_digit",
                "wall_seconds": time.monotonic() - c14_started,
            }
        ),
        flush=True,
    )
    c14_coordinates = tuple(str(value) for value in range(10))
    actual = {
        "C1.1": (c11_coordinates, c11_counts.astype(float)),
        "C1.3": (c13_coordinates, spectrum["count"].to_numpy(dtype=float)),
        "C1.4": (c14_coordinates, c14_counts.astype(float)),
    }
    return actual, c14_input


def _warm_c1_kernels(registry: object) -> None:
    c11 = registry.candidate("C1.1")
    grid_cell_histogram(
        pd.DataFrame(
            {
                "qty": np.asarray([100.0], dtype=np.float64),
                "price": np.asarray([10.0], dtype=np.float64),
            }
        ),
        share_grids=c11["share_grids"],
        notional_grids=c11["notional_grids"],
        notional_relative_tolerance=float(c11["notional_relative_tolerance"]),
    )
    c13 = registry.candidate("C1.3")
    divisibility_spectrum(
        np.asarray([100], dtype=np.int64), divisors=c13["divisors"]
    )
    far_price_last_digit_histogram(
        pd.DataFrame(
            {
                "side": ["B"],
                "ord_type": ["L"],
                "price_tick": np.asarray([100], dtype=np.int64),
                "same_side_best_tick_pre": np.asarray([104.0]),
                "prestate_observable": np.asarray([True]),
                "_side_code": np.asarray([1], dtype=np.int8),
                "_ord_type_code": np.asarray([0], dtype=np.int8),
            }
        ),
        min_distance_ticks=int(registry.candidate("C1.4")["min_distance_ticks"]),
        normalized_strings=True,
    )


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
    sequence_layout: object | Future[object] | None = None,
) -> tuple[
    dict[str, tuple[tuple[str, ...], np.ndarray]],
    pd.DataFrame,
    object,
    object,
]:
    if isinstance(sequence_layout, Future):
        sequence_layout = sequence_layout.result()
    elif sequence_layout is None:
        sequence_layout = prepare_sequence_layout(orders, validate=False)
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


def _actual_diagnostics(
    actual: Mapping[str, tuple[tuple[str, ...], np.ndarray]],
    *,
    geometry: pd.DataFrame,
    geometry_coverage: Mapping[str, int | float] | None = None,
) -> list[ActualDiagnostic]:
    diagnostics: list[ActualDiagnostic] = []
    for candidate_id, (coordinates, actual_values) in actual.items():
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
            ActualDiagnostic(
                candidate_id=candidate_id,
                coordinates=coordinates,
                actual=actual_values,
                eligible_count=eligible,
                decidable_count=decidable,
            )
        )
    return diagnostics


def _machine_tables(
    diagnostics: Sequence[ActualDiagnostic],
    *,
    day: str,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    shape_rows: list[dict[str, object]] = []
    actual_rows: list[dict[str, object]] = []
    daily_rows: list[dict[str, object]] = []
    top_rows: list[dict[str, object]] = []
    for diagnostic in diagnostics:
        total = int(diagnostic.actual.sum())
        if total <= 0:
            raise ValueError(f"candidate {diagnostic.candidate_id} has no observations")
        order = np.argsort(-diagnostic.actual, kind="stable")
        ranks = np.empty(len(order), dtype=np.int64)
        ranks[order] = np.arange(1, len(order) + 1, dtype=np.int64)
        for index, coordinate in enumerate(diagnostic.coordinates):
            count = int(diagnostic.actual[index])
            mass = count / total
            shape_rows.append(
                {
                    "candidate_id": diagnostic.candidate_id,
                    "date": day,
                    "period": period_for_date(day),
                    "stratum": "all",
                    "coordinate": coordinate,
                    "count": count,
                    "total": total,
                    "mass": mass,
                }
            )
            actual_rows.append(
                {
                    "candidate_id": diagnostic.candidate_id,
                    "coordinate": coordinate,
                    "actual": count,
                    "actual_mass": mass,
                    "rank": int(ranks[index]),
                }
            )
            daily_rows.append(
                {
                    "candidate_id": diagnostic.candidate_id,
                    "date": day,
                    "coordinate": coordinate,
                    "actual_mass": mass,
                }
            )
        for rank, index in enumerate(order[: min(10, len(order))], start=1):
            top_rows.append(
                {
                    "candidate_id": diagnostic.candidate_id,
                    "rank": rank,
                    "coordinate": diagnostic.coordinates[int(index)],
                    "actual": int(diagnostic.actual[index]),
                    "actual_mass": float(diagnostic.actual[index] / total),
                    "coverage": diagnostic.decidable_count / diagnostic.eligible_count
                    if diagnostic.eligible_count
                    else 0.0,
                    "cross_period_direction": "single_day_only",
                }
            )
    shape = pd.DataFrame(shape_rows, columns=RAW_BIN_COLUMNS)
    actual_summary = pd.DataFrame(actual_rows, columns=ACTUAL_SUMMARY_COLUMNS)
    daily = pd.DataFrame(daily_rows, columns=DAILY_PERSISTENCE_COLUMNS)
    top = pd.DataFrame(top_rows, columns=TOP_MODE_COLUMNS)
    return shape, actual_summary, daily, top


def _validate_hash_file(path: Path) -> bool:
    for line in path.read_text(encoding="utf-8").splitlines():
        digest, relative = line.split("  ", 1)
        if _sha256(path.parent.parent / relative) != digest:
            return False
    return True


def _run_single_day(
    args: argparse.Namespace,
    *,
    registry: object | None = None,
    performance: Mapping[str, object] | None = None,
    universe_codes: Sequence[str] | None = None,
) -> dict[str, object]:
    started_at = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()
    if _git_revision() != args.expected_revision:
        raise RuntimeError("working revision does not match --expected-revision")
    registry = registry or load_prescreen_registry(args.registry)
    performance = performance or _load_performance_config(args.performance_config)
    if set_num_threads is not None:
        set_num_threads(int(performance["resources"]["cpu_quota"]))
    if args.analysis_mode != "actual_only":
        raise ValueError("prescreen requires actual_only analysis")
    if registry.analysis_mode != args.analysis_mode:
        raise ValueError("registry and runtime analysis modes do not match")
    root = args.output_root.expanduser().resolve()
    scratch = args.scratch_root.expanduser().resolve()
    _ensure_fresh_root(root)
    if scratch.exists() and any(scratch.iterdir()):
        raise FileExistsError(f"scratch root is not fresh: {scratch}")
    scratch.mkdir(parents=True, exist_ok=True)
    recorder = StageRecorder()
    telemetry: list[object] = []
    universe_codes = tuple(universe_codes or _load_day_universe(args.date))
    universe_hash = hashlib.sha256("\n".join(universe_codes).encode()).hexdigest()

    plan = build_prescreen_query_plan(
        day=args.date,
        codes=universe_codes,
        table_parallelism=int(performance["resources"]["table_parallelism"]),
        stream_query_shards_by_table={
            str(table): int(shards)
            for table, shards in dict(
                performance["resources"].get(
                    "stream_query_shards_by_table", {}
                )
            ).items()
        },
    )
    specs = load_formal_evaluation_specs(
        REPO_ROOT
        / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
    )
    artifact_futures = []
    sequence_layout_executor = None
    sequence_layout_future = None
    resources = performance["resources"]
    workers = int(resources["replay_workers"])
    context = multiprocessing.get_context(_process_pool_context_name(args.mode))
    cuda_accelerated = str(resources.get("pair_accelerator", "cpu")) == "cuda"
    with _overlap_process_pool_cleanup(
        workers=workers,
        context=context,
        wait_on_success=args.mode == "full_history_day",
    ) as executor:
        cuda_ready = None
        cuda_warm_executor = None
        c1_warm_executor = None
        c1_warm_future = None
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
                )
                artifact_futures.append(artifact_future)
                if c1_warm_future is None:
                    c1_warm_executor = ThreadPoolExecutor(max_workers=1)
                    c1_warm_future = c1_warm_executor.submit(
                        _warm_c1_kernels, registry
                    )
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
                code for part in parts for code in part[3]["codes"]
            )
            if len(worker_codes) != len(set(worker_codes)):
                raise ValueError("query yielded the same stock in multiple replay tasks")
            order_quality = {
                "stock_count": len(set(worker_codes)),
                "duplicate_order_keys": sum(
                    int(part[3]["duplicate_order_keys"]) for part in parts
                ),
                "off_grid_price_rows": sum(
                    int(part[3]["off_grid_price_rows"]) for part in parts
                ),
            }
            counts["output_rows"] = len(orders)
            del orders_parts
            sequence_layout_executor = ThreadPoolExecutor(max_workers=1)
            sequence_layout_future = sequence_layout_executor.submit(
                prepare_sequence_layout, orders, validate=False
            )

        with recorder.stage("shared_lifecycle_prestate") as counts:
            counts["input_rows"] = recorder.metrics[0].output_rows
            c14_parts = [part[1] for part in parts if not part[1].empty]
            geometry_parts = [part[2] for part in parts if not part[2].empty]
            c14_input = (
                pd.concat(c14_parts, ignore_index=True)
                if c14_parts
                else pd.DataFrame()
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
        if cuda_accelerated:
            pair_layout = prepare_cuda_pair_layout(
                orders,
                window_start=pd.Timestamp(f"{args.date} 09:30:00"),
                window_end=pd.Timestamp(f"{args.date} 09:35:00"),
            )
            assert cuda_warm_executor is not None
            c33 = registry.candidate("C3.3")
            cuda_pair_actual = cuda_warm_executor.submit(
                pair_actual_histogram_cuda,
                pair_layout,
                tolerances_ms=c33["time_tolerances_ms"],
                popular_quantities=c33["popular_quantities"],
            )
        elif cuda_warm_executor is not None:
            cuda_warm_executor.shutdown(wait=True)

    if c1_warm_future is None or c1_warm_executor is None:
        raise RuntimeError("C1 kernels were not initialized")
    c1_warm_future.result()
    c1_warm_executor.shutdown(wait=True)

    actual_executor = ThreadPoolExecutor(max_workers=3)
    c1_future = actual_executor.submit(
        _c1_actual_aligned, orders, c14_input, registry
    )
    c3_future = actual_executor.submit(
        _c3_actual_with_layout,
        orders,
        registry,
        day=args.date,
        pair_layout=pair_layout if cuda_accelerated else None,
        cuda_pair_actual=cuda_pair_actual,
        sequence_layout=sequence_layout_future,
    )
    c7_future = actual_executor.submit(
        _c7_actual_from_geometry, geometry, registry
    )
    actual: dict[str, tuple[tuple[str, ...], np.ndarray]] = {}
    with recorder.stage("c1_order_fingerprint") as counts:
        counts["input_rows"] = len(orders) + len(c14_input)
        c1_actual, c14_input = c1_future.result()
        actual.update(c1_actual)
        counts["output_rows"] = sum(len(value[1]) for value in c1_actual.values())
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
    if sequence_layout_executor is not None:
        sequence_layout_executor.shutdown(wait=True)
    if cuda_warm_executor is not None:
        cuda_warm_executor.shutdown(wait=True)
    geometry_coverage = execution_geometry_coverage(geometry)
    diagnostics = _actual_diagnostics(
        actual,
        geometry=geometry,
        geometry_coverage=geometry_coverage,
    )

    with recorder.stage("write_render_validate_hash") as counts:
        shape, actual_summary, daily, top = _machine_tables(
            diagnostics, day=args.date
        )
        for frame, columns in (
            (shape, RAW_BIN_COLUMNS),
            (actual_summary, ACTUAL_SUMMARY_COLUMNS),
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
                    "analysis_mode": "actual_only",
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
            "schema_version": "new-factor-mechanism-prescreen-actual-only-result-v1",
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
                    "cross_period_stable": None,
                    "order_attributable": candidate_id != "C3.2",
                    "coverage": coverage_by_candidate[candidate_id],
                    "inference_scope": "descriptive_only",
                    "artifacts": [
                        "shape_bins.parquet", "actual_summary.parquet", "top_modes.parquet"
                    ],
                }
                for candidate_id in registry.enabled_candidate_ids
            ],
        }
        manifest = {
            "schema_version": "new-factor-actual-only-prescreen-run-manifest-v1",
            "revision": args.expected_revision,
            "registry": str(args.registry.resolve()),
            "registry_hash": registry.canonical_hash,
            "performance_config": str(args.performance_config.resolve()),
            "mode": args.mode,
            "analysis_mode": args.analysis_mode,
            "randomization_replicates": 0,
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
        actual_summary.to_parquet(root / "actual_summary.parquet", index=False)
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
        counts["input_rows"] = len(shape) + len(actual_summary) + len(daily) + len(top)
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
    actual_inventory = {
        diagnostic.candidate_id for diagnostic in diagnostics
    } == set(registry.enabled_candidate_ids)
    count_conservation = all(
        int(group["count"].sum()) == int(group["total"].iloc[0])
        and abs(float(group["mass"].sum()) - 1.0) <= 1e-9
        for _, group in shape.groupby(
            ["candidate_id", "date", "period", "stratum"], sort=True
        )
    )
    geometry_keys = ["date", "code", "channel_no", "order_id"]
    one_observation_per_order = bool(
        int(order_quality["duplicate_order_keys"]) == 0
        and set(geometry_keys).issubset(geometry.columns)
        and not geometry.duplicated(geometry_keys).any()
    )
    correctness = dict(
        zip(
            CORRECTNESS_KEYS,
            (
                tuple(actual) == registry.enabled_candidate_ids,
                actual_inventory,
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
        "analysis_mode": args.analysis_mode,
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
        "randomization_replicates": 0,
        "planned_stock_count": len(universe_codes),
        "stock_count_with_orders": int(order_quality["stock_count"]),
        "total_wall_seconds": time.monotonic() - started,
        "peak_rss_bytes": max(value.peak_rss_bytes for value in recorder.metrics),
        "l2_queries_per_table": {
            value.table: int(value.query_count) for value in telemetry
        },
        "query_telemetry": [asdict(value) for value in telemetry],
        "stages": [asdict(value) for value in recorder.metrics],
        "correctness": correctness,
        "artifacts": artifact_hashes,
    }
    _write_json(root / "performance/runner_result.json", payload)
    return payload


FULL_HISTORY_ALLOWED_ROOT_ENTRIES = frozenset(
    {
        ".staging",
        "PRESCREEN_RESULT.json",
        "actual_summary.parquet",
        "candidate_summary.parquet",
        "daily",
        "daily_persistence.parquet",
        "evidence",
        "formal.log",
        "guard_manifest.json",
        "launcher.log",
        "launcher.pid",
        "launcher.sh",
        "mechanism_prescreen.html",
        "performance",
        "progress.json",
        "quality.json",
        "rejected",
        "run_manifest.json",
        "shape_bins.parquet",
        "top_modes.parquet",
    }
)


def _prepare_full_history_root(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    unexpected = sorted(
        item.name
        for item in root.iterdir()
        if item.name not in FULL_HISTORY_ALLOWED_ROOT_ENTRIES
    )
    if unexpected:
        raise FileExistsError(
            f"full-history output root contains unrelated artifacts: {unexpected}"
        )
    staging = root / ".staging"
    if staging.is_dir():
        for item in sorted(staging.iterdir()):
            rejected = root / "rejected" / (
                f"startup-incomplete.{item.name}.{uuid4().hex}"
            )
            rejected.parent.mkdir(parents=True, exist_ok=True)
            os.replace(item, rejected)


def _validate_prior_full_history_manifest(
    path: Path,
    *,
    identity: Mapping[str, object],
) -> None:
    if not path.is_file():
        return
    prior = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(prior, Mapping):
        raise ValueError("prior full-history manifest must be a mapping")
    mismatches = [
        key for key, value in identity.items() if prior.get(key) != value
    ]
    if mismatches:
        raise ValueError(
            f"prior full-history manifest identity mismatch: {mismatches}"
        )


def _progress_payload(
    *,
    status: str,
    current_date: str | None,
    dates: Sequence[str],
    completed: int,
    skipped: int,
    retried: int,
    failed_dates: Sequence[str],
    latest_success: str | None,
    total_l2_rows: int,
    stock_days: int,
    started_at: str,
) -> dict[str, object]:
    return {
        "schema_version": "new-factor-prescreen-full-history-progress-v1",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "started_at": started_at,
        "status": status,
        "current_date": current_date,
        "date_count": len(dates),
        "completed_date_count": int(completed),
        "skipped_date_count": int(skipped),
        "retried_date_count": int(retried),
        "failed_date_count": len(failed_dates),
        "failed_dates": list(failed_dates),
        "remaining_date_count": len(dates) - int(completed),
        "latest_successful_date": latest_success,
        "total_l2_rows": int(total_l2_rows),
        "completed_stock_days": int(stock_days),
    }


def _full_history_evidence(root: Path, *, daily_artifacts: Sequence[str]) -> Path:
    relative_paths = [
        "launcher.sh",
        "run_manifest.json",
        "quality.json",
        "candidate_summary.parquet",
        "shape_bins.parquet",
        "actual_summary.parquet",
        "daily_persistence.parquet",
        "top_modes.parquet",
        "PRESCREEN_RESULT.json",
        "mechanism_prescreen.html",
        "progress.json",
        "performance/stage_metrics.parquet",
        "performance/full_history_runner_result.json",
    ]
    for shard in sorted((root / "daily").glob("date=*")):
        relative_paths.append(str((shard / "day_commit.json").relative_to(root)))
        relative_paths.extend(
            str((shard / name).relative_to(root)) for name in daily_artifacts
        )
    relative_paths = [
        value.replace("\\", "/")
        for value in relative_paths
        if (root / value).is_file()
    ]
    evidence = root / "evidence/SHA256SUMS"
    evidence.parent.mkdir(parents=True, exist_ok=True)
    temporary = evidence.with_name(f".{evidence.name}.tmp")
    temporary.write_text(
        "".join(f"{_sha256(root / value)}  {value}\n" for value in relative_paths),
        encoding="utf-8",
    )
    os.replace(temporary, evidence)
    if not verify_sha256sums(evidence):
        raise RuntimeError("full-history evidence/SHA256SUMS verification failed")
    return evidence


def _run_full_history(
    args: argparse.Namespace,
    *,
    registry: object,
    performance: Mapping[str, object],
) -> dict[str, object]:
    started_at = datetime.now(timezone.utc).isoformat()
    started = time.monotonic()
    cpu_started = time.process_time()
    history = load_full_history_config(
        args.full_history_config,
        registry=registry,
        performance_config=args.performance_config,
    )
    history.validate_runtime(
        authorized=args.full_history_authorized == "true",
        analysis_mode=args.analysis_mode,
    )
    if args.date != history.start or args.end != history.end:
        raise ValueError(
            "full_history date range must remain 2024-01-01 through 2026-06-30"
        )
    root = args.output_root.expanduser().resolve()
    scratch = args.scratch_root.expanduser().resolve()
    progress_path = (
        args.progress_path.expanduser().resolve()
        if args.progress_path is not None
        else root / "progress.json"
    )
    if progress_path != root / "progress.json":
        raise ValueError("full_history progress path must be OUTPUT_ROOT/progress.json")
    _prepare_full_history_root(root)
    scratch.mkdir(parents=True, exist_ok=True)

    reference_config = load_config(history.calendar_reference_config)
    dates = validate_history_dates(
        load_formal_dates(
            reference_config,
            start_date=history.start,
            end_date=history.end,
        ),
        history,
    )
    date_hash = hashlib.sha256("\n".join(dates).encode()).hexdigest()
    l1_manifest = rqdata_batch_manifest_path(reference_config.output_root).resolve()
    if not l1_manifest.is_file():
        raise FileNotFoundError(f"accepted L1 batch manifest is missing: {l1_manifest}")
    manifest_identity = {
        "schema_version": "new-factor-prescreen-full-history-run-manifest-v1",
        "revision": args.expected_revision,
        "registry_hash": registry.canonical_hash,
        "full_history_config_hash": history.canonical_hash,
        "single_day_config_hash": history.single_day_config_hash,
        "analysis_mode": "actual_only",
        "randomization_replicates": 0,
        "market": "mkt_szse",
        "start": history.start,
        "end": history.end,
        "date_count": len(dates),
        "dates_sha256": date_hash,
    }
    manifest_path = root / "run_manifest.json"
    _validate_prior_full_history_manifest(
        manifest_path,
        identity=manifest_identity,
    )
    manifest = {
        **manifest_identity,
        "study_id": history.study_id,
        "full_history_authorized": True,
        "registry": str(registry.source_path),
        "full_history_config": str(history.source_path),
        "single_day_config": str(history.single_day_config_path),
        "window": "[09:30:00,09:35:00)",
        "candidates": list(history.candidates),
        "periods": list(history.periods),
        "period_date_counts": dict(history.expected_period_date_counts),
        "accepted_dates": list(dates),
        "calendar": {
            "source": history.calendar_source,
            "reference_config": str(history.calendar_reference_config),
            "accepted_l1_batch_manifest": str(l1_manifest),
            "accepted_l1_batch_manifest_sha256": _sha256(l1_manifest),
        },
        "schedule": {
            "date_parallelism": history.date_parallelism,
            "retry_attempts_per_date": history.retry_attempts_per_date,
            "resume_allowed": history.resume_allowed,
            "atomic_daily_publish": True,
        },
        "started_at": started_at,
        "status": "running",
    }
    _write_json(manifest_path, manifest)

    completed = 0
    skipped = 0
    retried = 0
    failed_dates: list[str] = []
    latest_success: str | None = None
    total_l2_rows = 0
    completed_stock_days = 0
    stock_days_with_orders = 0
    l2_queries = {"order": 0, "trade": 0, "cancel": 0}
    peak_rss = 0
    per_day_wall_seconds = 0.0
    _write_json(
        progress_path,
        _progress_payload(
            status="running",
            current_date=dates[0],
            dates=dates,
            completed=0,
            skipped=0,
            retried=0,
            failed_dates=(),
            latest_success=None,
            total_l2_rows=0,
            stock_days=0,
            started_at=started_at,
        ),
    )

    for day in dates:
        universe_codes = _load_day_universe(day)
        identity = build_day_identity(
            revision=args.expected_revision,
            registry_hash=registry.canonical_hash,
            full_history_config_hash=history.canonical_hash,
            single_day_config_hash=history.single_day_config_hash,
            date=day,
            universe_codes=universe_codes,
            candidates=history.candidates,
        )
        _write_json(
            progress_path,
            _progress_payload(
                status="running",
                current_date=day,
                dates=dates,
                completed=completed,
                skipped=skipped,
                retried=retried,
                failed_dates=failed_dates,
                latest_success=latest_success,
                total_l2_rows=total_l2_rows,
                stock_days=completed_stock_days,
                started_at=started_at,
            ),
        )
        day_scratch = scratch / f"date={day}.{uuid4().hex}"

        def build(staging: Path) -> dict[str, object]:
            day_args = argparse.Namespace(**vars(args))
            day_args.mode = "full_history_day"
            day_args.date = day
            day_args.end = day
            day_args.output_root = staging
            day_args.scratch_root = day_scratch
            try:
                return _run_single_day(
                    day_args,
                    registry=registry,
                    performance=performance,
                    universe_codes=universe_codes,
                )
            finally:
                try:
                    day_scratch.resolve().relative_to(scratch)
                except ValueError as exc:
                    raise RuntimeError("daily scratch escaped the full-history root") from exc
                shutil.rmtree(day_scratch, ignore_errors=True)

        receipt: Mapping[str, object] | None = None
        error: BaseException | None = None
        for attempt in range(history.retry_attempts_per_date + 1):
            if attempt:
                retried += 1
            try:
                receipt = commit_day_shard(
                    output_root=root,
                    identity=identity,
                    required_artifacts=history.required_daily_artifacts,
                    build=build,
                )
                error = None
                break
            except BaseException as exc:
                error = exc
                print(
                    json.dumps(
                        {
                            "full_history_date_attempt_failed": day,
                            "attempt": attempt + 1,
                            "error": f"{type(exc).__name__}: {exc}",
                        },
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
        if error is not None or receipt is None:
            failed_dates.append(day)
            _write_json(
                progress_path,
                _progress_payload(
                    status="failed",
                    current_date=day,
                    dates=dates,
                    completed=completed,
                    skipped=skipped,
                    retried=retried,
                    failed_dates=failed_dates,
                    latest_success=latest_success,
                    total_l2_rows=total_l2_rows,
                    stock_days=completed_stock_days,
                    started_at=started_at,
                ),
            )
            raise RuntimeError(f"full_history failed for {day}") from error

        shard = root / "daily" / f"date={day}"
        runner_result = json.loads(
            (shard / "performance/runner_result.json").read_text(encoding="utf-8")
        )
        quality = json.loads((shard / "quality.json").read_text(encoding="utf-8"))
        completed += 1
        skipped += int(receipt.get("resume_used") is True)
        latest_success = day
        total_l2_rows += int(
            next(
                stage["output_rows"]
                for stage in runner_result["stages"]
                if stage["stage_id"] == "l2_query_extract"
            )
        )
        completed_stock_days += int(identity["universe_count"])
        stock_days_with_orders += int(quality["stock_count"])
        per_day_wall_seconds += float(runner_result["total_wall_seconds"])
        peak_rss = max(peak_rss, int(runner_result["peak_rss_bytes"]))
        for table in l2_queries:
            l2_queries[table] += int(runner_result["l2_queries_per_table"][table])
        progress = _progress_payload(
            status="running",
            current_date=None if completed == len(dates) else dates[completed],
            dates=dates,
            completed=completed,
            skipped=skipped,
            retried=retried,
            failed_dates=failed_dates,
            latest_success=latest_success,
            total_l2_rows=total_l2_rows,
            stock_days=completed_stock_days,
            started_at=started_at,
        )
        _write_json(progress_path, progress)
        print(json.dumps({"full_history_progress": progress}, ensure_ascii=False), flush=True)
        collected = gc.collect()
        allocator_trimmed = False
        if sys.platform.startswith("linux"):
            try:
                allocator_trimmed = bool(ctypes.CDLL(None).malloc_trim(0))
            except (AttributeError, OSError):
                allocator_trimmed = False
        print(
            json.dumps(
                {
                    "full_history_memory_release": {
                        "date": day,
                        "gc_collected": collected,
                        "allocator_trimmed": allocator_trimmed,
                        "rss_bytes": psutil.Process().memory_info().rss,
                    }
                },
                ensure_ascii=False,
            ),
            flush=True,
        )

    reduction = reduce_daily_shards(
        output_root=root,
        dates=dates,
        candidates=history.candidates,
    )
    candidate_summary = pd.read_parquet(root / "candidate_summary.parquet")
    top_modes = pd.read_parquet(root / "top_modes.parquet")
    stage_metrics = pd.read_parquet(root / "performance/stage_metrics.parquet")
    candidate_results: list[dict[str, object]] = []
    for row in candidate_summary.to_dict("records"):
        candidate_id = str(row["candidate_id"])
        top = top_modes.loc[top_modes["candidate_id"].eq(candidate_id)].head(10)
        candidate_results.append(
            {
                "candidate_id": candidate_id,
                "status": "diagnostic_only",
                "data_path": row["data_path"],
                "eligible_count": int(row["eligible_count"]),
                "coverage": float(row["coverage"]),
                "periods": {
                    period: {
                        "eligible_count": int(row[f"eligible_count_{period}"]),
                        "coverage": float(row[f"coverage_{period}"]),
                    }
                    for period in history.periods
                },
                "top_modes": top[
                    ["rank", "coordinate", "actual", "actual_mass"]
                ].to_dict("records"),
                "inference_scope": "descriptive_only",
                "artifacts": [
                    "candidate_summary.parquet",
                    "shape_bins.parquet",
                    "actual_summary.parquet",
                    "daily_persistence.parquet",
                    "top_modes.parquet",
                ],
            }
        )
    all_day_correctness = []
    for day in dates:
        payload = json.loads(
            (
                root
                / "daily"
                / f"date={day}"
                / "performance/runner_result.json"
            ).read_text(encoding="utf-8")
        )
        all_day_correctness.append(payload["correctness"])
    correctness = {
        "date_coverage": completed == len(dates) and not failed_dates,
        "date_uniqueness": len(set(dates)) == len(dates),
        "daily_identity_and_hashes": True,
        "candidate_inventory": tuple(candidate_summary["candidate_id"]) == history.candidates,
        "count_conservation": reduction["count_conservation"] is True,
        "one_observation_per_order": all(
            row.get("one_observation_per_order") is True
            for row in all_day_correctness
        ),
        "machine_table_schema": all(
            row.get("machine_table_schema") is True for row in all_day_correctness
        ),
        "report_traceability": True,
        "no_forward_labels_or_randomization": True,
    }
    if not all(correctness.values()):
        raise RuntimeError(f"full-history correctness failed: {correctness}")
    quality = {
        "schema_version": "new-factor-prescreen-full-history-quality-v1",
        "start": history.start,
        "end": history.end,
        "effective_date_count": len(dates),
        "period_date_counts": reduction["period_date_counts"],
        "dates_sha256": date_hash,
        "calendar_source": history.calendar_source,
        "accepted_l1_batch_manifest": str(l1_manifest),
        "accepted_l1_batch_manifest_sha256": _sha256(l1_manifest),
        "completed_date_count": completed,
        "skipped_date_count": skipped,
        "retried_date_count": retried,
        "failed_date_count": len(failed_dates),
        "total_l2_rows": total_l2_rows,
        "completed_stock_days": completed_stock_days,
        "stock_days_with_orders": stock_days_with_orders,
        "candidate_count": len(history.candidates),
        "randomization_replicates": 0,
        "label_access": "forbidden",
        "correctness": correctness,
    }
    result = {
        "schema_version": "new-factor-mechanism-prescreen-full-history-result-v1",
        "workflow_status": "full_history_complete",
        "full_history_authorized": True,
        "analysis_mode": "actual_only",
        "randomization_replicates": 0,
        "start": history.start,
        "end": history.end,
        "effective_date_count": len(dates),
        "registry_hash": registry.canonical_hash,
        "inference_scope": "descriptive_only",
        "candidates": candidate_results,
    }
    _write_json(root / "quality.json", quality)
    _write_json(root / "PRESCREEN_RESULT.json", result)
    render_report(run_root=root, output_html=root / "mechanism_prescreen.html")
    finished_at = datetime.now(timezone.utc).isoformat()
    manifest.update(
        {
            "status": "complete",
            "finished_at": finished_at,
            "completed_date_count": completed,
            "skipped_date_count": skipped,
            "retried_date_count": retried,
            "failed_date_count": len(failed_dates),
            "total_l2_rows": total_l2_rows,
            "completed_stock_days": completed_stock_days,
        }
    )
    _write_json(manifest_path, manifest)
    final_progress = _progress_payload(
        status="complete",
        current_date=None,
        dates=dates,
        completed=completed,
        skipped=skipped,
        retried=retried,
        failed_dates=failed_dates,
        latest_success=latest_success,
        total_l2_rows=total_l2_rows,
        stock_days=completed_stock_days,
        started_at=started_at,
    )
    final_progress["finished_at"] = finished_at
    _write_json(progress_path, final_progress)
    total_wall = time.monotonic() - started
    runner_payload = {
        "schema_version": FULL_HISTORY_RUNNER_SCHEMA_VERSION,
        "status": "complete",
        "mode": "full_history",
        "analysis_mode": "actual_only",
        "randomization_replicates": 0,
        "revision": args.expected_revision,
        "started_at": started_at,
        "finished_at": finished_at,
        "output_root": str(root),
        "scratch_root": str(scratch),
        "effective_date_count": len(dates),
        "completed_date_count": completed,
        "skipped_date_count": skipped,
        "retried_date_count": retried,
        "failed_date_count": len(failed_dates),
        "total_l2_rows": total_l2_rows,
        "completed_stock_days": completed_stock_days,
        "stock_days_with_orders": stock_days_with_orders,
        "total_wall_seconds": total_wall,
        "single_day_wall_seconds_sum": per_day_wall_seconds,
        "process_cpu_seconds": time.process_time() - cpu_started,
        "peak_rss_bytes": peak_rss,
        "l2_queries_per_table": l2_queries,
        "throughput_l2_rows_per_second": total_l2_rows / total_wall,
        "throughput_stock_days_per_hour": completed_stock_days / total_wall * 3600.0,
        "stages": stage_metrics.to_dict("records"),
        "correctness": correctness,
    }
    _write_json(
        root / "performance/full_history_runner_result.json",
        runner_payload,
    )
    evidence = _full_history_evidence(
        root,
        daily_artifacts=history.required_daily_artifacts,
    )
    missing = [
        name for name in history.required_final_artifacts if not (root / name).is_file()
    ]
    if missing or not verify_sha256sums(evidence):
        raise RuntimeError(f"full-history final artifact validation failed: {missing}")
    try:
        scratch.rmdir()
    except OSError:
        pass
    return runner_payload


def run(args: argparse.Namespace) -> dict[str, object]:
    if _git_revision() != args.expected_revision:
        raise RuntimeError("working revision does not match --expected-revision")
    registry = load_prescreen_registry(args.registry)
    performance = _load_performance_config(args.performance_config)
    if args.mode == "full_history":
        return _run_full_history(
            args,
            registry=registry,
            performance=performance,
        )
    if args.date != args.end or args.date != registry.benchmark_date:
        raise PermissionError(
            "single-day execution must use the frozen benchmark date"
        )
    if args.full_history_authorized == "true":
        raise ValueError("full_history authorization is invalid for a single-day run")
    return _run_single_day(
        args,
        registry=registry,
        performance=performance,
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=("compute_profile", "cold_e2e", "full_history"))
    parser.add_argument("--analysis-mode", required=True, choices=("actual_only",))
    parser.add_argument("--date", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--performance-config", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--scratch-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument(
        "--full-history-authorized",
        choices=("true", "false"),
        default="false",
    )
    parser.add_argument(
        "--full-history-config",
        type=Path,
        default=REPO_ROOT
        / "因子/algobench/configs/intraday_open5m_new_factor_prescreen_full_history_v1.yaml",
    )
    parser.add_argument("--progress-path", type=Path)
    args = parser.parse_args(argv)
    payload = run(args)
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    return 0 if payload["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
