"""CUDA acceleration for exact integer prescreen null statistics."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Sequence

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class CudaPairLayout:
    elapsed_us: np.ndarray
    stock_ids: np.ndarray
    quantity_ids: np.ndarray
    weights: np.ndarray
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
    stock_count = len(stock_labels)
    event_keys = (
        (
            quantity_ids.astype(np.int64, copy=False) * stock_count
            + stock_ids.astype(np.int64, copy=False)
        )
        * duration_us
        + elapsed_us
    )
    unique_keys, weights = np.unique(event_keys, return_counts=True)
    group_keys = unique_keys // duration_us
    return CudaPairLayout(
        elapsed_us=(unique_keys % duration_us).astype(np.int64, copy=False),
        stock_ids=(group_keys % stock_count).astype(np.int64, copy=False),
        quantity_ids=(group_keys // stock_count).astype(np.int64, copy=False),
        weights=weights.astype(np.int64, copy=False),
        quantity_values=quantity_values.astype(np.int64, copy=False),
        stock_count=stock_count,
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
            counts = torch.stack(
                [
                    torch.count_nonzero(
                        rounded % int(divisor) == 0, dim=1
                    )
                    for divisor in divisor_values
                ],
                dim=1,
            )
            torch.cuda.synchronize(int(device))
            result[start : start + len(batch)] += counts.cpu().numpy().astype(
                np.int64
            )
            del chosen, noise, sampled, rounded, counts
    return result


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
    initialize_cuda(int(device))
    torch = _torch()
    target = f"cuda:{int(device)}"
    elapsed = torch.as_tensor(layout.elapsed_us, dtype=torch.int64, device=target)
    stocks = torch.as_tensor(layout.stock_ids, dtype=torch.int64, device=target)
    quantity_ids = torch.as_tensor(
        layout.quantity_ids, dtype=torch.int64, device=target
    )
    event_weights = torch.as_tensor(layout.weights, dtype=torch.int64, device=target)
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
    bucket_count = len(popular) + 2
    results: list[np.ndarray] = []

    for start in range(0, len(offsets), int(batch_size)):
        batch = offsets[start : start + int(batch_size)]
        offset_tensor = torch.as_tensor(batch, dtype=torch.int64, device=target)
        shifted = (elapsed.unsqueeze(0) + offset_tensor[:, stocks]) % duration
        components: list[object] = []
        for base, stock_grouped in (
            (base_quantity, False),
            (base_stock, True),
        ):
            keys, source_order = torch.sort(base.unsqueeze(0) + shifted, dim=1)
            sorted_times = torch.gather(shifted, 1, source_order)
            sorted_weights = event_weights[source_order]
            prefix_weights = torch.cat(
                (
                    torch.zeros(
                        (len(batch), 1), dtype=torch.int64, device=target
                    ),
                    torch.cumsum(sorted_weights, dim=1),
                ),
                dim=1,
            )
            groups = torch.div(keys, duration, rounding_mode="floor")
            sorted_quantity_ids = (
                torch.div(groups, int(layout.stock_count), rounding_mode="floor")
                if stock_grouped
                else groups
            )
            sorted_buckets = buckets[sorted_quantity_ids]
            threshold_rows = []
            for tolerance in tolerances:
                lower_keys = groups * duration + torch.clamp(
                    sorted_times - int(tolerance) * 1_000, min=0
                )
                left = torch.searchsorted(keys, lower_keys, side="left")
                prior_weights = prefix_weights[:, :-1] - torch.gather(
                    prefix_weights, 1, left
                )
                counts = (
                    sorted_weights * prior_weights
                    + sorted_weights * (sorted_weights - 1) // 2
                )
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
        values = (components[0] - components[1]).cpu().numpy()
        results.append(np.rint(values).astype(np.int64).reshape(len(batch), -1))
        del shifted, offset_tensor, components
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
