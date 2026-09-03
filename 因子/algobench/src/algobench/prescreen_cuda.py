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
    quantity_values, quantity_ids = np.unique(quantities, return_inverse=True)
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
    batch_size: int = 16,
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
        for base, stock_grouped in (
            (base_quantity, False),
            (base_stock, True),
        ):
            keys, source_order = torch.sort(base.unsqueeze(0) + shifted, dim=1)
            sorted_times = torch.gather(shifted, 1, source_order)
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
                counts = rows - left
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
    "pair_actual_histogram_cuda",
    "prepare_cuda_pair_layout",
]
