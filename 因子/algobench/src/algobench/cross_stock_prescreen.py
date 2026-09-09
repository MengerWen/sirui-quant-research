"""Single-day cross-stock synchronization prescreens for C3.2 and C3.3."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Sequence

import numpy as np
import pandas as pd

from .prescreen_random import random_index, seed_state

try:
    from numba import njit, prange
except ImportError:  # pragma: no cover - production environment includes Numba.
    njit = None
    prange = range


_REQUIRED = ("date", "channel_no", "seq", "code", "ts", "qty")


def _stable_radix_order_impl(keys: np.ndarray) -> np.ndarray:
    order = np.arange(len(keys), dtype=np.int64)
    temporary = np.empty(len(keys), dtype=np.int64)
    for shift in (0, 16, 32, 48):
        counts = np.zeros(1 << 16, dtype=np.int64)
        for position in order:
            counts[int((keys[position] >> np.uint64(shift)) & np.uint64(0xFFFF))] += 1
        total = 0
        for bucket in range(len(counts)):
            count = counts[bucket]
            counts[bucket] = total
            total += count
        for position in order:
            bucket = int(
                (keys[position] >> np.uint64(shift)) & np.uint64(0xFFFF)
            )
            temporary[counts[bucket]] = position
            counts[bucket] += 1
        swap = order
        order = temporary
        temporary = swap
    return order


_stable_radix_order = (
    njit(cache=True, nogil=True)(_stable_radix_order_impl)
    if njit is not None
    else _stable_radix_order_impl
)


@dataclass(frozen=True)
class SequenceLayout:
    codes: np.ndarray
    group_offsets: np.ndarray
    source_positions: np.ndarray
    date_ids: np.ndarray
    channel_ids: np.ndarray
    elapsed_ms: np.ndarray
    code_count: int


@dataclass(frozen=True)
class PairLayout:
    elapsed_us: np.ndarray
    stock_ids: np.ndarray
    quantities: np.ndarray
    quantity_order: np.ndarray
    quantity_offsets: np.ndarray
    quantity_values: np.ndarray
    stock_order: np.ndarray
    stock_offsets: np.ndarray
    stock_group_quantities: np.ndarray
    stock_count: int
    duration_us: int


def _require_orders(orders: pd.DataFrame) -> pd.DataFrame:
    missing = sorted(set(_REQUIRED).difference(orders.columns))
    if missing:
        raise ValueError(f"cross-stock orders are missing columns: {missing}")
    frame = orders.copy()
    frame["ts"] = pd.to_datetime(frame["ts"], errors="coerce")
    frame["seq"] = pd.to_numeric(frame["seq"], errors="coerce")
    frame["qty"] = pd.to_numeric(frame["qty"], errors="coerce")
    if frame[["ts", "seq", "qty"]].isna().any().any():
        raise ValueError("cross-stock orders contain invalid timestamps, seq, or qty")
    frame["code"] = frame["code"].astype(str).str.zfill(6)
    return frame


def prepare_sequence_layout(
    orders: pd.DataFrame,
    *,
    validate: bool = True,
) -> SequenceLayout:
    """Freeze the sequence ordering once for actual and all C3.2 nulls."""

    frame = _require_orders(orders) if validate else orders
    if not validate:
        missing = sorted(set(_REQUIRED).difference(frame.columns))
        if missing:
            raise ValueError(f"cross-stock orders are missing columns: {missing}")
    size = len(frame)
    source_positions = np.arange(size, dtype=np.int64)
    date_ids = pd.factorize(frame["date"], sort=True)[0].astype(np.int32, copy=False)
    channel_ids = pd.factorize(frame["channel_no"], sort=True)[0].astype(
        np.int32, copy=False
    )
    sequences = frame["seq"].to_numpy(dtype=np.int64, copy=False)
    sequence_min = int(sequences.min()) if size else 0
    sequence_span = int(sequences.max()) - sequence_min + 1 if size else 1
    channel_count = int(channel_ids.max()) + 1 if size else 1
    major = date_ids.astype(np.uint64) * np.uint64(channel_count) + channel_ids.astype(
        np.uint64
    )
    max_key = int(major.max()) * sequence_span + sequence_span - 1 if size else 0
    if max_key <= np.iinfo(np.uint64).max:
        keys = major * np.uint64(sequence_span) + (
            sequences - sequence_min
        ).astype(np.uint64)
        order = _stable_radix_order(keys)
    else:
        order = np.lexsort((source_positions, sequences, channel_ids, date_ids))
    ordered_dates = date_ids[order]
    ordered_channels = channel_ids[order]
    changes = np.flatnonzero(
        (ordered_dates[1:] != ordered_dates[:-1])
        | (ordered_channels[1:] != ordered_channels[:-1])
    ) + 1
    offsets = np.concatenate(
        (
            np.array([0], dtype=np.int64),
            changes.astype(np.int64, copy=False),
            np.array([size], dtype=np.int64),
        )
    )
    code_ids, labels = pd.factorize(frame["code"], sort=True)
    timestamp = pd.to_datetime(frame["ts"], errors="raise")
    elapsed_ms = (
        (timestamp - timestamp.dt.normalize()).dt.total_seconds() * 1000.0
    ).to_numpy()
    return SequenceLayout(
        codes=code_ids[order].astype(np.int32, copy=False),
        group_offsets=offsets,
        source_positions=source_positions[order],
        date_ids=ordered_dates,
        channel_ids=ordered_channels,
        elapsed_ms=elapsed_ms[order],
        code_count=len(labels),
    )


@dataclass(frozen=True)
class PairGroups:
    stock_time_order: np.ndarray
    quantity_order: np.ndarray
    quantity_offsets: np.ndarray
    quantity_values: np.ndarray
    stock_order: np.ndarray
    stock_offsets: np.ndarray
    stock_group_quantities: np.ndarray


def prepare_pair_groups(quantities, stock_ids, times, *, time_order=None):
    """Group validated integer arrays without changing their time or quantity units."""
    if not (len(quantities) == len(stock_ids) == len(times)):
        raise ValueError('pair grouping arrays must have equal length')
    if not len(times):
        empty = np.empty(0, dtype=np.int64)
        offsets = np.array([0], dtype=np.int64)
        return PairGroups(empty, empty, offsets, empty, empty, offsets, empty)
    base = np.argsort(times, kind='stable') if time_order is None else time_order
    quantity_order = base[np.argsort(quantities[base], kind='stable')]
    sorted_quantities = quantities[quantity_order]
    quantity_changes = np.flatnonzero(
        sorted_quantities[1:] != sorted_quantities[:-1]
    ) + 1
    quantity_offsets = np.concatenate(
        (
            np.array([0], dtype=np.int64),
            quantity_changes.astype(np.int64, copy=False),
            np.array([len(quantities)], dtype=np.int64),
        )
    )
    by_stock = base[np.argsort(stock_ids[base], kind='stable')]
    stock_order = by_stock[np.argsort(quantities[by_stock], kind='stable')]
    quantities_by_stock = quantities[stock_order]
    stocks_sorted = stock_ids[stock_order]
    stock_changes = np.flatnonzero(
        (quantities_by_stock[1:] != quantities_by_stock[:-1])
        | (stocks_sorted[1:] != stocks_sorted[:-1])
    ) + 1
    stock_offsets = np.concatenate(
        (
            np.array([0], dtype=np.int64),
            stock_changes.astype(np.int64, copy=False),
            np.array([len(quantities)], dtype=np.int64),
        )
    )
    return PairGroups(by_stock, quantity_order, quantity_offsets, sorted_quantities[quantity_offsets[:-1]],
        stock_order, stock_offsets, quantities_by_stock[stock_offsets[:-1]])


def prepare_pair_layout(
    orders: pd.DataFrame,
    *,
    window_start: str | pd.Timestamp,
    window_end: str | pd.Timestamp,
    validate: bool = True,
) -> PairLayout:
    """Freeze quantity/stock group orders once for C3.3 actual and nulls."""

    frame = _require_orders(orders) if validate else orders
    if not validate:
        missing = sorted(set(_REQUIRED).difference(frame.columns))
        if missing:
            raise ValueError(f"cross-stock orders are missing columns: {missing}")
    start = pd.Timestamp(window_start)
    end = pd.Timestamp(window_end)
    duration_us = int((end - start).total_seconds() * 1_000_000)
    timestamps = pd.to_datetime(frame["ts"], errors="raise")
    if duration_us <= 0 or not (timestamps.ge(start) & timestamps.lt(end)).all():
        raise ValueError("orders must fall inside a positive pair-analysis window")
    elapsed_us = (timestamps - start).to_numpy(dtype="timedelta64[us]").astype(
        np.int64
    )
    quantities = np.rint(frame["qty"].to_numpy(dtype=float)).astype(np.int64)
    stock_ids, labels = pd.factorize(frame["code"], sort=True)
    groups = prepare_pair_groups(quantities, stock_ids, elapsed_us)
    return PairLayout(
        elapsed_us=elapsed_us,
        stock_ids=stock_ids.astype(np.int64, copy=False),
        quantities=quantities,
        quantity_order=groups.quantity_order,
        quantity_offsets=groups.quantity_offsets,
        quantity_values=groups.quantity_values,
        stock_order=groups.stock_order,
        stock_offsets=groups.stock_offsets,
        stock_group_quantities=groups.stock_group_quantities,
        stock_count=len(labels),
        duration_us=duration_us,
    )


def _group_order_degrees_impl(times, sides, order, offsets, thresholds, degree, sign):
    for group in range(len(offsets) - 1):
        begin, end = offsets[group], offsets[group + 1]
        for window in range(len(thresholds)):
            left, right, buys, sells = begin, begin, 0, 0
            delta = thresholds[window]
            for position in range(begin, end):
                i = order[position]
                while right < end and times[order[right]] <= times[i] + delta:
                    side = sides[order[right]]
                    buys += int(side == 1)
                    sells += int(side == -1)
                    right += 1
                while left < right and times[order[left]] < times[i] - delta:
                    side = sides[order[left]]
                    buys -= int(side == 1)
                    sells -= int(side == -1)
                    left += 1
                if sides[i] == 1:
                    degree[window, 0, i] += sign * (buys - 1)
                    degree[window, 2, i] += sign * sells
                elif sides[i] == -1:
                    degree[window, 1, i] += sign * (sells - 1)
                    degree[window, 2, i] += sign * buys


_group_order_degrees = njit(cache=True, nogil=True)(_group_order_degrees_impl) if njit else _group_order_degrees_impl


def quantity_order_degrees(times, sides, groups, thresholds):
    """All-partner degree minus same-stock degree over the common pair groups."""
    if len(times) >= 2**31:
        raise ValueError('exact order degrees exceed int32 storage')
    degree = np.zeros((len(thresholds), 3, len(times)), dtype=np.int32)
    _group_order_degrees(times, sides, groups.quantity_order, groups.quantity_offsets, thresholds, degree, 1)
    _group_order_degrees(times, sides, groups.stock_order, groups.stock_offsets, thresholds, degree, -1)
    return degree


def _neighbor_kernel_impl(
    codes: np.ndarray,
    group_offsets: np.ndarray,
    k: int,
    code_count: int,
    include_codes: bool,
) -> tuple[np.ndarray, np.ndarray]:
    counts = np.zeros(len(codes), dtype=np.int64)
    neighbors = np.full(
        (len(codes), 2 * int(k) if include_codes else 0),
        -1,
        dtype=np.int32,
    )
    seen = np.zeros(int(code_count), dtype=np.int64)
    stamp = 0
    for group_position in range(len(group_offsets) - 1):
        group_start = int(group_offsets[group_position])
        group_end = int(group_offsets[group_position + 1])
        for position in range(group_start, group_end):
            stamp += 1
            own = int(codes[position])
            start = max(group_start, position - int(k))
            end = min(group_end, position + int(k) + 1)
            count = 0
            for neighbor_position in range(start, end):
                if neighbor_position == position:
                    continue
                candidate = int(codes[neighbor_position])
                if candidate == own or seen[candidate] == stamp:
                    continue
                seen[candidate] = stamp
                if include_codes:
                    neighbors[position, count] = candidate
                count += 1
            counts[position] = count
    return counts, neighbors


_neighbor_kernel = (
    njit(cache=True, nogil=True)(_neighbor_kernel_impl)
    if njit is not None
    else _neighbor_kernel_impl
)


def _neighbor_count_kernel_impl(
    codes: np.ndarray,
    group_offsets: np.ndarray,
    k: int,
    code_count: int,
) -> np.ndarray:
    """Count distinct neighboring stocks with one sliding pass per group."""

    counts = np.zeros(len(codes), dtype=np.int64)
    frequencies = np.zeros(int(code_count), dtype=np.int64)
    for group_position in range(len(group_offsets) - 1):
        group_start = int(group_offsets[group_position])
        group_end = int(group_offsets[group_position + 1])
        if group_start == group_end:
            continue
        window_end = min(group_end, group_start + int(k) + 1)
        distinct = 0
        for neighbor_position in range(group_start, window_end):
            candidate = int(codes[neighbor_position])
            if frequencies[candidate] == 0:
                distinct += 1
            frequencies[candidate] += 1
        counts[group_start] = distinct - 1
        for position in range(group_start + 1, group_end):
            remove_position = position - int(k) - 1
            if remove_position >= group_start:
                candidate = int(codes[remove_position])
                frequencies[candidate] -= 1
                if frequencies[candidate] == 0:
                    distinct -= 1
            add_position = position + int(k)
            if add_position < group_end:
                candidate = int(codes[add_position])
                if frequencies[candidate] == 0:
                    distinct += 1
                frequencies[candidate] += 1
            counts[position] = distinct - 1
        cleanup_start = max(group_start, group_end - int(k) - 1)
        for neighbor_position in range(cleanup_start, group_end):
            frequencies[int(codes[neighbor_position])] = 0
    return counts


_neighbor_count_kernel = (
    njit(cache=True, nogil=True)(_neighbor_count_kernel_impl)
    if njit is not None
    else _neighbor_count_kernel_impl
)


def _neighbor_histogram_kernel_impl(
    codes: np.ndarray,
    group_offsets: np.ndarray,
    widths: np.ndarray,
    code_count: int,
) -> np.ndarray:
    result = np.zeros((len(widths), 8), dtype=np.int64)
    for width_position in range(len(widths)):
        counts = _neighbor_count_kernel(
            codes,
            group_offsets,
            int(widths[width_position]),
            int(code_count),
        )
        for count in counts:
            if count <= 5:
                bucket = int(count)
            elif count <= 10:
                bucket = 6
            else:
                bucket = 7
            result[width_position, bucket] += 1
    return result


_neighbor_histogram_kernel = (
    njit(cache=True, nogil=True)(_neighbor_histogram_kernel_impl)
    if njit is not None
    else _neighbor_histogram_kernel_impl
)


def _pair_count_kernel_impl(
    qty_sorted: np.ndarray,
    time_sorted: np.ndarray,
    qty_by_stock: np.ndarray,
    stock_sorted: np.ndarray,
    time_by_stock: np.ndarray,
    unique_qty: np.ndarray,
    thresholds: np.ndarray,
) -> np.ndarray:
    """Count same-quantity pairs, excluding pairs from the same stock."""

    counts = np.zeros((len(unique_qty), len(thresholds)), dtype=np.int64)

    start = 0
    quantity_position = 0
    while start < len(qty_sorted):
        while unique_qty[quantity_position] < qty_sorted[start]:
            quantity_position += 1
        end = start + 1
        while end < len(qty_sorted) and qty_sorted[end] == qty_sorted[start]:
            end += 1
        for threshold_position in range(len(thresholds)):
            left = start
            pairs = 0
            threshold = thresholds[threshold_position]
            for right in range(start, end):
                while time_sorted[right] - time_sorted[left] > threshold:
                    left += 1
                pairs += right - left
            counts[quantity_position, threshold_position] = pairs
        quantity_position += 1
        start = end

    start = 0
    quantity_position = 0
    while start < len(qty_by_stock):
        while unique_qty[quantity_position] < qty_by_stock[start]:
            quantity_position += 1
        end = start + 1
        while (
            end < len(qty_by_stock)
            and qty_by_stock[end] == qty_by_stock[start]
            and stock_sorted[end] == stock_sorted[start]
        ):
            end += 1
        for threshold_position in range(len(thresholds)):
            left = start
            pairs = 0
            threshold = thresholds[threshold_position]
            for right in range(start, end):
                while time_by_stock[right] - time_by_stock[left] > threshold:
                    left += 1
                pairs += right - left
            counts[quantity_position, threshold_position] -= pairs
        start = end
    return counts


_pair_count_kernel = (
    njit(cache=True, nogil=True)(_pair_count_kernel_impl)
    if njit is not None
    else _pair_count_kernel_impl
)


def _sequence_null_histogram_kernel_impl(
    grouped_codes: np.ndarray,
    target_positions: np.ndarray,
    permutation_offsets: np.ndarray,
    channel_offsets: np.ndarray,
    seeds: np.ndarray,
    widths: np.ndarray,
    code_count: int,
) -> np.ndarray:
    result = np.zeros((len(seeds), len(widths) * 8), dtype=np.int64)
    for replicate in prange(len(seeds)):
        random_state = seed_state(int(seeds[replicate]))
        shuffled = grouped_codes.copy()
        for group_position in range(len(permutation_offsets) - 1):
            start = int(permutation_offsets[group_position])
            end = int(permutation_offsets[group_position + 1])
            for position in range(end - 1, start, -1):
                random_state, offset = random_index(
                    random_state, position - start + 1
                )
                other = start + offset
                temporary = shuffled[position]
                shuffled[position] = shuffled[other]
                shuffled[other] = temporary
        sequence_codes = np.empty(len(shuffled), dtype=np.int32)
        sequence_codes[target_positions] = shuffled
        for width_position in range(len(widths)):
            counts = _neighbor_count_kernel(
                sequence_codes,
                channel_offsets,
                int(widths[width_position]),
                int(code_count),
            )
            base = width_position * 8
            for count in counts:
                if count <= 5:
                    bucket = int(count)
                elif count <= 10:
                    bucket = 6
                else:
                    bucket = 7
                result[replicate, base + bucket] += 1
    return result


_sequence_null_histogram_kernel = (
    njit(cache=True, nogil=True, parallel=True)(_sequence_null_histogram_kernel_impl)
    if njit is not None
    else _sequence_null_histogram_kernel_impl
)


def _quantity_bucket(quantity: int, popular: np.ndarray) -> int:
    for position in range(len(popular)):
        if quantity == int(popular[position]):
            return position
    return len(popular) if quantity % 100 == 0 else len(popular) + 1


_quantity_bucket_kernel = (
    njit(cache=True, inline="always")(_quantity_bucket)
    if njit is not None
    else _quantity_bucket
)


def _shift_pair_histogram_kernel_impl(
    elapsed_us: np.ndarray,
    stock_ids: np.ndarray,
    quantity_order: np.ndarray,
    quantity_offsets: np.ndarray,
    quantity_values: np.ndarray,
    stock_order: np.ndarray,
    stock_offsets: np.ndarray,
    stock_group_quantities: np.ndarray,
    offsets_by_replicate: np.ndarray,
    duration_us: int,
    thresholds: np.ndarray,
    popular: np.ndarray,
) -> np.ndarray:
    bucket_count = len(popular) + 2
    result = np.zeros(
        (len(offsets_by_replicate), len(thresholds) * bucket_count),
        dtype=np.int64,
    )
    for replicate in prange(len(offsets_by_replicate)):
        shifted = np.empty(len(elapsed_us), dtype=np.int64)
        for position in range(len(elapsed_us)):
            shifted[position] = (
                elapsed_us[position]
                + offsets_by_replicate[replicate, stock_ids[position]]
            ) % duration_us

        for group_position in range(len(quantity_offsets) - 1):
            start = int(quantity_offsets[group_position])
            end = int(quantity_offsets[group_position + 1])
            quantity = int(quantity_values[group_position])
            times = np.empty(end - start, dtype=np.int64)
            for position in range(start, end):
                times[position - start] = shifted[quantity_order[position]]
            times.sort()
            bucket = _quantity_bucket_kernel(quantity, popular)
            for threshold_position in range(len(thresholds)):
                left = 0
                pairs = 0
                threshold = thresholds[threshold_position]
                for right in range(len(times)):
                    right_time = times[right]
                    while right_time - times[left] > threshold:
                        left += 1
                    pairs += right - left
                result[
                    replicate, threshold_position * bucket_count + bucket
                ] += pairs

        for group_position in range(len(stock_offsets) - 1):
            start = int(stock_offsets[group_position])
            end = int(stock_offsets[group_position + 1])
            quantity = int(stock_group_quantities[group_position])
            times = np.empty(end - start, dtype=np.int64)
            for position in range(start, end):
                times[position - start] = shifted[stock_order[position]]
            times.sort()
            bucket = _quantity_bucket_kernel(quantity, popular)
            for threshold_position in range(len(thresholds)):
                left = 0
                pairs = 0
                threshold = thresholds[threshold_position]
                for right in range(len(times)):
                    right_time = times[right]
                    while right_time - times[left] > threshold:
                        left += 1
                    pairs += right - left
                result[
                    replicate, threshold_position * bucket_count + bucket
                ] -= pairs
    return result


_shift_pair_histogram_kernel = (
    njit(cache=True, nogil=True, parallel=True)(_shift_pair_histogram_kernel_impl)
    if njit is not None
    else _shift_pair_histogram_kernel_impl
)


def seq_neighbor_counts(
    orders: pd.DataFrame,
    *,
    k: int,
    include_neighbor_codes: bool = True,
) -> pd.DataFrame:
    if int(k) <= 0:
        raise ValueError("k must be positive")
    frame = _require_orders(orders)
    neighbor_counts = seq_neighbor_count_arrays(frame, ks=(int(k),))[int(k)]
    result = frame.copy()
    result["neighbor_count"] = neighbor_counts
    if include_neighbor_codes:
        result = _seq_neighbor_counts_with_codes(frame, k=int(k), result=result)
    return result


def seq_neighbor_count_arrays(
    orders: pd.DataFrame,
    *,
    ks: Sequence[int],
    layout: SequenceLayout | None = None,
) -> dict[int, np.ndarray]:
    """Calculate several sequence-neighbor widths after one stable sort."""

    widths = tuple(dict.fromkeys(int(value) for value in ks))
    if not widths or any(value <= 0 for value in widths):
        raise ValueError("neighbor widths must be positive")
    prepared = layout if layout is not None else prepare_sequence_layout(orders)
    if len(prepared.codes) != len(orders):
        raise ValueError("sequence layout length does not match orders")
    result: dict[int, np.ndarray] = {}
    for width in widths:
        sorted_counts = _neighbor_count_kernel(
            prepared.codes,
            prepared.group_offsets,
            width,
            prepared.code_count,
        )
        neighbor_counts = np.empty(len(orders), dtype=np.int64)
        neighbor_counts[prepared.source_positions] = sorted_counts
        result[width] = neighbor_counts
    return result


def sequence_neighbor_histograms(
    orders: pd.DataFrame,
    *,
    ks: Sequence[int],
    layout: SequenceLayout | None = None,
) -> np.ndarray:
    """Count the frozen eight neighbor buckets without row-level output."""

    widths = np.asarray(
        tuple(dict.fromkeys(int(value) for value in ks)), dtype=np.int64
    )
    if not len(widths) or np.any(widths <= 0):
        raise ValueError("neighbor widths must be positive")
    prepared = layout if layout is not None else prepare_sequence_layout(orders)
    if len(prepared.codes) != len(orders):
        raise ValueError("sequence layout length does not match orders")
    return _neighbor_histogram_kernel(
        prepared.codes,
        prepared.group_offsets,
        widths,
        prepared.code_count,
    )


def sequence_neighbor_null_histograms(
    orders: pd.DataFrame,
    *,
    seeds: Sequence[int],
    method: str,
    block_ms: int,
    ks: Sequence[int],
    layout: SequenceLayout | None = None,
) -> np.ndarray:
    """Run all C3.2 null replicates on one frozen sequence ordering."""

    if method not in {"full_window", "local_time_block"}:
        raise ValueError("unknown sequence-label permutation method")
    if int(block_ms) <= 0:
        raise ValueError("block_ms must be positive")
    widths = np.asarray(tuple(int(value) for value in ks), dtype=np.int64)
    seed_values = np.asarray(tuple(int(value) for value in seeds), dtype=np.int64)
    if not len(seed_values) or not len(widths) or np.any(widths <= 0):
        raise ValueError("sequence null seeds and positive widths are required")
    prepared = layout if layout is not None else prepare_sequence_layout(orders)
    if len(prepared.codes) != len(orders):
        raise ValueError("sequence layout length does not match orders")
    if method == "full_window":
        target_positions = np.arange(len(orders), dtype=np.int64)
        grouped_codes = prepared.codes
        permutation_offsets = prepared.group_offsets
    else:
        blocks = np.floor(prepared.elapsed_ms / int(block_ms)).astype(np.int64)
        target_positions = np.lexsort(
            (
                np.arange(len(orders), dtype=np.int64),
                blocks,
                prepared.channel_ids,
                prepared.date_ids,
            )
        )
        grouped_codes = prepared.codes[target_positions]
        sorted_dates = prepared.date_ids[target_positions]
        sorted_channels = prepared.channel_ids[target_positions]
        sorted_blocks = blocks[target_positions]
        changes = np.flatnonzero(
            (sorted_dates[1:] != sorted_dates[:-1])
            | (sorted_channels[1:] != sorted_channels[:-1])
            | (sorted_blocks[1:] != sorted_blocks[:-1])
        ) + 1
        permutation_offsets = np.concatenate(
            (
                np.array([0], dtype=np.int64),
                changes.astype(np.int64, copy=False),
                np.array([len(orders)], dtype=np.int64),
            )
        )
    return _sequence_null_histogram_kernel(
        grouped_codes,
        target_positions.astype(np.int64, copy=False),
        permutation_offsets,
        prepared.group_offsets,
        seed_values,
        widths,
        prepared.code_count,
    )


def _seq_neighbor_counts_with_codes(
    frame: pd.DataFrame,
    *,
    k: int,
    result: pd.DataFrame,
) -> pd.DataFrame:
    working = frame.reset_index(drop=True)
    working["_source_position"] = np.arange(len(working), dtype=np.int64)
    ordered = working.sort_values(
        ["date", "channel_no", "seq", "_source_position"], kind="mergesort"
    ).reset_index(drop=True)
    code_ids, code_labels = pd.factorize(ordered["code"], sort=True)
    dates = ordered["date"].astype(str).to_numpy()
    channels = ordered["channel_no"].to_numpy()
    changes = np.flatnonzero(
        (dates[1:] != dates[:-1]) | (channels[1:] != channels[:-1])
    ) + 1
    offsets = np.concatenate(
        (
            np.array([0], dtype=np.int64),
            changes.astype(np.int64, copy=False),
            np.array([len(ordered)], dtype=np.int64),
        )
    )
    _, sorted_neighbor_ids = _neighbor_kernel(
        code_ids.astype(np.int32, copy=False),
        offsets,
        int(k),
        len(code_labels),
        True,
    )
    labels = np.asarray(code_labels, dtype=object)
    sorted_neighbor_codes = [
        tuple(labels[np.sort(row[row >= 0])].tolist())
        for row in sorted_neighbor_ids
    ]
    neighbor_codes: list[tuple[str, ...]] = [()] * len(frame)
    source_positions = ordered["_source_position"].to_numpy(dtype=np.int64)
    for source_position, observed in zip(
        source_positions, sorted_neighbor_codes, strict=True
    ):
        neighbor_codes[int(source_position)] = observed
    result["neighbor_codes"] = neighbor_codes
    return result


def permute_sequence_labels(
    orders: pd.DataFrame,
    *,
    seed: int,
    method: str,
    block_ms: int = 100,
) -> pd.DataFrame:
    frame = _require_orders(orders)
    if method not in {"full_window", "local_time_block"}:
        raise ValueError("unknown sequence-label permutation method")
    if int(block_ms) <= 0:
        raise ValueError("block_ms must be positive")
    result = frame.copy()
    rng = np.random.default_rng(int(seed))
    strata = ["date", "channel_no"]
    if method == "local_time_block":
        elapsed_ms = (
            (frame["ts"] - frame["ts"].dt.normalize()).dt.total_seconds() * 1000.0
        )
        result["_local_block"] = np.floor(elapsed_ms / int(block_ms)).astype(np.int64)
        strata.append("_local_block")
    label_columns = ["code", "qty"]
    result["_source_position"] = np.arange(len(result), dtype=np.int64)
    result["_random_order"] = rng.random(len(result))
    target = result.sort_values(
        [*strata, "_source_position"], kind="mergesort"
    )["_source_position"].to_numpy(dtype=np.int64)
    labels = result.sort_values(
        [*strata, "_random_order", "_source_position"], kind="mergesort"
    )[label_columns].to_numpy(copy=True)
    result.iloc[target, result.columns.get_indexer(label_columns)] = labels
    return result.drop(
        columns=["_local_block", "_source_position", "_random_order"],
        errors="ignore",
    )


def circular_shift_stocks(
    orders: pd.DataFrame,
    *,
    seed: int,
    window_start: str | pd.Timestamp,
    window_end: str | pd.Timestamp,
) -> pd.DataFrame:
    frame = _require_orders(orders)
    start = pd.Timestamp(window_start)
    end = pd.Timestamp(window_end)
    duration_us = int((end - start).total_seconds() * 1_000_000)
    if duration_us <= 0:
        raise ValueError("circular-shift window must be positive")
    if not (frame["ts"].ge(start) & frame["ts"].lt(end)).all():
        raise ValueError("orders fall outside the circular-shift window")
    result = frame.copy()
    rng = np.random.default_rng(int(seed))
    code_ids, code_labels = pd.factorize(frame["code"], sort=True)
    offsets = rng.integers(0, duration_us, size=len(code_labels), dtype=np.int64)
    elapsed = (frame["ts"] - start).to_numpy(dtype="timedelta64[us]").astype(
        np.int64
    )
    shifted_us = (elapsed + offsets[code_ids]) % duration_us
    result["ts"] = start + pd.to_timedelta(shifted_us, unit="us")
    return result


def circular_shift_pair_null_histograms(
    orders: pd.DataFrame,
    *,
    seeds: Sequence[int],
    window_start: str | pd.Timestamp,
    window_end: str | pd.Timestamp,
    tolerances_ms: Sequence[int],
    popular_quantities: Sequence[int],
    layout: PairLayout | None = None,
) -> np.ndarray:
    """Run all C3.3 independent-stock shift replicates in compact arrays."""

    start = pd.Timestamp(window_start)
    end = pd.Timestamp(window_end)
    duration_us = int((end - start).total_seconds() * 1_000_000)
    tolerances = np.asarray(tuple(int(value) for value in tolerances_ms), dtype=np.int64)
    popular = np.asarray(tuple(int(value) for value in popular_quantities), dtype=np.int64)
    seed_values = tuple(int(value) for value in seeds)
    if duration_us <= 0 or not len(seed_values):
        raise ValueError("positive shift window and null seeds are required")
    if not len(tolerances) or np.any(tolerances <= 0):
        raise ValueError("pair tolerances must be positive")
    if not len(popular) or len(set(popular.tolist())) != len(popular):
        raise ValueError("popular quantities must be unique")
    prepared = (
        layout
        if layout is not None
        else prepare_pair_layout(
            orders, window_start=start, window_end=end, validate=True
        )
    )
    if prepared.duration_us != duration_us or len(prepared.quantities) != len(orders):
        raise ValueError("pair layout does not match orders or shift window")
    offsets = np.vstack(
        [
            np.random.default_rng(seed).integers(
                0, duration_us, size=prepared.stock_count, dtype=np.int64
            )
            for seed in seed_values
        ]
    )
    return _shift_pair_histogram_kernel(
        prepared.elapsed_us,
        prepared.stock_ids,
        prepared.quantity_order,
        prepared.quantity_offsets,
        prepared.quantity_values,
        prepared.stock_order,
        prepared.stock_offsets,
        prepared.stock_group_quantities,
        offsets,
        duration_us,
        tolerances * 1_000,
        popular,
    )


def cross_stock_same_qty_pairs(
    orders: pd.DataFrame,
    *,
    tolerances_ms: Sequence[int],
    popular_quantities: Sequence[int],
    layout: PairLayout | None = None,
) -> pd.DataFrame:
    tolerances = tuple(int(value) for value in tolerances_ms)
    popular = tuple(int(value) for value in popular_quantities)
    if not tolerances or any(value <= 0 for value in tolerances):
        raise ValueError("pair tolerances must be positive")
    if layout is None:
        frame = _require_orders(orders)
        start = frame["ts"].min().normalize()
        end = frame["ts"].max().normalize() + pd.Timedelta(days=1)
        prepared = prepare_pair_layout(
            frame, window_start=start, window_end=end, validate=False
        )
    else:
        prepared = layout
    if len(prepared.quantities) != len(orders):
        raise ValueError("pair layout length does not match orders")
    thresholds = np.asarray(tolerances, dtype=np.int64) * 1_000
    qty_sorted = prepared.quantities[prepared.quantity_order]
    count_matrix = _pair_count_kernel(
        qty_sorted,
        prepared.elapsed_us[prepared.quantity_order],
        prepared.quantities[prepared.stock_order],
        prepared.stock_ids[prepared.stock_order],
        prepared.elapsed_us[prepared.stock_order],
        prepared.quantity_values,
        thresholds,
    )
    rows: list[dict[str, object]] = []
    for tolerance_position, tolerance in enumerate(tolerances):
        positive = count_matrix[:, tolerance_position] > 0
        quantities_with_pairs = prepared.quantity_values[positive]
        pair_counts = count_matrix[positive, tolerance_position]
        counts = {
            int(quantity): int(count)
            for quantity, count in zip(
                quantities_with_pairs, pair_counts, strict=True
            )
        }
        total = int(pair_counts.sum())
        for value in popular:
            count = int(counts.get(value, 0))
            rows.append(
                {
                    "tolerance_ms": tolerance,
                    "quantity_bucket": str(value),
                    "quantity": value,
                    "pair_count": count,
                    "total_pair_count": total,
                    "mass": count / total if total else 0.0,
                }
            )
        other_round = sum(
            count
            for value, count in counts.items()
            if value not in popular and value % 100 == 0
        )
        non_round = sum(
            count
            for value, count in counts.items()
            if value not in popular and value % 100 != 0
        )
        for bucket, count in (("other_round", other_round), ("non_round", non_round)):
            rows.append(
                {
                    "tolerance_ms": tolerance,
                    "quantity_bucket": bucket,
                    "quantity": pd.NA,
                    "pair_count": int(count),
                    "total_pair_count": total,
                    "mass": count / total if total else 0.0,
                }
            )
        for value, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
            if value in popular:
                continue
            rows.append(
                {
                    "tolerance_ms": tolerance,
                    "quantity_bucket": "top_quantity",
                    "quantity": value,
                    "pair_count": int(count),
                    "total_pair_count": total,
                    "mass": count / total if total else 0.0,
                }
            )
    return pd.DataFrame(rows)


def _neighbor_metrics(frame: pd.DataFrame, ks: Sequence[int]) -> dict[str, float]:
    return {
        f"k={int(k)}": float(
            seq_neighbor_counts(
                frame, k=int(k), include_neighbor_codes=False
            )["neighbor_count"].mean()
        )
        for k in ks
    }


def _pair_metrics(
    frame: pd.DataFrame,
    tolerances_ms: Sequence[int],
    popular_quantities: Sequence[int],
) -> dict[str, float]:
    table = cross_stock_same_qty_pairs(
        frame,
        tolerances_ms=tolerances_ms,
        popular_quantities=popular_quantities,
    )
    return {
        f"{int(tolerance)}ms": float(
            table.loc[
                table["tolerance_ms"].eq(int(tolerance)), "total_pair_count"
            ].max()
        )
        for tolerance in tolerances_ms
    }


def build_cross_stock_daily_gate(
    orders: pd.DataFrame,
    *,
    seed: int,
    replicates: int,
    neighbor_ks: Sequence[int],
    tolerances_ms: Sequence[int],
    popular_quantities: Sequence[int],
) -> dict[str, pd.DataFrame]:
    frame = _require_orders(orders)
    if int(replicates) <= 0:
        raise ValueError("replicates must be positive")
    actual_rows: list[dict[str, object]] = []
    for coordinate, value in _neighbor_metrics(frame, neighbor_ks).items():
        actual_rows.append(
            {"candidate_id": "C3.2", "metric": "mean_cross_stock_neighbors", "coordinate": coordinate, "actual": value}
        )
    for coordinate, value in _pair_metrics(
        frame, tolerances_ms, popular_quantities
    ).items():
        actual_rows.append(
            {"candidate_id": "C3.3", "metric": "same_qty_pair_count", "coordinate": coordinate, "actual": value}
        )

    null_values: defaultdict[tuple[str, str, str, str], list[float]] = defaultdict(list)
    start = frame["ts"].min().normalize() + pd.Timedelta(hours=9, minutes=30)
    end = start + pd.Timedelta(minutes=5)
    for replicate in range(int(replicates)):
        replicate_seed = int(seed) + replicate
        for null_id, method in (
            ("channel_day_window_permutation", "full_window"),
            ("local_time_block_permutation", "local_time_block"),
        ):
            transformed = permute_sequence_labels(
                frame,
                seed=replicate_seed,
                method=method,
                block_ms=100,
            )
            for coordinate, value in _neighbor_metrics(
                transformed, neighbor_ks
            ).items():
                null_values[("C3.2", null_id, "mean_cross_stock_neighbors", coordinate)].append(value)
        shifted = circular_shift_stocks(
            frame,
            seed=replicate_seed,
            window_start=start,
            window_end=end,
        )
        for coordinate, value in _pair_metrics(
            shifted, tolerances_ms, popular_quantities
        ).items():
            null_values[("C3.3", "independent_stock_circular_shift", "same_qty_pair_count", coordinate)].append(value)
    null_rows = [
        {
            "candidate_id": key[0],
            "null_id": key[1],
            "metric": key[2],
            "coordinate": key[3],
            "null_mean": float(np.mean(values)),
            "replicates": len(values),
        }
        for key, values in sorted(null_values.items())
    ]
    counts = (
        frame.groupby("qty", sort=True).size().rename("order_count").reset_index()
    )
    top = counts.sort_values(["order_count", "qty"], ascending=[False, True]).reset_index(
        drop=True
    )
    top["rank"] = np.arange(1, len(top) + 1)
    coverage = pd.DataFrame(
        [
            {
                "date": str(frame["date"].iloc[0]),
                "eligible_orders": len(frame),
                "stock_count": int(frame["code"].nunique()),
                "channel_count": int(frame["channel_no"].nunique()),
                "duplicate_seq_rows": int(
                    frame.duplicated(["date", "channel_no", "seq"], keep=False).sum()
                ),
            }
        ]
    )
    return {
        "actual": pd.DataFrame(actual_rows),
        "null": pd.DataFrame(null_rows),
        "coverage": coverage,
        "top_quantities": top.loc[:, ["rank", "qty", "order_count"]],
    }


__all__ = [
    "build_cross_stock_daily_gate",
    "circular_shift_pair_null_histograms",
    "circular_shift_stocks",
    "cross_stock_same_qty_pairs",
    "permute_sequence_labels",
    "prepare_pair_layout",
    "prepare_sequence_layout",
    "seq_neighbor_count_arrays",
    "seq_neighbor_counts",
    "sequence_neighbor_histograms",
    "sequence_neighbor_null_histograms",
]
