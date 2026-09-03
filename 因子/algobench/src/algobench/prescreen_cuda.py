"""CUDA acceleration for exact integer prescreen null statistics."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Sequence

import numpy as np
import pandas as pd

try:
    from numba import njit, prange
except ImportError:  # pragma: no cover - production environment includes Numba.
    njit = None
    prange = range


@dataclass(frozen=True)
class CudaPairLayout:
    elapsed_us: np.ndarray
    stock_ids: np.ndarray
    quantity_ids: np.ndarray
    quantity_values: np.ndarray
    stock_count: int
    duration_us: int


def initialize_cuda(device: int = 0) -> None:
    torch = _torch()
    if not torch.cuda.is_available():
        raise RuntimeError("configured CUDA prescreen accelerator is unavailable")
    torch.cuda.set_device(int(device))
    torch.empty(1, device=f"cuda:{int(device)}")
    torch.cuda.synchronize(int(device))


def prepare_cuda_pair_layout(
    orders: pd.DataFrame,
    *,
    window_start: str | pd.Timestamp,
    window_end: str | pd.Timestamp,
) -> CudaPairLayout:
    required = {"code", "ts", "qty"}
    missing = sorted(required.difference(orders.columns))
    if missing:
        raise ValueError(f"cross-stock orders are missing columns: {missing}")
    start = pd.Timestamp(window_start)
    end = pd.Timestamp(window_end)
    duration_us = int((end - start).total_seconds() * 1_000_000)
    timestamps = pd.to_datetime(orders["ts"], errors="raise")
    if duration_us <= 0 or not (timestamps.ge(start) & timestamps.lt(end)).all():
        raise ValueError("orders must fall inside a positive pair-analysis window")
    elapsed_us = (timestamps - start).to_numpy(dtype="timedelta64[us]").astype(
        np.int64
    )
    quantities = np.rint(
        pd.to_numeric(orders["qty"], errors="raise").to_numpy(dtype=float)
    ).astype(np.int64)
    quantity_ids, quantity_values = pd.factorize(quantities, sort=True)
    stock_ids, stock_labels = pd.factorize(orders["code"], sort=True)
    return CudaPairLayout(
        elapsed_us=elapsed_us,
        stock_ids=stock_ids.astype(np.int64, copy=False),
        quantity_ids=quantity_ids.astype(np.int64, copy=False),
        quantity_values=quantity_values.astype(np.int64, copy=False),
        stock_count=len(stock_labels),
        duration_us=duration_us,
    )


def pair_actual_histogram_cuda(
    layout: CudaPairLayout,
    *,
    tolerances_ms: Sequence[int],
    popular_quantities: Sequence[int],
    device: int = 0,
) -> np.ndarray:
    offsets = np.zeros((1, layout.stock_count), dtype=np.int64)
    return _pair_histograms_cuda(
        layout,
        offsets=offsets,
        tolerances_ms=tolerances_ms,
        popular_quantities=popular_quantities,
        device=int(device),
        batch_size=1,
    )[0]


def circular_shift_pair_null_histograms_cuda(
    layout: CudaPairLayout,
    *,
    seeds: Sequence[int],
    tolerances_ms: Sequence[int],
    popular_quantities: Sequence[int],
    device: int = 0,
    batch_size: int = 32,
) -> np.ndarray:
    seed_values = tuple(int(value) for value in seeds)
    if not seed_values:
        raise ValueError("positive shift window and null seeds are required")
    offsets = np.stack(
        [
            np.random.default_rng(seed).integers(
                0,
                layout.duration_us,
                size=layout.stock_count,
                dtype=np.int64,
            )
            for seed in seed_values
        ]
    )
    return _pair_histograms_cuda(
        layout,
        offsets=offsets,
        tolerances_ms=tolerances_ms,
        popular_quantities=popular_quantities,
        device=int(device),
        batch_size=int(batch_size),
    )


def local_best_price_null_histograms_cuda(
    orders: pd.DataFrame,
    *,
    seeds: Sequence[int],
    block_ms: int,
    min_distance_ticks: int,
    device: int = 0,
    batch_size: int = 16,
) -> np.ndarray:
    required = {
        "date",
        "code",
        "side",
        "ord_type",
        "ts",
        "price_tick",
        "same_side_best_tick_pre",
        "prestate_observable",
    }
    missing = sorted(required.difference(orders.columns))
    if missing:
        raise ValueError(f"orders is missing required columns: {missing}")
    if int(block_ms) <= 0 or int(min_distance_ticks) <= 0:
        raise ValueError("positive block, distance, and null seeds are required")
    seed_values = tuple(int(value) for value in seeds)
    if not seed_values:
        raise ValueError("positive block, distance, and null seeds are required")
    timestamp = pd.to_datetime(orders["ts"], errors="coerce")
    elapsed_ms = (
        (timestamp - timestamp.dt.normalize()).dt.total_seconds() * 1000.0
    )
    blocks = np.floor(elapsed_ms / int(block_ms)).astype(np.int64)
    groups = _mixed_group_ids(
        (orders["date"], orders["code"], orders["side"], blocks)
    )
    source_position = np.arange(len(orders), dtype=np.int64)
    target_order = np.lexsort((source_position, groups)).astype(np.int64, copy=False)
    side = orders["side"].astype(str).str.upper()
    side_code = np.where(side.eq("B"), 1, -1).astype(np.int8)
    price = pd.to_numeric(orders["price_tick"], errors="coerce").to_numpy(
        dtype=float
    )
    eligible = (
        orders["prestate_observable"].fillna(False).to_numpy(dtype=bool)
        & orders["ord_type"].astype(str).str.upper().eq("L").to_numpy()
        & side.isin(["B", "S"]).to_numpy()
        & np.isfinite(price)
        & (price > 0)
    )
    best = pd.to_numeric(
        orders["same_side_best_tick_pre"], errors="coerce"
    ).to_numpy(dtype=float)
    return _grouped_permutation_histograms_cuda(
        values=best,
        groups=groups,
        target_order=target_order,
        seeds=seed_values,
        bucket_count=10,
        device=int(device),
        batch_size=int(batch_size),
        evaluator="best_price",
        target_value=price[target_order],
        target_side=side_code[target_order],
        target_eligible=eligible[target_order],
        min_distance=int(min_distance_ticks),
    )


def local_repair_null_histograms_cuda(
    geometry: pd.DataFrame,
    *,
    seeds: Sequence[int],
    block_seconds: int,
    device: int = 0,
    batch_size: int = 32,
) -> np.ndarray:
    required = {
        "date",
        "code",
        "side",
        "submit_ts",
        "submit_qty",
        "opponent_best_qty_pre",
    }
    missing = sorted(required.difference(geometry.columns))
    if missing:
        raise ValueError(f"geometry is missing required columns: {missing}")
    seed_values = tuple(int(value) for value in seeds)
    if int(block_seconds) <= 0 or not seed_values:
        raise ValueError("positive block_seconds and null seeds are required")
    depth = pd.to_numeric(
        geometry["opponent_best_qty_pre"], errors="coerce"
    ).to_numpy(dtype=float)
    finite = np.isfinite(depth)
    selected = geometry.loc[finite]
    if selected.empty:
        return np.zeros((len(seed_values), 10), dtype=np.int64)
    timestamp = pd.to_datetime(selected["submit_ts"], errors="coerce")
    elapsed = (timestamp - timestamp.dt.normalize()).dt.total_seconds()
    blocks = np.floor(elapsed / int(block_seconds)).astype(np.int64)
    groups = _mixed_group_ids(
        (selected["date"], selected["code"], selected["side"], blocks)
    )
    depth_values = depth[finite]
    group_order = np.argsort(groups, kind="stable")
    sorted_groups = groups[group_order]
    changes = np.flatnonzero(sorted_groups[1:] != sorted_groups[:-1]) + 1
    group_offsets = np.concatenate(
        (
            np.array([0], dtype=np.int64),
            changes.astype(np.int64, copy=False),
            np.array([len(groups)], dtype=np.int64),
        )
    )
    sorted_depth = depth_values[group_order]
    variable_by_group = (
        np.minimum.reduceat(sorted_depth, group_offsets[:-1])
        != np.maximum.reduceat(sorted_depth, group_offsets[:-1])
    )
    variable_lookup = np.zeros(int(groups.max()) + 1, dtype=bool)
    variable_lookup[sorted_groups[group_offsets[:-1]]] = variable_by_group
    variable_rows = variable_lookup[groups]
    constant_rows = ~variable_rows
    constant_ratio = (
        pd.to_numeric(selected["submit_qty"], errors="coerce").to_numpy(dtype=float)[
            constant_rows
        ]
        / depth_values[constant_rows]
    )
    constant_buckets = np.full(len(constant_ratio), 9, dtype=np.int64)
    constant_buckets[constant_ratio < 1.2] = 8
    constant_buckets[constant_ratio < 1.05] = 7
    constant_buckets[constant_ratio < 1.01] = 6
    constant_buckets[constant_ratio == 1.0] = 5
    constant_buckets[constant_ratio < 1.0] = 4
    constant_buckets[constant_ratio < 0.99] = 3
    constant_buckets[constant_ratio < 0.95] = 2
    constant_buckets[constant_ratio < 0.8] = 1
    constant_buckets[constant_ratio < 0.5] = 0
    constant_histogram = np.bincount(constant_buckets, minlength=10).astype(
        np.int64, copy=False
    )
    if not variable_rows.any():
        return np.repeat(constant_histogram[None, :], len(seed_values), axis=0)
    selected = selected.iloc[np.flatnonzero(variable_rows)]
    groups = groups[variable_rows]
    depth_values = depth_values[variable_rows]
    source_position = np.arange(len(selected), dtype=np.int64)
    target_order = np.lexsort((source_position, groups)).astype(np.int64, copy=False)
    return _grouped_permutation_histograms_cuda(
        values=depth_values,
        groups=groups,
        target_order=target_order,
        seeds=seed_values,
        bucket_count=10,
        device=int(device),
        batch_size=int(batch_size),
        evaluator="ratio",
        target_value=pd.to_numeric(selected["submit_qty"], errors="coerce")
        .to_numpy(dtype=float)[target_order],
    ) + constant_histogram


def occupancy_divisibility_null_histograms_cuda(
    orders: pd.DataFrame,
    *,
    seeds: Sequence[int],
    min_qty: int,
    max_qty: int,
    lot_size_by_board: dict[str, int],
    divisors: Sequence[int],
    device: int = 0,
    batch_size: int = 32,
) -> np.ndarray:
    required = {"board", "side", "qty"}
    missing = sorted(required.difference(orders.columns))
    if missing:
        raise ValueError(f"orders is missing required columns: {missing}")
    seed_values = tuple(int(value) for value in seeds)
    divisor_values = np.asarray(tuple(int(value) for value in divisors), dtype=np.int64)
    if (
        not seed_values
        or int(min_qty) <= 0
        or int(max_qty) < int(min_qty)
        or not len(divisor_values)
        or np.any(divisor_values <= 0)
        or int(batch_size) <= 0
    ):
        raise ValueError("occupancy null seeds, bounds, or divisors are invalid")
    quantities = pd.to_numeric(orders["qty"], errors="coerce").to_numpy(dtype=float)
    if not (np.isfinite(quantities) & (quantities > 0)).all():
        raise ValueError("occupancy strata require positive finite quantities")
    initialize_cuda(int(device))
    torch = _torch()
    target = f"cuda:{int(device)}"
    result = np.zeros((len(seed_values), len(divisor_values)), dtype=np.int64)
    grouped = orders.groupby(["board", "side"], sort=True, dropna=False).indices
    for group_position, (key, positions) in enumerate(grouped.items()):
        index = np.asarray(positions, dtype=np.int64)
        logs = np.log(quantities[index])
        lot = int(lot_size_by_board.get(str(key[0]), 1))
        if lot <= 0:
            raise ValueError(f"invalid lot size for board {key[0]!r}")
        bandwidth = max(float(np.std(logs, ddof=0)) * 0.25, 0.08)
        source = torch.as_tensor(logs, dtype=torch.float64, device=target)
        for start in range(0, len(seed_values), int(batch_size)):
            batch = seed_values[start : start + int(batch_size)]
            generator = torch.Generator(device=target)
            generator.manual_seed(
                int(batch[0]) + 1_000_003 * int(group_position)
            )
            chosen = torch.randint(
                0,
                len(logs),
                (len(batch), len(logs)),
                dtype=torch.int64,
                device=target,
                generator=generator,
            )
            noise = torch.randn(
                (len(batch), len(logs)),
                dtype=torch.float64,
                device=target,
                generator=generator,
            )
            sampled = source[chosen] + noise * bandwidth
            rounded = torch.round(
                torch.clamp(torch.exp(sampled), int(min_qty), int(max_qty)) / lot
            ).to(torch.int64) * lot
            rounded = torch.clamp(rounded, int(min_qty), int(max_qty))
            lower_clipped = torch.count_nonzero(rounded == int(min_qty), dim=1)
            upper_clipped = torch.count_nonzero(rounded == int(max_qty), dim=1)
            counts = torch.stack(
                [
                    (
                        torch.full(
                            (len(batch),),
                            len(logs),
                            dtype=torch.int64,
                            device=target,
                        )
                        - (
                            lower_clipped
                            if int(min_qty) % int(divisor) != 0
                            else 0
                        )
                        - (
                            upper_clipped
                            if int(max_qty) % int(divisor) != 0
                            else 0
                        )
                        if lot % int(divisor) == 0
                        else torch.count_nonzero(
                            rounded % int(divisor) == 0, dim=1
                        )
                    )
                    for divisor in divisor_values
                ],
                dim=1,
            )
            torch.cuda.synchronize(int(device))
            result[start : start + len(batch)] += counts.cpu().numpy().astype(
                np.int64
            )
            del (
                chosen,
                noise,
                sampled,
                rounded,
                lower_clipped,
                upper_clipped,
                counts,
            )
    return result


def _lower_bound_impl(
    values: np.ndarray,
    start: int,
    end: int,
    target: int,
) -> int:
    while start < end:
        middle = (start + end) // 2
        if values[middle] < target:
            start = middle + 1
        else:
            end = middle
    return start


def _upper_bound_impl(
    values: np.ndarray,
    start: int,
    end: int,
    target: int,
) -> int:
    while start < end:
        middle = (start + end) // 2
        if values[middle] <= target:
            start = middle + 1
        else:
            end = middle
    return start


_lower_bound = (
    njit(cache=True, inline="always")(_lower_bound_impl) if njit else _lower_bound_impl
)
_upper_bound = (
    njit(cache=True, inline="always")(_upper_bound_impl) if njit else _upper_bound_impl
)


def _prepare_circular_pair_boundaries_impl(
    times: np.ndarray,
    group_offsets: np.ndarray,
    duration_us: int,
    thresholds_us: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    group_count = len(group_offsets) - 1
    threshold_count = len(thresholds_us)
    prefix_deltas = np.zeros((threshold_count, len(times) + 1), dtype=np.int64)
    circular_totals = np.zeros((group_count, threshold_count), dtype=np.int64)
    wrap_baselines = np.zeros((group_count, threshold_count), dtype=np.int64)
    for group_position in range(group_count):
        group_start = int(group_offsets[group_position])
        group_end = int(group_offsets[group_position + 1])
        for threshold_position in range(threshold_count):
            threshold = int(thresholds_us[threshold_position])
            position = group_start
            left = group_start
            right = group_start
            while position < group_end:
                duplicate_end = position + 1
                while (
                    duplicate_end < group_end
                    and times[duplicate_end] == times[position]
                ):
                    duplicate_end += 1
                while left < position and times[position] - times[left] > threshold:
                    left += 1
                if right < duplicate_end:
                    right = duplicate_end
                while (
                    right < group_end
                    and times[right] - times[position] <= threshold
                ):
                    right += 1
                multiplicity = duplicate_end - position
                forward_pairs = multiplicity * (right - duplicate_end)
                ending_pairs = multiplicity * (position - left)
                wrap_start = 0
                wrap_end = 0
                low_bound = int(times[position]) + threshold - int(duration_us)
                if low_bound >= 0:
                    wrap_start = multiplicity * (
                        _upper_bound(times, group_start, group_end, low_bound)
                        - group_start
                    )
                high_bound = int(duration_us) + int(times[position]) - threshold
                if high_bound < int(duration_us):
                    wrap_end = multiplicity * (
                        group_end
                        - _lower_bound(times, group_start, group_end, high_bound)
                    )
                prefix_deltas[threshold_position, position + 1] += (
                    forward_pairs + wrap_start - ending_pairs - wrap_end
                )
                circular_totals[group_position, threshold_position] += (
                    multiplicity * (multiplicity - 1) // 2
                    + forward_pairs
                    + wrap_start
                )
                wrap_baselines[group_position, threshold_position] += wrap_start
                position = duplicate_end
            running = 0
            for row in range(group_start, group_end):
                running += prefix_deltas[threshold_position, row + 1]
                prefix_deltas[threshold_position, row + 1] = running
    return prefix_deltas, circular_totals, wrap_baselines


def _query_circular_pair_boundaries_impl(
    times: np.ndarray,
    group_offsets: np.ndarray,
    group_stocks: np.ndarray,
    group_buckets: np.ndarray,
    offsets: np.ndarray,
    duration_us: int,
    prefix_deltas: np.ndarray,
    circular_totals: np.ndarray,
    wrap_baselines: np.ndarray,
    bucket_count: int,
) -> np.ndarray:
    result = np.zeros(
        (len(offsets), circular_totals.shape[1] * int(bucket_count)),
        dtype=np.int64,
    )
    for replicate in prange(len(offsets)):
        for group_position in range(len(group_stocks)):
            cut = (
                int(duration_us)
                - int(offsets[replicate, group_stocks[group_position]])
            ) % int(duration_us)
            boundary = _lower_bound(
                times,
                int(group_offsets[group_position]),
                int(group_offsets[group_position + 1]),
                cut,
            )
            bucket = int(group_buckets[group_position])
            for threshold_position in range(circular_totals.shape[1]):
                crossing = (
                    wrap_baselines[group_position, threshold_position]
                    + prefix_deltas[threshold_position, boundary]
                )
                result[
                    replicate,
                    threshold_position * int(bucket_count) + bucket,
                ] += circular_totals[group_position, threshold_position] - crossing
    return result


_prepare_circular_pair_boundaries = (
    njit(cache=True, nogil=True)(_prepare_circular_pair_boundaries_impl)
    if njit
    else _prepare_circular_pair_boundaries_impl
)
_query_circular_pair_boundaries = (
    njit(cache=True, nogil=True, parallel=True)(_query_circular_pair_boundaries_impl)
    if njit
    else _query_circular_pair_boundaries_impl
)


def _circular_within_stock_pair_histograms(
    layout: CudaPairLayout,
    *,
    offsets: np.ndarray,
    tolerances_ms: Sequence[int],
    popular_quantities: Sequence[int],
) -> np.ndarray:
    tolerances = np.asarray(
        tuple(int(value) for value in tolerances_ms), dtype=np.int64
    )
    popular = np.asarray(
        tuple(int(value) for value in popular_quantities), dtype=np.int64
    )
    bucket_count = len(popular) + 2
    group_keys = (
        layout.stock_ids.astype(np.int64, copy=False) * len(layout.quantity_values)
        + layout.quantity_ids.astype(np.int64, copy=False)
    )
    order = np.lexsort((layout.elapsed_us, group_keys))
    sorted_times = layout.elapsed_us[order]
    sorted_keys = group_keys[order]
    changes = np.flatnonzero(sorted_keys[1:] != sorted_keys[:-1]) + 1
    group_offsets = np.concatenate(
        (
            np.array([0], dtype=np.int64),
            changes.astype(np.int64, copy=False),
            np.array([len(order)], dtype=np.int64),
        )
    )
    group_rows = order[group_offsets[:-1]]
    group_stocks = layout.stock_ids[group_rows].astype(np.int64, copy=False)
    group_quantities = layout.quantity_values[layout.quantity_ids[group_rows]]
    group_buckets = np.full(len(group_quantities), len(popular) + 1, dtype=np.int64)
    group_buckets[group_quantities % 100 == 0] = len(popular)
    for position, quantity in enumerate(popular):
        group_buckets[group_quantities == int(quantity)] = position
    prefix_deltas, circular_totals, wrap_baselines = (
        _prepare_circular_pair_boundaries(
            sorted_times,
            group_offsets,
            int(layout.duration_us),
            tolerances * 1_000,
        )
    )
    return _query_circular_pair_boundaries(
        sorted_times,
        group_offsets,
        group_stocks,
        group_buckets,
        np.asarray(offsets, dtype=np.int64),
        int(layout.duration_us),
        prefix_deltas,
        circular_totals,
        wrap_baselines,
        bucket_count,
    )


def _mixed_group_ids(keys: Sequence[Sequence[object]]) -> np.ndarray:
    if not keys:
        raise ValueError("group keys must not be empty")
    size = len(keys[0])
    result = np.zeros(size, dtype=np.int64)
    for values in keys:
        if len(values) != size:
            raise ValueError("group keys must have equal lengths")
        codes, labels = pd.factorize(values, sort=True, use_na_sentinel=False)
        result = result * max(1, len(labels)) + codes.astype(np.int64, copy=False)
    return result


def _grouped_permutation_histograms_cuda(
    *,
    values: np.ndarray,
    groups: np.ndarray,
    target_order: np.ndarray,
    seeds: Sequence[int],
    bucket_count: int,
    device: int,
    batch_size: int,
    evaluator: str,
    target_value: np.ndarray,
    target_side: np.ndarray | None = None,
    target_eligible: np.ndarray | None = None,
    min_distance: int = 0,
) -> np.ndarray:
    if int(batch_size) <= 0:
        raise ValueError("CUDA permutation batch size must be positive")
    initialize_cuda(int(device))
    torch = _torch()
    target = f"cuda:{int(device)}"
    source_values = torch.as_tensor(values, dtype=torch.float64, device=target)
    group_values = torch.as_tensor(groups, dtype=torch.int64, device=target)
    target_order_gpu = torch.as_tensor(target_order, dtype=torch.int64, device=target)
    target_values = torch.as_tensor(target_value, dtype=torch.float64, device=target)
    target_sides = (
        torch.as_tensor(target_side, dtype=torch.int8, device=target)
        if target_side is not None
        else None
    )
    target_mask = (
        torch.as_tensor(target_eligible, dtype=torch.bool, device=target)
        if target_eligible is not None
        else None
    )
    random_range = 1 << 40
    results: list[np.ndarray] = []
    seed_values = tuple(int(value) for value in seeds)
    for start in range(0, len(seed_values), int(batch_size)):
        batch = seed_values[start : start + int(batch_size)]
        random_keys = torch.empty(
            (len(batch), len(values)), dtype=torch.int64, device=target
        )
        for row, seed in enumerate(batch):
            generator = torch.Generator(device=target)
            generator.manual_seed(seed)
            random_keys[row] = torch.randint(
                0,
                random_range,
                (len(values),),
                dtype=torch.int64,
                device=target,
                generator=generator,
            )
        source_order = torch.argsort(
            group_values.unsqueeze(0) * random_range + random_keys, dim=1
        )
        shuffled = source_values[source_order]
        rows: list[object] = []
        if evaluator == "best_price":
            if target_sides is None or target_mask is None:
                raise RuntimeError("best-price CUDA evaluator is missing target state")
            finite = torch.isfinite(shuffled) & (shuffled > 0)
            distance = torch.where(
                target_sides.unsqueeze(0) == 1,
                shuffled - target_values.unsqueeze(0),
                target_values.unsqueeze(0) - shuffled,
            )
            valid = target_mask.unsqueeze(0) & finite & (distance >= int(min_distance))
            digits = torch.remainder(target_values.to(torch.int64), 10)
            for row in range(len(batch)):
                rows.append(
                    torch.bincount(
                        digits[valid[row]], minlength=int(bucket_count)
                    )
                )
        elif evaluator == "ratio":
            ratio = target_values.unsqueeze(0) / shuffled
            buckets = torch.full_like(ratio, 9, dtype=torch.int64)
            buckets[ratio < 1.2] = 8
            buckets[ratio < 1.05] = 7
            buckets[ratio < 1.01] = 6
            buckets[ratio == 1.0] = 5
            buckets[ratio < 1.0] = 4
            buckets[ratio < 0.99] = 3
            buckets[ratio < 0.95] = 2
            buckets[ratio < 0.8] = 1
            buckets[ratio < 0.5] = 0
            for row in range(len(batch)):
                rows.append(
                    torch.bincount(buckets[row], minlength=int(bucket_count))
                )
        else:
            raise ValueError(f"unknown CUDA permutation evaluator: {evaluator}")
        torch.cuda.synchronize(int(device))
        results.append(torch.stack(rows).cpu().numpy().astype(np.int64))
        del random_keys, source_order, shuffled, rows
    return np.vstack(results)


def _pair_histograms_cuda(
    layout: CudaPairLayout,
    *,
    offsets: np.ndarray,
    tolerances_ms: Sequence[int],
    popular_quantities: Sequence[int],
    device: int,
    batch_size: int,
) -> np.ndarray:
    if int(batch_size) <= 0:
        raise ValueError("CUDA pair batch size must be positive")
    tolerances = np.asarray(tuple(int(value) for value in tolerances_ms), dtype=np.int64)
    popular = np.asarray(tuple(int(value) for value in popular_quantities), dtype=np.int64)
    if not len(tolerances) or np.any(tolerances <= 0):
        raise ValueError("pair tolerances must be positive")
    if not len(popular) or len(np.unique(popular)) != len(popular):
        raise ValueError("popular quantities must be unique")
    within_stock = (
        _circular_within_stock_pair_histograms(
            layout,
            offsets=offsets,
            tolerances_ms=tolerances,
            popular_quantities=popular,
        )
        if len(offsets) > 1
        else None
    )
    initialize_cuda(int(device))
    torch = _torch()
    target = f"cuda:{int(device)}"
    elapsed = torch.as_tensor(layout.elapsed_us, dtype=torch.int64, device=target)
    stocks = torch.as_tensor(layout.stock_ids, dtype=torch.int64, device=target)
    quantity_ids = torch.as_tensor(
        layout.quantity_ids, dtype=torch.int64, device=target
    )
    quantity_bucket = np.full(
        len(layout.quantity_values), len(popular) + 1, dtype=np.int64
    )
    quantity_bucket[layout.quantity_values % 100 == 0] = len(popular)
    for position, quantity in enumerate(popular):
        quantity_bucket[layout.quantity_values == int(quantity)] = position
    buckets = torch.as_tensor(quantity_bucket, dtype=torch.int64, device=target)
    duration = int(layout.duration_us)
    base_quantity = quantity_ids * duration
    base_stock = (
        quantity_ids * int(layout.stock_count) + stocks
    ) * duration
    row_positions = torch.arange(
        len(layout.elapsed_us), dtype=torch.int64, device=target
    )
    bucket_count = len(popular) + 2
    results: list[np.ndarray] = []

    for start in range(0, len(offsets), int(batch_size)):
        batch = offsets[start : start + int(batch_size)]
        offset_tensor = torch.as_tensor(batch, dtype=torch.int64, device=target)
        shifted = (elapsed.unsqueeze(0) + offset_tensor[:, stocks]) % duration
        rows = row_positions.unsqueeze(0).expand(len(batch), -1)
        components: list[object] = []
        bases = (
            ((base_quantity, False),)
            if within_stock is not None
            else ((base_quantity, False), (base_stock, True))
        )
        for base, stock_grouped in bases:
            if within_stock is None:
                keys, source_order = torch.sort(
                    base.unsqueeze(0) + shifted, dim=1
                )
                sorted_times = torch.gather(shifted, 1, source_order)
                del source_order
            else:
                shifted.add_(base.unsqueeze(0))
                keys = torch.sort(shifted, dim=1).values
                sorted_times = torch.remainder(keys, duration)
                del shifted
            groups = torch.div(keys, duration, rounding_mode="floor")
            sorted_quantity_ids = (
                torch.div(groups, int(layout.stock_count), rounding_mode="floor")
                if stock_grouped
                else groups
            )
            sorted_buckets = buckets[sorted_quantity_ids]
            threshold_rows = []
            for tolerance in tolerances:
                lower_keys = torch.minimum(
                    sorted_times,
                    torch.tensor(
                        int(tolerance) * 1_000,
                        dtype=torch.int64,
                        device=target,
                    ),
                )
                lower_keys.neg_().add_(keys)
                left = torch.searchsorted(keys, lower_keys, side="left")
                counts = left.neg_().add_(rows)
                threshold_rows.append(
                    torch.stack(
                        [
                            torch.bincount(
                                sorted_buckets[row],
                                weights=counts[row],
                                minlength=bucket_count,
                            )
                            for row in range(len(batch))
                        ]
                    )
                )
            components.append(torch.stack(threshold_rows, dim=1))
        torch.cuda.synchronize(int(device))
        values = components[0].cpu().numpy()
        if within_stock is None:
            values -= components[1].cpu().numpy()
        else:
            values -= within_stock[start : start + len(batch)].reshape(
                len(batch), len(tolerances), bucket_count
            )
        results.append(np.rint(values).astype(np.int64).reshape(len(batch), -1))
        if within_stock is None:
            del shifted
        del offset_tensor, components
    return np.vstack(results)


def _torch():
    try:
        import torch
    except ImportError as exc:  # pragma: no cover - formal CUDA runtime has PyTorch.
        raise RuntimeError("configured CUDA prescreen accelerator requires PyTorch") from exc
    return torch


__all__ = [
    "CudaPairLayout",
    "circular_shift_pair_null_histograms_cuda",
    "initialize_cuda",
    "local_best_price_null_histograms_cuda",
    "local_repair_null_histograms_cuda",
    "occupancy_divisibility_null_histograms_cuda",
    "pair_actual_histogram_cuda",
    "prepare_cuda_pair_layout",
]
