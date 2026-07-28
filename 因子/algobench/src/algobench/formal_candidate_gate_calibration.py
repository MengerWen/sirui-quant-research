"""Deterministic, label-free calibration of open-three-minute candidate gates."""

from __future__ import annotations

from array import array
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
import time
from typing import Callable, Iterable, Iterator, Mapping, Sequence

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .formal_calibration_sufficient import (
    FORMAL_PRICE_IDENTITY_KEYS,
    GATE_CALIBRATION_COLUMNS,
    GATE_CALIBRATION_OPTIONAL_COLUMNS,
    validate_gate_calibration_columns,
)
from .formal_pairing import (
    PAIR_CANDIDATE_FINGERPRINT_VERSION_V4,
    PAIR_CANDIDATE_SCHEMA_VERSION,
)


CANDIDATE_GATE_CALIBRATION_SCHEMA_VERSION = "candidate_gate_calibration_v2"
DEFAULT_SELECTION_DATES = (
    "2026-03-23",
    "2026-03-24",
    "2026-03-25",
)
DEFAULT_STABILITY_DATES = ("2026-03-26", "2026-03-27")
DEFAULT_QUANTITY_GRID = (0.05, 0.10, 0.20, 0.30, 0.50, 1.00)
DEFAULT_PRICE_GRID = (0, 1, 2, 3, 5, 10)
_PRICE_LANES = frozenset({"limit_tick", "special_or_marketable"})
_QUANTITY_REFERENCES = frozenset({"cancelled", "residual"})
_SPLITS = ("selection", "stability")


@dataclass(frozen=True, order=True)
class GridKey:
    quantity_gate_fraction: float
    limit_price_gate_ticks: int


@dataclass(frozen=True)
class GateCalibrationConfig:
    selection_dates: tuple[str, ...] = DEFAULT_SELECTION_DATES
    stability_dates: tuple[str, ...] = DEFAULT_STABILITY_DATES
    quantity_grid: tuple[float, ...] = DEFAULT_QUANTITY_GRID
    price_grid: tuple[int, ...] = DEFAULT_PRICE_GRID

    def __post_init__(self) -> None:
        selection = _validated_dates(self.selection_dates, "selection_dates")
        stability = _validated_dates(self.stability_dates, "stability_dates")
        if len(selection) != 3 or len(stability) != 2:
            raise ValueError("candidate-gate calibration requires a fixed 3+2 date split")
        if set(selection).intersection(stability):
            raise ValueError("selection and stability dates must be disjoint")
        quantity = tuple(float(value) for value in self.quantity_grid)
        if len(quantity) != 6 or any(
            not math.isfinite(value) or value < 0.0 for value in quantity
        ):
            raise ValueError("quantity_grid must contain six finite non-negative values")
        price = tuple(int(value) for value in self.price_grid)
        if len(price) != 6 or any(
            isinstance(value, bool) or value < 0 for value in self.price_grid
        ):
            raise ValueError("price_grid must contain six non-negative integer values")
        if len(set(quantity)) != len(quantity) or tuple(sorted(quantity)) != quantity:
            raise ValueError("quantity_grid must be unique and increasing")
        if len(set(price)) != len(price) or tuple(sorted(price)) != price:
            raise ValueError("price_grid must be unique and increasing")
        object.__setattr__(self, "selection_dates", selection)
        object.__setattr__(self, "stability_dates", stability)
        object.__setattr__(self, "quantity_grid", quantity)
        object.__setattr__(self, "price_grid", price)

    @property
    def grid_keys(self) -> tuple[GridKey, ...]:
        return tuple(
            GridKey(quantity, price)
            for quantity in self.quantity_grid
            for price in self.price_grid
        )

    @property
    def date_split(self) -> Mapping[str, str]:
        return {
            **{day: "selection" for day in self.selection_dates},
            **{day: "stability" for day in self.stability_dates},
        }


@dataclass(frozen=True)
class CandidateGateCalibrationResult:
    matrix: pd.DataFrame
    summary: Mapping[str, object]
    report_markdown: str


@dataclass
class _WinnerState:
    top: tuple[float, tuple[object, ...], int] | None = None
    second: tuple[float, tuple[object, ...], int] | None = None

    def update(
        self,
        *,
        quality: float,
        tie_break: tuple[object, ...],
        replacement_order_id: int,
    ) -> None:
        candidate = (float(quality), tie_break, int(replacement_order_id))
        retained = [
            item
            for item in (self.top, self.second, candidate)
            if item is not None
        ]
        best_by_replacement: dict[int, tuple[float, tuple[object, ...], int]] = {}
        for item in retained:
            current = best_by_replacement.get(item[2])
            if current is None or _winner_sort_key(item) < _winner_sort_key(current):
                best_by_replacement[item[2]] = item
        ordered = sorted(best_by_replacement.values(), key=_winner_sort_key)
        self.top = ordered[0] if ordered else None
        self.second = ordered[1] if len(ordered) > 1 else None


@dataclass
class _CellAccumulator:
    edge_count: int = 0
    cancel_counts: Counter[tuple[object, ...]] = field(default_factory=Counter)
    lane_counts: Counter[str] = field(default_factory=Counter)
    sequence_counts: Counter[str] = field(default_factory=Counter)
    quantity_reference_counts: Counter[str] = field(default_factory=Counter)
    winners: dict[tuple[object, ...], _WinnerState] = field(default_factory=dict)
    breakdown_edges: Counter[tuple[str, str, str, str]] = field(
        default_factory=Counter
    )
    breakdown_cancels: dict[
        tuple[str, str, str, str], set[tuple[object, ...]]
    ] = field(default_factory=lambda: defaultdict(set))

    def update(
        self,
        *,
        anchor: tuple[object, ...],
        dimension: tuple[str, str, str, str],
        lane: str,
        sequence: str,
        quantity_reference: str,
        quality: float,
        tie_break: tuple[object, ...],
        replacement_order_id: int,
    ) -> None:
        self.edge_count += 1
        self.cancel_counts[anchor] += 1
        self.lane_counts[lane] += 1
        self.sequence_counts[sequence] += 1
        self.quantity_reference_counts[quantity_reference] += 1
        self.breakdown_edges[dimension] += 1
        self.breakdown_cancels[dimension].add(anchor)
        self.winners.setdefault(anchor, _WinnerState()).update(
            quality=quality,
            tie_break=tie_break,
            replacement_order_id=replacement_order_id,
        )


@dataclass
class _CalibrationState:
    config: GateCalibrationConfig
    cells: dict[tuple[str, GridKey], _CellAccumulator] = field(init=False)
    anchors: dict[str, set[tuple[object, ...]]] = field(init=False)
    anchors_by_day: dict[str, set[tuple[object, ...]]] = field(
        default_factory=lambda: defaultdict(set)
    )
    anchor_dimensions: dict[
        tuple[str, str, str, str], set[tuple[object, ...]]
    ] = field(default_factory=lambda: defaultdict(set))
    rows_seen: int = 0
    rows_in_window: int = 0
    hash_sum: int = 0
    hash_xor: int = 0
    hash_count: int = 0
    special_rows: int = 0
    phase_seconds: dict[str, float] = field(
        default_factory=lambda: {
            "pair_enumeration_seconds": 0.0,
            "gate_filter_seconds": 0.0,
            "score_seconds": 0.0,
            "response_seconds": 0.0,
        }
    )
    peak_rss_bytes: int = 0
    source_identities: set[tuple[tuple[str, str], ...]] = field(
        default_factory=set
    )
    price_distance_tick_counts: Counter[str] = field(
        default_factory=Counter
    )
    base_gap_tick_counts: Counter[str] = field(default_factory=Counter)
    price_cage_strata: Counter[
        tuple[str, str, int, str]
    ] = field(default_factory=Counter)
    price_cage_two_percent_min: dict[tuple[str, str], float] = field(
        default_factory=dict
    )
    price_cage_two_percent_max: dict[tuple[str, str], float] = field(
        default_factory=dict
    )
    price_cage_evidence_missing_count: int = 0

    def __post_init__(self) -> None:
        self.cells = {
            (split, key): _CellAccumulator()
            for split in _SPLITS
            for key in self.config.grid_keys
        }
        self.anchors = {split: set() for split in _SPLITS}

    @property
    def candidate_hash(self) -> str:
        payload = (
            f"{CANDIDATE_GATE_CALIBRATION_SCHEMA_VERSION}\0"
            f"{self.hash_count}\0{self.hash_sum:016x}\0{self.hash_xor:016x}"
        )
        return hashlib.sha256(payload.encode("ascii")).hexdigest()


@dataclass
class _CompactCellAccumulator:
    edge_count: int = 0
    cancel_with_any_candidate_count: int = 0
    edges_per_cancel_counts: Counter[int] = field(default_factory=Counter)
    lane_counts: Counter[str] = field(default_factory=Counter)
    sequence_counts: Counter[str] = field(default_factory=Counter)
    quantity_reference_counts: Counter[str] = field(default_factory=Counter)
    margin_values: array = field(default_factory=lambda: array("d"))
    breakdown_edges: Counter[tuple[str, str, str, str]] = field(
        default_factory=Counter
    )
    breakdown_cancel_counts: Counter[tuple[str, str, str, str]] = field(
        default_factory=Counter
    )
    days_with_candidates: set[str] = field(default_factory=set)
    adjacent_agreements: int = 0
    adjacent_comparisons: int = 0


@dataclass
class _CompactCalibrationState:
    config: GateCalibrationConfig
    cells: dict[tuple[str, GridKey], _CompactCellAccumulator] = field(init=False)
    anchor_counts: Counter[str] = field(default_factory=Counter)
    anchor_dimension_counts: Counter[tuple[str, str, str, str]] = field(
        default_factory=Counter
    )
    rows_seen: int = 0
    rows_in_window: int = 0
    hash_sum: int = 0
    hash_xor: int = 0
    hash_count: int = 0
    special_rows: int = 0
    phase_seconds: dict[str, float] = field(
        default_factory=lambda: {
            "pair_enumeration_seconds": 0.0,
            "gate_filter_seconds": 0.0,
            "score_seconds": 0.0,
            "response_seconds": 0.0,
        }
    )
    peak_rss_bytes: int = 0
    candidate_files_processed: int = 0
    process_workers: int = 1
    candidate_partitions_processed: int = 0
    peak_partition_rows: int = 0
    source_identities: set[tuple[tuple[str, str], ...]] = field(
        default_factory=set
    )
    price_distance_tick_counts: Counter[str] = field(
        default_factory=Counter
    )
    base_gap_tick_counts: Counter[str] = field(default_factory=Counter)
    price_cage_strata: Counter[
        tuple[str, str, int, str]
    ] = field(default_factory=Counter)
    price_cage_two_percent_min: dict[tuple[str, str], float] = field(
        default_factory=dict
    )
    price_cage_two_percent_max: dict[tuple[str, str], float] = field(
        default_factory=dict
    )
    price_cage_evidence_missing_count: int = 0

    def __post_init__(self) -> None:
        self.cells = {
            (split, key): _CompactCellAccumulator()
            for split in _SPLITS
            for key in self.config.grid_keys
        }

    @property
    def candidate_hash(self) -> str:
        payload = (
            f"{CANDIDATE_GATE_CALIBRATION_SCHEMA_VERSION}\0"
            f"{self.hash_count}\0{self.hash_sum:016x}\0{self.hash_xor:016x}"
        )
        return hashlib.sha256(payload.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class _CandidateFileCalibration:
    path: str
    state: _CompactCalibrationState
    partition_identities: tuple[tuple[str, str], ...]
    source_identities: tuple[tuple[tuple[str, str], ...], ...]


def calibrate_candidate_gate_batches(
    batches: Iterable[pa.RecordBatch | pa.Table | pd.DataFrame],
    *,
    config: GateCalibrationConfig | None = None,
) -> CandidateGateCalibrationResult:
    """Aggregate a deterministic 6x6 gate matrix from ordered or shuffled batches."""

    resolved = config or GateCalibrationConfig()
    state = _CalibrationState(resolved)
    started = time.perf_counter()
    for batch in batches:
        batch_started = time.perf_counter()
        frame = _batch_frame(batch)
        state.phase_seconds["pair_enumeration_seconds"] += (
            time.perf_counter() - batch_started
        )
        _update_state(state, frame)
        state.peak_rss_bytes = max(state.peak_rss_bytes, _current_rss_bytes())
    state.phase_seconds["pair_enumeration_seconds"] += max(
        0.0, time.perf_counter() - started - sum(state.phase_seconds.values())
    )
    return _finish(state)


def discover_candidate_parquet_files(candidate_root: str | Path) -> tuple[Path, ...]:
    root = Path(candidate_root).expanduser().resolve()
    if root.is_file():
        files = (root,) if root.suffix.lower() == ".parquet" else ()
    elif root.is_dir():
        files = tuple(sorted(path for path in root.rglob("*.parquet") if path.is_file()))
    else:
        raise FileNotFoundError(f"candidate root does not exist: {root}")
    projected = tuple(
        path
        for path in files
        if "gate_calibration_candidates" in path.parts
    )
    if projected:
        files = projected
    if not files:
        raise FileNotFoundError(f"no candidate parquet files under {root}")
    return files


def iter_candidate_parquet_batches(
    candidate_root: str | Path,
    *,
    batch_size: int = 250_000,
) -> Iterator[pa.RecordBatch]:
    """Read only causal candidate columns; labels and returns are never requested."""

    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    for path in discover_candidate_parquet_files(candidate_root):
        parquet = pq.ParquetFile(path)
        validate_gate_calibration_columns(parquet.schema_arrow.names)
        available_optional = [
            column
            for column in GATE_CALIBRATION_OPTIONAL_COLUMNS
            if column in parquet.schema_arrow.names
        ]
        columns = [*GATE_CALIBRATION_COLUMNS, *available_optional]
        yield from parquet.iter_batches(batch_size=batch_size, columns=columns)


def calibrate_candidate_gate_parquet(
    candidate_root: str | Path,
    *,
    config: GateCalibrationConfig | None = None,
    batch_size: int = 250_000,
    process_workers: int = 1,
    require_source_identity: bool = False,
    progress_callback: Callable[[Mapping[str, object]], None] | None = None,
) -> CandidateGateCalibrationResult:
    """Calibrate parquet buckets without retaining winners for the full universe.

    Formal day buckets partition rows by stock code.  We therefore finish the
    exact per-anchor work one ``(date, code)`` partition at a time, merge only
    scalar counters and compact numeric margin arrays, and release its Python
    winner dictionaries before reading the next partition.
    """

    if batch_size <= 0:
        raise ValueError("batch_size must be positive")
    workers = int(process_workers)
    if workers <= 0:
        raise ValueError("process_workers must be positive")
    resolved = config or GateCalibrationConfig()
    state = _CompactCalibrationState(resolved)
    seen_partitions: set[tuple[str, str]] = set()
    files = discover_candidate_parquet_files(candidate_root)
    started = time.perf_counter()
    if workers == 1:
        completed = (
            _calibrate_candidate_file(
                str(path), resolved, require_source_identity
            )
            for path in files
        )
        for file_index, file_result in enumerate(completed, start=1):
            _merge_candidate_file_result(
                state,
                file_result,
                seen_partitions=seen_partitions,
            )
            _emit_file_progress(
                progress_callback,
                file_result=file_result,
                file_index=file_index,
                file_count=len(files),
                state=state,
                started=started,
            )
    else:
        with ProcessPoolExecutor(max_workers=workers) as executor:
            pending = {
                executor.submit(
                    _calibrate_candidate_file,
                    str(path),
                    resolved,
                    require_source_identity,
                ): path
                for path in files[:workers]
            }
            next_file = workers
            completed_count = 0
            while pending:
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    pending.pop(future)
                    file_result = future.result()
                    _merge_candidate_file_result(
                        state,
                        file_result,
                        seen_partitions=seen_partitions,
                    )
                    completed_count += 1
                    _emit_file_progress(
                        progress_callback,
                        file_result=file_result,
                        file_index=completed_count,
                        file_count=len(files),
                        state=state,
                        started=started,
                    )
                    if next_file < len(files):
                        path = files[next_file]
                        pending[
                            executor.submit(
                                _calibrate_candidate_file,
                                str(path),
                                resolved,
                                require_source_identity,
                            )
                        ] = path
                        next_file += 1
    elapsed = time.perf_counter() - started
    accounted = (
        state.phase_seconds["gate_filter_seconds"]
        + state.phase_seconds["score_seconds"]
        + state.phase_seconds["response_seconds"]
    )
    state.phase_seconds["pair_enumeration_seconds"] = max(
        state.phase_seconds["pair_enumeration_seconds"],
        elapsed - accounted,
    )
    state.candidate_files_processed = len(files)
    state.process_workers = workers
    return _finish_compact(state)


def write_candidate_gate_outputs(
    result: CandidateGateCalibrationResult,
    *,
    matrix_output: str | Path,
    json_output: str | Path,
    report_output: str | Path,
) -> Mapping[str, str]:
    outputs = {
        "matrix": Path(matrix_output).expanduser().resolve(),
        "summary": Path(json_output).expanduser().resolve(),
        "report": Path(report_output).expanduser().resolve(),
    }
    if len(set(outputs.values())) != 3:
        raise ValueError("matrix, summary, and report outputs must be distinct")
    for path in outputs.values():
        path.parent.mkdir(parents=True, exist_ok=True)
    result.matrix.to_parquet(outputs["matrix"], index=False)
    outputs["summary"].write_text(
        json.dumps(result.summary, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    outputs["report"].write_text(result.report_markdown, encoding="utf-8")
    return {
        name: hashlib.sha256(path.read_bytes()).hexdigest()
        for name, path in outputs.items()
    }


def _update_state(
    state: _CalibrationState,
    frame: pd.DataFrame,
    *,
    raw_units_per_tick: int | None = None,
) -> None:
    if frame.empty:
        return
    state.rows_seen += len(frame)
    normalized = _normalize_frame(frame)
    date_split = state.config.date_split
    split_values = normalized["date"].map(date_split)
    in_window = split_values.notna().to_numpy(dtype=bool)
    if not bool(in_window.any()):
        return
    work = normalized.loc[in_window].reset_index(drop=True)
    splits = split_values.loc[in_window].astype(str).to_numpy()
    state.rows_in_window += len(work)
    _update_candidate_hash(state, work)
    _update_price_cage_evidence(
        state,
        work,
        raw_units_per_tick=raw_units_per_tick,
    )

    dates = work["date"].astype(str).to_numpy()
    codes = work["code"].astype(str).to_numpy()
    cancel_ids = work["cancel_order_id"].to_numpy(dtype=np.int64)
    cancel_sequences = work["cancel_seq"].to_numpy(dtype=np.int64)
    replacement_ids = work["replacement_order_id"].to_numpy(dtype=np.int64)
    replacement_sequences = work["replacement_submit_seq"].to_numpy(dtype=np.int64)
    sequence_modes = work["sequence_mode"].astype(str).to_numpy()
    liquidity_groups = work["liquidity_group"].astype(str).to_numpy()
    lanes = work["price_gate_lane"].astype(str).to_numpy()
    references = work["qty_reference_selected"].astype(str).to_numpy()
    quantity_distance = work["qty_gate_distance_fraction"].to_numpy(dtype=np.float64)
    price_distance = work["price_gate_distance_ticks"].to_numpy(dtype=np.float64)
    wall_distance = work["abs_delta_t_seconds"].to_numpy(dtype=np.float64)
    event_distance = work["abs_delta_event_count"].to_numpy(dtype=np.float64)

    for index in range(len(work)):
        anchor = (
            dates[index],
            codes[index],
            int(cancel_ids[index]),
            int(cancel_sequences[index]),
        )
        lane = lanes[index]
        dimension = (
            dates[index],
            liquidity_groups[index],
            sequence_modes[index],
            lane,
        )
        state.anchors[splits[index]].add(anchor)
        state.anchors_by_day[dates[index]].add(anchor)
        state.anchor_dimensions[dimension].add(anchor)
        if lane == "special_or_marketable":
            state.special_rows += 1

    gate_started = time.perf_counter()
    quantity_masks = (
        np.isfinite(quantity_distance)[:, None]
        & (
            quantity_distance[:, None]
            <= np.asarray(state.config.quantity_grid, dtype=np.float64)[None, :]
        )
    )
    special = lanes == "special_or_marketable"
    ordinary = lanes == "limit_tick"
    price_masks = special[:, None] | (
        ordinary[:, None]
        & np.isfinite(price_distance)[:, None]
        & (
            price_distance[:, None]
            <= np.asarray(state.config.price_grid, dtype=np.float64)[None, :]
        )
    )
    state.phase_seconds["gate_filter_seconds"] += (
        time.perf_counter() - gate_started
    )

    score_started = time.perf_counter()
    for quantity_index, quantity_gate in enumerate(state.config.quantity_grid):
        quantity_eligible = quantity_masks[:, quantity_index]
        if not bool(quantity_eligible.any()):
            continue
        for price_index, price_gate in enumerate(state.config.price_grid):
            eligible = np.flatnonzero(
                quantity_eligible & price_masks[:, price_index]
            )
            if eligible.size == 0:
                continue
            key = GridKey(quantity_gate, price_gate)
            for index in eligible:
                split = str(splits[index])
                lane = str(lanes[index])
                price_component = (
                    0.0 if lane == "special_or_marketable" else price_distance[index]
                )
                quality = _structural_quality(
                    wall_distance=float(wall_distance[index]),
                    event_distance=float(event_distance[index]),
                    quantity_distance=float(quantity_distance[index]),
                    price_distance=float(price_component),
                    quantity_gate=quantity_gate,
                    price_gate=price_gate,
                )
                anchor = (
                    str(dates[index]),
                    str(codes[index]),
                    int(cancel_ids[index]),
                    int(cancel_sequences[index]),
                )
                dimension = (
                    str(dates[index]),
                    str(liquidity_groups[index]),
                    str(sequence_modes[index]),
                    lane,
                )
                tie_break = (
                    float(wall_distance[index]),
                    float(event_distance[index]),
                    float(quantity_distance[index]),
                    float(price_component),
                    int(replacement_sequences[index]),
                    int(replacement_ids[index]),
                )
                state.cells[(split, key)].update(
                    anchor=anchor,
                    dimension=dimension,
                    lane=lane,
                    sequence=str(sequence_modes[index]),
                    quantity_reference=str(references[index]),
                    quality=quality,
                    tie_break=tie_break,
                    replacement_order_id=int(replacement_ids[index]),
                )
    state.phase_seconds["score_seconds"] += time.perf_counter() - score_started


def _tick_bin(value: float) -> str:
    if not np.isfinite(value):
        return "non_integral"
    rounded = int(round(float(value)))
    if abs(float(value) - rounded) > 1e-9:
        return "non_integral"
    if rounded <= 5:
        return str(max(0, rounded))
    if rounded <= 10:
        return "6-10"
    return "11+"


def _price_layer(base_ticks: float) -> str:
    if base_ticks < 500.0:
        return "lt_5"
    if base_ticks < 1000.0:
        return "5_to_10"
    if base_ticks < 2000.0:
        return "10_to_20"
    return "ge_20"


def _update_minimum(
    values: dict[tuple[str, str], float],
    key: tuple[str, str],
    value: float,
) -> None:
    values[key] = min(values.get(key, value), value)


def _update_maximum(
    values: dict[tuple[str, str], float],
    key: tuple[str, str],
    value: float,
) -> None:
    values[key] = max(values.get(key, value), value)


def _update_price_cage_evidence(
    state: _CalibrationState | _CompactCalibrationState,
    frame: pd.DataFrame,
    *,
    raw_units_per_tick: int | None,
) -> None:
    ordinary = frame["price_gate_lane"].astype(str).eq("limit_tick")
    ordinary_distance = pd.to_numeric(
        frame.loc[ordinary, "price_gate_distance_ticks"],
        errors="coerce",
    )
    for value in ordinary_distance.dropna().to_numpy(dtype=np.float64):
        state.price_distance_tick_counts[_tick_bin(float(value))] += 1
    required = {
        "side",
        "replacement_best_opponent_tick_pre",
        "replacement_effective_price_tick_pre",
    }
    if (
        not ordinary.any()
        or raw_units_per_tick is None
        or int(raw_units_per_tick) <= 0
        or not required.issubset(frame.columns)
    ):
        state.price_cage_evidence_missing_count += int(ordinary.sum())
        return
    units = float(raw_units_per_tick)
    work = frame.loc[ordinary].copy()
    base_raw = pd.to_numeric(
        work["replacement_best_opponent_tick_pre"],
        errors="coerce",
    ).to_numpy(dtype=np.float64)
    effective_raw = pd.to_numeric(
        work["replacement_effective_price_tick_pre"],
        errors="coerce",
    ).to_numpy(dtype=np.float64)
    distances = pd.to_numeric(
        work["price_gate_distance_ticks"],
        errors="coerce",
    ).to_numpy(dtype=np.float64)
    sides = work["side"].astype(str).str.upper().to_numpy()
    valid = (
        np.isfinite(base_raw)
        & np.isfinite(effective_raw)
        & np.isfinite(distances)
        & (base_raw > 0.0)
        & (effective_raw > 0.0)
        & np.isin(sides, ("B", "S"))
    )
    state.price_cage_evidence_missing_count += int((~valid).sum())
    for index in np.flatnonzero(valid):
        base_ticks = float(base_raw[index] / units)
        two_percent_ticks = 0.02 * base_ticks
        branch = (
            "ten_tick"
            if two_percent_ticks <= 10.0
            else "two_percent"
        )
        layer = _price_layer(base_ticks)
        key = (layer, branch)
        _update_minimum(
            state.price_cage_two_percent_min,
            key,
            two_percent_ticks,
        )
        _update_maximum(
            state.price_cage_two_percent_max,
            key,
            two_percent_ticks,
        )
        directed_gap_raw = (
            effective_raw[index] - base_raw[index]
            if sides[index] == "B"
            else base_raw[index] - effective_raw[index]
        )
        base_gap_ticks = max(0.0, float(directed_gap_raw / units))
        state.base_gap_tick_counts[_tick_bin(base_gap_ticks)] += 1
        cage_bound = max(10.0, two_percent_ticks)
        within_cage = base_gap_ticks <= cage_bound + 1e-9
        for price_gate in state.config.price_grid:
            prefix = (layer, branch, int(price_gate))
            state.price_cage_strata[(*prefix, "checked")] += 1
            if float(distances[index]) <= float(price_gate):
                state.price_cage_strata[(*prefix, "accepted")] += 1
            if within_cage:
                state.price_cage_strata[(*prefix, "base_gap_within_cage")] += 1
            else:
                state.price_cage_strata[(*prefix, "base_gap_above_cage")] += 1


def _calibrate_candidate_file(
    path_value: str,
    config: GateCalibrationConfig,
    require_source_identity: bool = False,
) -> _CandidateFileCalibration:
    path = Path(path_value)
    state = _CompactCalibrationState(config)
    read_started = time.perf_counter()
    parquet = pq.ParquetFile(path)
    source_identities = _read_candidate_source_identities(
        parquet,
        required=require_source_identity,
    )
    state.source_identities.update(source_identities)
    raw_unit_values = {
        int(dict(raw_identity).get("raw_units_per_tick", 0))
        for raw_identity in source_identities
    }
    raw_unit_values.discard(0)
    raw_units_per_tick = (
        next(iter(raw_unit_values)) if len(raw_unit_values) == 1 else None
    )
    validate_gate_calibration_columns(parquet.schema_arrow.names)
    available_optional = [
        column
        for column in GATE_CALIBRATION_OPTIONAL_COLUMNS
        if column in parquet.schema_arrow.names
    ]
    columns = [*GATE_CALIBRATION_COLUMNS, *available_optional]
    frame = parquet.read(columns=columns).to_pandas()
    state.phase_seconds["pair_enumeration_seconds"] += (
        time.perf_counter() - read_started
    )
    identities: list[tuple[str, str]] = []
    if not frame.empty:
        partition_dates = (
            pd.to_datetime(frame["date"], errors="coerce").dt.date.astype(str)
        )
        if partition_dates.eq("NaT").any():
            raise ValueError("candidate table contains invalid dates")
        partition_codes = frame["code"].astype(str).str.zfill(6)
        frame = frame.assign(date=partition_dates, code=partition_codes)
        for identity, partition in frame.groupby(
            ["date", "code"], sort=True, observed=True
        ):
            normalized_identity = (str(identity[0]), str(identity[1]))
            identities.append(normalized_identity)
            _merge_compact_partition(
                state,
                partition.reset_index(drop=True),
                raw_units_per_tick=raw_units_per_tick,
            )
    state.peak_rss_bytes = max(state.peak_rss_bytes, _current_rss_bytes())
    return _CandidateFileCalibration(
        path=str(path),
        state=state,
        partition_identities=tuple(identities),
        source_identities=source_identities,
    )


def _merge_candidate_file_result(
    state: _CompactCalibrationState,
    file_result: _CandidateFileCalibration,
    *,
    seen_partitions: set[tuple[str, str]],
) -> None:
    for identity in file_result.partition_identities:
        if identity in seen_partitions:
            raise ValueError(
                "candidate stock partition is split across parquet files: "
                f"date={identity[0]} code={identity[1]}"
            )
    seen_partitions.update(file_result.partition_identities)
    state.source_identities.update(file_result.source_identities)
    _merge_compact_states(state, file_result.state)


def _merge_compact_states(
    target: _CompactCalibrationState,
    source: _CompactCalibrationState,
) -> None:
    if target.config != source.config:
        raise ValueError("candidate calibration state configs differ")
    target.rows_seen += source.rows_seen
    target.rows_in_window += source.rows_in_window
    target.hash_count += source.hash_count
    target.hash_sum = (target.hash_sum + source.hash_sum) & ((1 << 64) - 1)
    target.hash_xor ^= source.hash_xor
    target.special_rows += source.special_rows
    target.price_distance_tick_counts.update(
        source.price_distance_tick_counts
    )
    target.base_gap_tick_counts.update(source.base_gap_tick_counts)
    target.price_cage_strata.update(source.price_cage_strata)
    target.price_cage_evidence_missing_count += (
        source.price_cage_evidence_missing_count
    )
    for key, value in source.price_cage_two_percent_min.items():
        _update_minimum(target.price_cage_two_percent_min, key, value)
    for key, value in source.price_cage_two_percent_max.items():
        _update_maximum(target.price_cage_two_percent_max, key, value)
    target.source_identities.update(source.source_identities)
    target.anchor_counts.update(source.anchor_counts)
    target.anchor_dimension_counts.update(source.anchor_dimension_counts)
    target.candidate_partitions_processed += (
        source.candidate_partitions_processed
    )
    target.peak_partition_rows = max(
        target.peak_partition_rows,
        source.peak_partition_rows,
    )
    target.peak_rss_bytes = max(target.peak_rss_bytes, source.peak_rss_bytes)
    for name, seconds in source.phase_seconds.items():
        target.phase_seconds[name] += seconds
    for cell_identity, source_cell in source.cells.items():
        target_cell = target.cells[cell_identity]
        target_cell.edge_count += source_cell.edge_count
        target_cell.cancel_with_any_candidate_count += (
            source_cell.cancel_with_any_candidate_count
        )
        target_cell.edges_per_cancel_counts.update(
            source_cell.edges_per_cancel_counts
        )
        target_cell.lane_counts.update(source_cell.lane_counts)
        target_cell.sequence_counts.update(source_cell.sequence_counts)
        target_cell.quantity_reference_counts.update(
            source_cell.quantity_reference_counts
        )
        target_cell.margin_values.extend(source_cell.margin_values)
        target_cell.breakdown_edges.update(source_cell.breakdown_edges)
        target_cell.breakdown_cancel_counts.update(
            source_cell.breakdown_cancel_counts
        )
        target_cell.days_with_candidates.update(
            source_cell.days_with_candidates
        )
        target_cell.adjacent_agreements += source_cell.adjacent_agreements
        target_cell.adjacent_comparisons += source_cell.adjacent_comparisons


def _emit_file_progress(
    callback: Callable[[Mapping[str, object]], None] | None,
    *,
    file_result: _CandidateFileCalibration,
    file_index: int,
    file_count: int,
    state: _CompactCalibrationState,
    started: float,
) -> None:
    if callback is None:
        return
    callback(
        {
            "file": file_result.path,
            "files_completed": int(file_index),
            "files_total": int(file_count),
            "partitions_completed": state.candidate_partitions_processed,
            "candidate_rows_seen": state.rows_seen,
            "peak_partition_rows": state.peak_partition_rows,
            "peak_worker_rss_bytes": state.peak_rss_bytes,
            "elapsed_seconds": time.perf_counter() - started,
        }
    )


def _merge_compact_partition(
    state: _CompactCalibrationState,
    frame: pd.DataFrame,
    *,
    raw_units_per_tick: int | None = None,
) -> None:
    local = _CalibrationState(state.config)
    _update_state(
        local,
        frame,
        raw_units_per_tick=raw_units_per_tick,
    )
    state.candidate_partitions_processed += 1
    state.peak_partition_rows = max(state.peak_partition_rows, len(frame))
    state.rows_seen += local.rows_seen
    state.rows_in_window += local.rows_in_window
    state.hash_count += local.hash_count
    state.hash_sum = (state.hash_sum + local.hash_sum) & ((1 << 64) - 1)
    state.hash_xor ^= local.hash_xor
    state.special_rows += local.special_rows
    state.price_distance_tick_counts.update(
        local.price_distance_tick_counts
    )
    state.base_gap_tick_counts.update(local.base_gap_tick_counts)
    state.price_cage_strata.update(local.price_cage_strata)
    state.price_cage_evidence_missing_count += (
        local.price_cage_evidence_missing_count
    )
    for key, value in local.price_cage_two_percent_min.items():
        _update_minimum(state.price_cage_two_percent_min, key, value)
    for key, value in local.price_cage_two_percent_max.items():
        _update_maximum(state.price_cage_two_percent_max, key, value)
    for name, seconds in local.phase_seconds.items():
        state.phase_seconds[name] += seconds
    for split in _SPLITS:
        state.anchor_counts[split] += len(local.anchors[split])
        for key in state.config.grid_keys:
            source = local.cells[(split, key)]
            target = state.cells[(split, key)]
            target.edge_count += source.edge_count
            target.cancel_with_any_candidate_count += len(source.cancel_counts)
            target.edges_per_cancel_counts.update(
                Counter(int(value) for value in source.cancel_counts.values())
            )
            target.lane_counts.update(source.lane_counts)
            target.sequence_counts.update(source.sequence_counts)
            target.quantity_reference_counts.update(
                source.quantity_reference_counts
            )
            target.margin_values.extend(
                float(winner.top[0] - winner.second[0])
                for winner in source.winners.values()
                if winner.top is not None and winner.second is not None
            )
            target.breakdown_edges.update(source.breakdown_edges)
            target.breakdown_cancel_counts.update(
                {
                    dimension: len(anchors)
                    for dimension, anchors in source.breakdown_cancels.items()
                }
            )
            target.days_with_candidates.update(
                str(anchor[0]) for anchor in source.cancel_counts
            )
            agreements, comparisons = _adjacent_agreement_counts(
                local,
                split=split,
                key=key,
            )
            target.adjacent_agreements += agreements
            target.adjacent_comparisons += comparisons
    state.anchor_dimension_counts.update(
        {
            dimension: len(anchors)
            for dimension, anchors in local.anchor_dimensions.items()
        }
    )
    state.peak_rss_bytes = max(state.peak_rss_bytes, _current_rss_bytes())


def _finish(state: _CalibrationState) -> CandidateGateCalibrationResult:
    adjacent = {
        (split, key): _adjacent_agreement(state, split=split, key=key)
        for split in _SPLITS
        for key in state.config.grid_keys
    }
    rows: list[dict[str, object]] = []
    for key in state.config.grid_keys:
        selection = _cell_metrics(
            state,
            split="selection",
            key=key,
            adjacent_agreement=adjacent[("selection", key)],
        )
        stability = _cell_metrics(
            state,
            split="stability",
            key=key,
            adjacent_agreement=adjacent[("stability", key)],
        )
        row: dict[str, object] = {
            "schema_version": CANDIDATE_GATE_CALIBRATION_SCHEMA_VERSION,
            "quantity_gate_fraction": key.quantity_gate_fraction,
            "limit_price_gate_ticks": key.limit_price_gate_ticks,
            **selection,
            **{f"stability_{name}": value for name, value in stability.items()},
        }
        rows.append(row)
    return _assemble_result(state, rows)


def _finish_compact(
    state: _CompactCalibrationState,
) -> CandidateGateCalibrationResult:
    rows: list[dict[str, object]] = []
    for key in state.config.grid_keys:
        selection = _compact_cell_metrics(
            state,
            split="selection",
            key=key,
        )
        stability = _compact_cell_metrics(
            state,
            split="stability",
            key=key,
        )
        rows.append(
            {
                "schema_version": CANDIDATE_GATE_CALIBRATION_SCHEMA_VERSION,
                "quantity_gate_fraction": key.quantity_gate_fraction,
                "limit_price_gate_ticks": key.limit_price_gate_ticks,
                **selection,
                **{
                    f"stability_{name}": value
                    for name, value in stability.items()
                },
            }
        )
    return _assemble_result(
        state,
        rows,
        summary_extra={
            "aggregation_mode": "partition_compact",
            "candidate_files_processed": state.candidate_files_processed,
            "process_workers": state.process_workers,
            "candidate_partitions_processed": (
                state.candidate_partitions_processed
            ),
            "peak_partition_rows": state.peak_partition_rows,
            "retained_global_winner_anchor_count": 0,
        },
    )


def _assemble_result(
    state: _CalibrationState | _CompactCalibrationState,
    rows: Sequence[Mapping[str, object]],
    *,
    summary_extra: Mapping[str, object] | None = None,
) -> CandidateGateCalibrationResult:
    matrix = pd.DataFrame(rows).sort_values(
        ["quantity_gate_fraction", "limit_price_gate_ticks"],
        kind="mergesort",
    ).reset_index(drop=True)
    frontier_keys = _pareto_frontier(matrix)
    knee = _select_knee(matrix, frontier_keys)
    frontier_set = {
        (key.quantity_gate_fraction, key.limit_price_gate_ticks)
        for key in frontier_keys
    }
    matrix["pareto_frontier"] = [
        (float(row.quantity_gate_fraction), int(row.limit_price_gate_ticks))
        in frontier_set
        for row in matrix.itertuples(index=False)
    ]
    matrix["knee_recommended"] = (
        matrix["quantity_gate_fraction"].eq(knee.quantity_gate_fraction)
        & matrix["limit_price_gate_ticks"].eq(knee.limit_price_gate_ticks)
    )
    knee_row = matrix.loc[matrix["knee_recommended"]].iloc[0]
    stability_checks = _stability_checks(state, knee_row)
    status = "freezable" if all(stability_checks.values()) else "not_freezable"
    matrix["recommendation_status"] = np.where(
        matrix["knee_recommended"], status, "not_selected"
    )
    summary: dict[str, object] = {
        "schema_version": CANDIDATE_GATE_CALIBRATION_SCHEMA_VERSION,
        "recommendation_status": status,
        "recommended_quantity_gate_fraction": knee.quantity_gate_fraction,
        "recommended_limit_price_gate_ticks": knee.limit_price_gate_ticks,
        "selection_dates": list(state.config.selection_dates),
        "stability_dates": list(state.config.stability_dates),
        "quantity_grid": list(state.config.quantity_grid),
        "price_grid": list(state.config.price_grid),
        "grid_cell_count": len(matrix),
        "pareto_frontier": [
            {
                "quantity_gate_fraction": key.quantity_gate_fraction,
                "limit_price_gate_ticks": key.limit_price_gate_ticks,
            }
            for key in frontier_keys
        ],
        "stability_checks": stability_checks,
        "candidate_hash": state.candidate_hash,
        "source_pair_schema_version": PAIR_CANDIDATE_SCHEMA_VERSION,
        "source_pair_fingerprint_version": (
            PAIR_CANDIDATE_FINGERPRINT_VERSION_V4
        ),
        "price_unit_semantics": "normalized_quote_tick_v1",
        "quote_metadata_hashes": sorted(
            dict(identity).get("quote_metadata_hash", "")
            for identity in state.source_identities
        ),
        "quote_tick_source_identities": [
            dict(identity) for identity in sorted(state.source_identities)
        ],
        "candidate_rows_seen": state.rows_seen,
        "candidate_rows_in_calibration_window": state.rows_in_window,
        "special_lane_fraction": (
            state.special_rows / state.rows_in_window
            if state.rows_in_window
            else 0.0
        ),
        "phase_seconds": dict(state.phase_seconds),
        "peak_rss_bytes": state.peak_rss_bytes,
        "return_labels_read": False,
        "placebo_read": False,
        "randomness_used": False,
        "parameters_frozen": False,
        "price_cage_stratification": _price_cage_summary(state),
        **dict(summary_extra or {}),
    }
    report = _render_report(matrix, summary)
    return CandidateGateCalibrationResult(
        matrix=matrix,
        summary=summary,
        report_markdown=report,
    )


def _price_cage_summary(
    state: _CalibrationState | _CompactCalibrationState,
) -> dict[str, object]:
    bins = ("0", "1", "2", "3", "4", "5", "6-10", "11+", "non_integral")
    strata: list[dict[str, object]] = []
    identities = sorted(
        {
            (layer, branch, price_gate)
            for layer, branch, price_gate, _metric in state.price_cage_strata
        }
    )
    for layer, branch, price_gate in identities:
        prefix = (layer, branch, price_gate)
        checked = int(state.price_cage_strata[(*prefix, "checked")])
        accepted = int(state.price_cage_strata[(*prefix, "accepted")])
        within = int(
            state.price_cage_strata[(*prefix, "base_gap_within_cage")]
        )
        above = int(
            state.price_cage_strata[(*prefix, "base_gap_above_cage")]
        )
        range_key = (layer, branch)
        strata.append(
            {
                "base_price_layer": layer,
                "price_cage_branch": branch,
                "limit_price_gate_ticks": int(price_gate),
                "two_percent_ticks_min": state.price_cage_two_percent_min.get(
                    range_key
                ),
                "two_percent_ticks_max": state.price_cage_two_percent_max.get(
                    range_key
                ),
                "checked_count": checked,
                "accepted_count": accepted,
                "rejected_count": checked - accepted,
                "base_gap_within_cage_count": within,
                "base_gap_above_cage_count": above,
                "conserved": (
                    0 <= accepted <= checked and within + above == checked
                ),
            }
        )
    checked_at_first_gate = sum(
        row["checked_count"]
        for row in strata
        if row["limit_price_gate_ticks"] == state.config.price_grid[0]
    )
    all_conserved = bool(strata) and all(
        row["conserved"] is True for row in strata
    )
    evidence_complete = (
        state.price_cage_evidence_missing_count == 0
        and checked_at_first_gate > 0
        and all_conserved
    )
    return {
        "schema_version": "price_cage_stratification_v1",
        "status": "complete" if evidence_complete else "incomplete",
        "rule_clauses": ["3.3.16", "3.3.18"],
        "base_price_layers_yuan": ["<5", "5-10", "10-20", ">=20"],
        "price_grid_ticks": list(state.config.price_grid),
        "replacement_old_tick_distance_histogram": {
            name: int(state.price_distance_tick_counts.get(name, 0))
            for name in bins
        },
        "replacement_base_adverse_gap_tick_histogram": {
            name: int(state.base_gap_tick_counts.get(name, 0))
            for name in bins
        },
        "pair_distance_gt5_count": int(
            state.price_distance_tick_counts.get("6-10", 0)
            + state.price_distance_tick_counts.get("11+", 0)
        ),
        "pair_distance_gt10_count": int(
            state.price_distance_tick_counts.get("11+", 0)
        ),
        "evidence_missing_count": int(
            state.price_cage_evidence_missing_count
        ),
        "strata": strata,
        "all_strata_conserved": all_conserved,
        "interpretation_status": "interpretation_unresolved",
        "interpretation_reason": (
            "descriptive rule-boundary evidence does not by itself establish "
            "that Xp convergence was caused by the exchange price cage"
        ),
    }


def _cell_metrics(
    state: _CalibrationState,
    *,
    split: str,
    key: GridKey,
    adjacent_agreement: float,
) -> dict[str, object]:
    accumulator = state.cells[(split, key)]
    anchor_count = len(state.anchors[split])
    counts = np.asarray(list(accumulator.cancel_counts.values()), dtype=np.float64)
    padded = np.zeros(anchor_count, dtype=np.float64)
    if counts.size:
        padded[: counts.size] = counts
    margins = [
        winner.top[0] - winner.second[0]
        for winner in accumulator.winners.values()
        if winner.top is not None and winner.second is not None
    ]
    breakdown: list[dict[str, object]] = []
    for dimension in sorted(accumulator.breakdown_edges):
        day, liquidity, sequence, lane = dimension
        dimension_anchors = state.anchor_dimensions[dimension]
        accepted_anchors = accumulator.breakdown_cancels[dimension]
        breakdown.append(
            {
                "date": day,
                "liquidity_group": liquidity,
                "sequence_mode": sequence,
                "price_lane": lane,
                "cancel_anchor_count": len(dimension_anchors),
                "cancel_with_any_candidate_count": len(accepted_anchors),
                "candidate_coverage": (
                    len(accepted_anchors) / len(dimension_anchors)
                    if dimension_anchors
                    else 0.0
                ),
                "accepted_edge_count": int(accumulator.breakdown_edges[dimension]),
            }
        )
    return {
        "cancel_anchor_count": anchor_count,
        "cancel_with_any_candidate_count": len(accumulator.cancel_counts),
        "candidate_coverage": (
            len(accumulator.cancel_counts) / anchor_count if anchor_count else 0.0
        ),
        "accepted_edge_count": accumulator.edge_count,
        "edges_per_cancel_mean": float(padded.mean()) if padded.size else 0.0,
        "edges_per_cancel_p50": _quantile(padded, 0.50),
        "edges_per_cancel_p95": _quantile(padded, 0.95),
        "edges_per_cancel_p99": _quantile(padded, 0.99),
        "edges_per_cancel_max": float(padded.max()) if padded.size else 0.0,
        "limit_lane_edge_count": int(accumulator.lane_counts["limit_tick"]),
        "special_lane_edge_count": int(
            accumulator.lane_counts["special_or_marketable"]
        ),
        "cancel_first_edge_count": int(
            accumulator.sequence_counts["cancel_first"]
        ),
        "replace_first_edge_count": int(
            accumulator.sequence_counts["replace_first"]
        ),
        "qty_reference_cancelled_count": int(
            accumulator.quantity_reference_counts["cancelled"]
        ),
        "qty_reference_residual_count": int(
            accumulator.quantity_reference_counts["residual"]
        ),
        "local_best_top1_top2_margin_p50": _quantile(
            np.asarray(margins, dtype=np.float64), 0.50
        ),
        "local_best_top1_top2_margin_p10": _quantile(
            np.asarray(margins, dtype=np.float64), 0.10
        ),
        "adjacent_grid_top1_agreement": adjacent_agreement,
        "breakdowns_json": json.dumps(
            breakdown, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ),
        **state.phase_seconds,
        "peak_rss_bytes": state.peak_rss_bytes,
    }


def _compact_cell_metrics(
    state: _CompactCalibrationState,
    *,
    split: str,
    key: GridKey,
) -> dict[str, object]:
    accumulator = state.cells[(split, key)]
    anchor_count = int(state.anchor_counts[split])
    accepted_count = int(accumulator.cancel_with_any_candidate_count)
    zero_count = max(0, anchor_count - accepted_count)
    margins = np.frombuffer(accumulator.margin_values, dtype=np.float64)
    breakdown: list[dict[str, object]] = []
    for dimension in sorted(accumulator.breakdown_edges):
        day, liquidity, sequence, lane = dimension
        dimension_anchors = int(state.anchor_dimension_counts[dimension])
        accepted_anchors = int(
            accumulator.breakdown_cancel_counts[dimension]
        )
        breakdown.append(
            {
                "date": day,
                "liquidity_group": liquidity,
                "sequence_mode": sequence,
                "price_lane": lane,
                "cancel_anchor_count": dimension_anchors,
                "cancel_with_any_candidate_count": accepted_anchors,
                "candidate_coverage": (
                    accepted_anchors / dimension_anchors
                    if dimension_anchors
                    else 0.0
                ),
                "accepted_edge_count": int(
                    accumulator.breakdown_edges[dimension]
                ),
            }
        )
    adjacent_agreement = (
        accumulator.adjacent_agreements / accumulator.adjacent_comparisons
        if accumulator.adjacent_comparisons
        else 0.0
    )
    return {
        "cancel_anchor_count": anchor_count,
        "cancel_with_any_candidate_count": accepted_count,
        "candidate_coverage": (
            accepted_count / anchor_count if anchor_count else 0.0
        ),
        "accepted_edge_count": accumulator.edge_count,
        "edges_per_cancel_mean": (
            accumulator.edge_count / anchor_count if anchor_count else 0.0
        ),
        "edges_per_cancel_p50": _counter_quantile(
            accumulator.edges_per_cancel_counts, zero_count, 0.50
        ),
        "edges_per_cancel_p95": _counter_quantile(
            accumulator.edges_per_cancel_counts, zero_count, 0.95
        ),
        "edges_per_cancel_p99": _counter_quantile(
            accumulator.edges_per_cancel_counts, zero_count, 0.99
        ),
        "edges_per_cancel_max": float(
            max(accumulator.edges_per_cancel_counts, default=0)
        ),
        "limit_lane_edge_count": int(accumulator.lane_counts["limit_tick"]),
        "special_lane_edge_count": int(
            accumulator.lane_counts["special_or_marketable"]
        ),
        "cancel_first_edge_count": int(
            accumulator.sequence_counts["cancel_first"]
        ),
        "replace_first_edge_count": int(
            accumulator.sequence_counts["replace_first"]
        ),
        "qty_reference_cancelled_count": int(
            accumulator.quantity_reference_counts["cancelled"]
        ),
        "qty_reference_residual_count": int(
            accumulator.quantity_reference_counts["residual"]
        ),
        "local_best_top1_top2_margin_p50": _quantile(margins, 0.50),
        "local_best_top1_top2_margin_p10": _quantile(margins, 0.10),
        "adjacent_grid_top1_agreement": adjacent_agreement,
        "breakdowns_json": json.dumps(
            breakdown, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ),
        **state.phase_seconds,
        "peak_rss_bytes": state.peak_rss_bytes,
    }


def _pareto_frontier(matrix: pd.DataFrame) -> tuple[GridKey, ...]:
    points = [
        (
            GridKey(
                float(row.quantity_gate_fraction),
                int(row.limit_price_gate_ticks),
            ),
            float(row.candidate_coverage),
            math.log1p(float(row.edges_per_cancel_mean)),
        )
        for row in matrix.itertuples(index=False)
    ]
    frontier: list[tuple[GridKey, float, float]] = []
    for key, coverage, cost in points:
        dominated = any(
            other_coverage >= coverage
            and other_cost <= cost
            and (other_coverage > coverage or other_cost < cost)
            for other_key, other_coverage, other_cost in points
            if other_key != key
        )
        if not dominated:
            frontier.append((key, coverage, cost))
    return tuple(
        item[0]
        for item in sorted(
            frontier,
            key=lambda item: (item[2], item[0].quantity_gate_fraction, item[0].limit_price_gate_ticks),
        )
    )


def _select_knee(matrix: pd.DataFrame, frontier: Sequence[GridKey]) -> GridKey:
    if not frontier:
        raise RuntimeError("candidate-gate Pareto frontier is empty")
    rows = {
        GridKey(float(row.quantity_gate_fraction), int(row.limit_price_gate_ticks)): row
        for row in matrix.itertuples(index=False)
    }
    if len(frontier) <= 2:
        return min(
            frontier,
            key=lambda key: (
                key.quantity_gate_fraction,
                key.limit_price_gate_ticks,
                -float(rows[key].adjacent_grid_top1_agreement),
            ),
        )
    costs = np.asarray(
        [math.log1p(float(rows[key].edges_per_cancel_mean)) for key in frontier]
    )
    coverage = np.asarray(
        [float(rows[key].candidate_coverage) for key in frontier]
    )
    normalized_cost = _normalize(costs)
    normalized_coverage = _normalize(coverage)
    start = np.array([normalized_cost[0], normalized_coverage[0]])
    end = np.array([normalized_cost[-1], normalized_coverage[-1]])
    segment = end - start
    denominator = float(np.linalg.norm(segment))
    distances: list[float] = []
    for cost, value in zip(normalized_cost, normalized_coverage, strict=True):
        point = np.array([cost, value])
        distance = (
            float(
                abs(
                    segment[0] * (point - start)[1]
                    - segment[1] * (point - start)[0]
                )
            )
            / denominator
            if denominator > 0.0
            else 0.0
        )
        distances.append(distance)
    best_distance = max(distances)
    candidates = [
        key
        for key, distance in zip(frontier, distances, strict=True)
        if math.isclose(distance, best_distance, rel_tol=1e-12, abs_tol=1e-12)
    ]
    return min(
        candidates,
        key=lambda key: (
            key.quantity_gate_fraction,
            key.limit_price_gate_ticks,
            -float(rows[key].adjacent_grid_top1_agreement),
        ),
    )


def _stability_checks(
    state: _CalibrationState | _CompactCalibrationState,
    knee_row: pd.Series,
) -> dict[str, bool]:
    selection_coverage = float(knee_row["candidate_coverage"])
    stability_coverage = float(knee_row["stability_candidate_coverage"])
    selection_cost = float(knee_row["edges_per_cancel_mean"])
    stability_cost = float(knee_row["stability_edges_per_cancel_mean"])
    ratio = stability_cost / selection_cost if selection_cost > 0.0 else math.inf
    key = GridKey(
        float(knee_row["quantity_gate_fraction"]),
        int(knee_row["limit_price_gate_ticks"]),
    )
    accumulator = state.cells[("stability", key)]
    if isinstance(accumulator, _CompactCellAccumulator):
        daily_nonzero = all(
            day in accumulator.days_with_candidates
            for day in state.config.stability_dates
        )
    else:
        daily_nonzero = all(
            any(anchor[0] == day for anchor in accumulator.cancel_counts)
            for day in state.config.stability_dates
        )
    return {
        "coverage_difference_within_0_05": (
            abs(selection_coverage - stability_coverage) <= 0.05
        ),
        "edges_per_cancel_ratio_within_0_5_2_0": 0.5 <= ratio <= 2.0,
        "adjacent_grid_top1_agreement_at_least_0_90": (
            float(knee_row["stability_adjacent_grid_top1_agreement"]) >= 0.90
        ),
        "each_stability_day_has_nonzero_coverage": daily_nonzero,
    }


def _adjacent_agreement(
    state: _CalibrationState, *, split: str, key: GridKey
) -> float:
    agreements, comparisons = _adjacent_agreement_counts(
        state,
        split=split,
        key=key,
    )
    return agreements / comparisons if comparisons else 0.0


def _adjacent_agreement_counts(
    state: _CalibrationState,
    *,
    split: str,
    key: GridKey,
) -> tuple[int, int]:
    quantity_index = state.config.quantity_grid.index(key.quantity_gate_fraction)
    price_index = state.config.price_grid.index(key.limit_price_gate_ticks)
    neighbors: list[GridKey] = []
    for delta_quantity, delta_price in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        next_quantity = quantity_index + delta_quantity
        next_price = price_index + delta_price
        if (
            0 <= next_quantity < len(state.config.quantity_grid)
            and 0 <= next_price < len(state.config.price_grid)
        ):
            neighbors.append(
                GridKey(
                    state.config.quantity_grid[next_quantity],
                    state.config.price_grid[next_price],
                )
            )
    current = state.cells[(split, key)].winners
    agreements = 0
    comparisons = 0
    for neighbor in neighbors:
        other = state.cells[(split, neighbor)].winners
        for anchor in set(current).intersection(other):
            current_top = current[anchor].top
            other_top = other[anchor].top
            if current_top is None or other_top is None:
                continue
            comparisons += 1
            agreements += int(current_top[2] == other_top[2])
    return agreements, comparisons


def _normalize_frame(frame: pd.DataFrame) -> pd.DataFrame:
    validate_gate_calibration_columns(frame.columns)
    work = frame.loc[:, [*GATE_CALIBRATION_COLUMNS, *[
        column for column in GATE_CALIBRATION_OPTIONAL_COLUMNS if column in frame
    ]]].copy()
    work["date"] = pd.to_datetime(work["date"], errors="coerce").dt.date.astype(str)
    if work["date"].eq("NaT").any():
        raise ValueError("candidate table contains invalid dates")
    work["code"] = work["code"].astype(str).str.zfill(6)
    for column in (
        "cancel_order_id",
        "cancel_seq",
        "replacement_order_id",
        "replacement_submit_seq",
    ):
        numeric = pd.to_numeric(work[column], errors="coerce")
        if numeric.isna().any():
            raise ValueError(f"candidate table contains invalid {column}")
        work[column] = numeric.astype(np.int64)
    for column in (
        "qty_gate_distance_fraction",
        "price_gate_distance_ticks",
        "abs_delta_t_seconds",
        "abs_delta_event_count",
    ):
        work[column] = pd.to_numeric(work[column], errors="coerce")
    if not bool(
        work["sequence_mode"]
        .astype(str)
        .isin({"cancel_first", "replace_first"})
        .all()
    ):
        raise ValueError("candidate table contains unsupported sequence_mode")
    if not set(work["price_gate_lane"].dropna().astype(str)).issubset(_PRICE_LANES):
        raise ValueError("candidate table contains unsupported price_gate_lane")
    if not set(work["qty_reference_selected"].dropna().astype(str)).issubset(
        _QUANTITY_REFERENCES
    ):
        raise ValueError("candidate table contains unsupported qty_reference_selected")
    if "liquidity_group" not in work:
        work["liquidity_group"] = "unknown"
    else:
        work["liquidity_group"] = work["liquidity_group"].fillna("unknown").astype(str)
    return work


def _update_candidate_hash(state: _CalibrationState, frame: pd.DataFrame) -> None:
    hash_columns = sorted(GATE_CALIBRATION_COLUMNS)
    row_hashes = pd.util.hash_pandas_object(
        frame.loc[:, hash_columns], index=False
    ).to_numpy(dtype=np.uint64)
    if not row_hashes.size:
        return
    state.hash_count += int(row_hashes.size)
    state.hash_sum = (
        state.hash_sum + int(row_hashes.sum(dtype=np.uint64))
    ) & ((1 << 64) - 1)
    state.hash_xor ^= int(np.bitwise_xor.reduce(row_hashes))


def _source_identity_token(
    identities: set[tuple[tuple[str, str], ...]],
) -> str:
    return json.dumps(
        [dict(identity) for identity in sorted(identities)],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _read_candidate_source_identities(
    parquet: pq.ParquetFile,
    *,
    required: bool,
) -> tuple[tuple[tuple[str, str], ...], ...]:
    file_metadata = parquet.metadata.metadata or {}
    payloads: list[Mapping[str, object]] = []
    bucket_payload = file_metadata.get(b"sirui_gate_source_identities")
    if bucket_payload is not None:
        decoded = json.loads(bucket_payload.decode("utf-8"))
        if not isinstance(decoded, Mapping):
            raise ValueError("gate day-bucket source identities are invalid")
        for code, value in decoded.items():
            if not isinstance(value, Mapping):
                raise ValueError("gate day-bucket source identity is invalid")
            payloads.append({**dict(value), "code": str(code).zfill(6)})
    fragment_payload = file_metadata.get(b"sirui_derived_fragment")
    if fragment_payload is not None:
        decoded = json.loads(fragment_payload.decode("utf-8"))
        metadata = decoded.get("metadata") if isinstance(decoded, Mapping) else None
        if not isinstance(metadata, Mapping):
            raise ValueError("gate calibration fragment metadata is invalid")
        payloads.append(dict(metadata))
    if not payloads:
        if required:
            raise ValueError("gate calibration source quote identity is missing")
        return ()
    identities: list[tuple[tuple[str, str], ...]] = []
    for metadata in payloads:
        required_keys = set(FORMAL_PRICE_IDENTITY_KEYS) | {
            "source_pair_schema_version",
            "source_pair_fingerprint_version",
        }
        missing = sorted(required_keys - set(metadata))
        if missing:
            raise ValueError(
                f"gate calibration source identity is missing: {missing}"
            )
        if metadata.get("source_pair_schema_version") != (
            PAIR_CANDIDATE_SCHEMA_VERSION
        ):
            raise ValueError("gate calibration source pair schema mismatch")
        if metadata.get("source_pair_fingerprint_version") != (
            PAIR_CANDIDATE_FINGERPRINT_VERSION_V4
        ):
            raise ValueError("gate calibration source fingerprint mismatch")
        if metadata.get("pair_candidate_fingerprint_version") != (
            PAIR_CANDIDATE_FINGERPRINT_VERSION_V4
        ):
            raise ValueError("gate calibration candidate fingerprint mismatch")
        identity_keys = (
            *FORMAL_PRICE_IDENTITY_KEYS,
            "source_pair_schema_version",
            "source_pair_fingerprint_version",
        )
        identities.append(
            tuple(
                (key, str(metadata[key]))
                for key in identity_keys
            )
        )
    return tuple(sorted(set(identities)))


def _batch_frame(batch: pa.RecordBatch | pa.Table | pd.DataFrame) -> pd.DataFrame:
    if isinstance(batch, pd.DataFrame):
        validate_gate_calibration_columns(batch.columns)
        return batch
    if isinstance(batch, pa.RecordBatch):
        validate_gate_calibration_columns(batch.schema.names)
        return pa.Table.from_batches([batch]).to_pandas()
    if isinstance(batch, pa.Table):
        validate_gate_calibration_columns(batch.schema.names)
        return batch.to_pandas()
    raise TypeError("candidate batch must be a pandas or Arrow table/batch")


def _structural_quality(
    *,
    wall_distance: float,
    event_distance: float,
    quantity_distance: float,
    price_distance: float,
    quantity_gate: float,
    price_gate: int,
) -> float:
    wall = max(wall_distance, 0.0) if math.isfinite(wall_distance) else math.inf
    event = max(event_distance, 0.0) if math.isfinite(event_distance) else math.inf
    quantity_scale = max(quantity_gate, np.finfo(np.float64).eps)
    price_scale = max(float(price_gate), 1.0)
    return math.exp(
        -wall / 3.0
        -event / 1000.0
        -quantity_distance / quantity_scale
        -price_distance / price_scale
    )


def _winner_sort_key(
    item: tuple[float, tuple[object, ...], int]
) -> tuple[object, ...]:
    return (-item[0], *item[1], item[2])


def _validated_dates(values: Sequence[str], name: str) -> tuple[str, ...]:
    parsed = tuple(pd.Timestamp(value).date().isoformat() for value in values)
    if len(set(parsed)) != len(parsed):
        raise ValueError(f"{name} must contain unique dates")
    return parsed


def _quantile(values: np.ndarray, quantile: float) -> float:
    finite = values[np.isfinite(values)]
    return float(np.quantile(finite, quantile)) if finite.size else math.nan


def _counter_quantile(
    counts: Mapping[int, int],
    zero_count: int,
    quantile: float,
) -> float:
    frequencies = Counter(
        {
            int(value): int(frequency)
            for value, frequency in counts.items()
            if int(frequency) > 0
        }
    )
    if zero_count > 0:
        frequencies[0] += int(zero_count)
    total = sum(frequencies.values())
    if total <= 0:
        return math.nan
    position = (total - 1) * float(quantile)
    lower_rank = int(math.floor(position))
    upper_rank = int(math.ceil(position))

    def value_at(rank: int) -> float:
        cumulative = 0
        for value, frequency in sorted(frequencies.items()):
            cumulative += frequency
            if rank < cumulative:
                return float(value)
        raise RuntimeError("weighted quantile rank exceeds the distribution")

    lower = value_at(lower_rank)
    upper = value_at(upper_rank)
    weight = position - lower_rank
    return lower + (upper - lower) * weight


def _normalize(values: np.ndarray) -> np.ndarray:
    minimum = float(values.min())
    maximum = float(values.max())
    if math.isclose(minimum, maximum):
        return np.zeros_like(values)
    return (values - minimum) / (maximum - minimum)


def _current_rss_bytes() -> int:
    try:
        import psutil

        return int(psutil.Process().memory_info().rss)
    except (ImportError, OSError):
        return 0


def _render_report(
    matrix: pd.DataFrame, summary: Mapping[str, object]
) -> str:
    lines = [
        "# Candidate Gate Calibration Report",
        "",
        f"- Schema: `{summary['schema_version']}`",
        f"- Selection dates: {', '.join(summary['selection_dates'])}",
        f"- Stability dates: {', '.join(summary['stability_dates'])}",
        f"- Candidate hash: `{summary['candidate_hash']}`",
        f"- Recommendation status: **{summary['recommendation_status']}**",
        (
            "- Knee recommendation (not frozen): "
            f"`Xq={summary['recommended_quantity_gate_fraction']}`, "
            f"`Xp={summary['recommended_limit_price_gate_ticks']}` ticks"
        ),
        f"- Special/marketable lane fraction: {float(summary['special_lane_fraction']):.6f}",
        "- Labels/returns read: **no**",
        "- Placebo/nonrandom artifacts read: **no**",
        "- Randomness or permutations used: **no**",
        "- Parameters frozen: **no — explicit user approval is still required**",
        "",
        "## 6×6 matrix",
        "",
        "| Xq | Xp ticks | selection coverage | selection edges/cancel | stability coverage | stability edges/cancel | adjacent agreement | Pareto | Knee |",
        "|---:|---:|---:|---:|---:|---:|---:|:---:|:---:|",
    ]
    for row in matrix.itertuples(index=False):
        lines.append(
            "| "
            f"{row.quantity_gate_fraction:.2f} | {row.limit_price_gate_ticks} | "
            f"{row.candidate_coverage:.6f} | {row.edges_per_cancel_mean:.6f} | "
            f"{row.stability_candidate_coverage:.6f} | "
            f"{row.stability_edges_per_cancel_mean:.6f} | "
            f"{row.stability_adjacent_grid_top1_agreement:.6f} | "
            f"{'yes' if row.pareto_frontier else 'no'} | "
            f"{'yes' if row.knee_recommended else 'no'} |"
        )
    cage = summary["price_cage_stratification"]
    lines.extend(
        [
            "",
            "## Exchange price-cage stratification",
            "",
            f"- Evidence status: **{cage['status']}**",
            (
                "- Rule clauses: "
                + ", ".join(str(value) for value in cage["rule_clauses"])
            ),
            (
                "- Replacement/old ordinary tick-distance histogram: `"
                + json.dumps(
                    cage["replacement_old_tick_distance_histogram"],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "`"
            ),
            (
                "- Replacement/base adverse-gap tick histogram: `"
                + json.dumps(
                    cage["replacement_base_adverse_gap_tick_histogram"],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "`"
            ),
            (
                "- Interpretation: **"
                f"{cage['interpretation_status']}** — "
                f"{cage['interpretation_reason']}"
            ),
            "",
            "| Base price layer | Cage branch | Xp ticks | 2% ticks min | 2% ticks max | checked | accepted | rejected | base gap above cage | conserved |",
            "|:---|:---|---:|---:|---:|---:|---:|---:|---:|:---:|",
        ]
    )
    for row in cage["strata"]:
        lines.append(
            "| "
            f"{row['base_price_layer']} | {row['price_cage_branch']} | "
            f"{row['limit_price_gate_ticks']} | "
            f"{float(row['two_percent_ticks_min']):.6f} | "
            f"{float(row['two_percent_ticks_max']):.6f} | "
            f"{row['checked_count']} | {row['accepted_count']} | "
            f"{row['rejected_count']} | "
            f"{row['base_gap_above_cage_count']} | "
            f"{'yes' if row['conserved'] else 'no'} |"
        )
    lines.extend(
        [
            "",
            "## Stability checks",
            "",
            *[
                f"- {name}: {'PASS' if passed else 'FAIL'}"
                for name, passed in summary["stability_checks"].items()
            ],
            "",
            "## Stage timing",
            "",
            *[
                f"- {name}: {float(seconds):.6f}s"
                for name, seconds in summary["phase_seconds"].items()
            ],
            "",
            "> NOT FROZEN: this report recommends a deterministic gate cell but does not authorize a frozen parameter bundle or evaluation-period run.",
            "",
        ]
    )
    return "\n".join(lines)
