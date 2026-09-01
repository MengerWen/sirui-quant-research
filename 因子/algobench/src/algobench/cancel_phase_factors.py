"""等权撤单消息相位因子的共享 NumPy 充分统计。"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math

import numpy as np

from .cancel_phase_registry import (
    CANCEL_PHASE_HEAT_KERNELS,
    CANCEL_PHASE_PERIODS_MS,
    CANCEL_PHASE_SHARP_KERNEL,
    expand_cancel_phase_specs,
)


LAG_TICK_NS = 10_000_000
AGE_MIN_NS = 1_000_000_000
AGE_MAX_NS = 10_000_000_000


@dataclass(frozen=True, slots=True)
class CancelPhaseKernel:
    period_ms: int
    bins: int
    multiplicity: np.ndarray
    heat20: np.ndarray
    heat50: np.ndarray
    sharp: np.ndarray
    g20: float
    g50: float
    gsharp: float


@lru_cache(maxsize=len(CANCEL_PHASE_PERIODS_MS))
def cancel_phase_kernel(period_ms: int) -> CancelPhaseKernel:
    """返回按周期缓存的不可变 Fourier kernel 表。"""

    if isinstance(period_ms, bool) or period_ms not in CANCEL_PHASE_PERIODS_MS:
        raise ValueError("cancel phase period must be 500ms or 1000ms")
    bins = period_ms // 10
    frequency = np.arange(1, bins // 2 + 1, dtype=np.float64)
    multiplicity = np.full(len(frequency), 2.0, dtype=np.float64)
    multiplicity[-1] = 1.0
    heat20 = np.exp(-2.0 * np.pi**2 * (frequency * 20.0 / period_ms) ** 2)
    heat50 = np.exp(-2.0 * np.pi**2 * (frequency * 50.0 / period_ms) ** 2)
    sharp = heat20 - heat50
    if np.any(sharp <= 0.0):  # pragma: no cover - 数学合同防御
        raise RuntimeError("cancel phase sharp kernel must be positive")
    for array in (multiplicity, heat20, heat50, sharp):
        array.setflags(write=False)
    return CancelPhaseKernel(
        period_ms=period_ms,
        bins=bins,
        multiplicity=multiplicity,
        heat20=heat20,
        heat50=heat50,
        sharp=sharp,
        g20=float(np.dot(multiplicity, heat20)),
        g50=float(np.dot(multiplicity, heat50)),
        gsharp=float(np.dot(multiplicity, sharp)),
    )


def compute_cancel_phase_bank(
    *,
    lag_ns: np.ndarray,
    order_index: np.ndarray,
    all_order_count: int,
    order_block_size: int = 256,
) -> np.ndarray:
    """从一张扁平等权事件表一次性返回有序 24 列。"""

    lags, orders, total_orders = _validate_inputs(
        lag_ns,
        order_index,
        all_order_count=all_order_count,
        order_block_size=order_block_size,
    )
    if not len(lags):
        return np.full(24, math.nan, dtype=np.float64)

    lag_ticks = lags // LAG_TICK_NS
    order_counts = np.bincount(orders)
    stable_order = np.argsort(orders, kind="stable")
    values: dict[tuple[str, int, str], float] = {}

    for period_ms in CANCEL_PHASE_PERIODS_MS:
        kernel = cancel_phase_kernel(period_ms)
        phase = (lag_ticks % kernel.bins).astype(np.int64, copy=False)
        cycle = (lag_ticks // kernel.bins).astype(np.int64, copy=False)
        unique_cycle, cycle_inverse = np.unique(cycle, return_inverse=True)
        cycle_phase = np.bincount(
            cycle_inverse * kernel.bins + phase,
            minlength=len(unique_cycle) * kernel.bins,
        ).reshape(len(unique_cycle), kernel.bins)
        cycle_spectrum = np.fft.rfft(cycle_phase, axis=1)[:, 1:]
        pooled_spectrum = np.sum(cycle_spectrum, axis=0)
        pooled_power = np.square(pooled_spectrum.real) + np.square(
            pooled_spectrum.imag
        )
        cycle_self_power = np.sum(
            np.square(cycle_spectrum.real) + np.square(cycle_spectrum.imag),
            axis=0,
        )
        cycle_counts = np.sum(cycle_phase, axis=1, dtype=np.int64)
        order_self_power = _order_self_power(
            phase,
            orders,
            order_counts=order_counts,
            stable_order=stable_order,
            bins=kernel.bins,
            block_size=order_block_size,
        )

        event_count = int(len(phase))
        pair_denominator = float(event_count * (event_count - 1))
        cycle_denominator = float(
            event_count * event_count - np.dot(cycle_counts, cycle_counts)
        )
        order_denominator = float(
            event_count * event_count - np.dot(order_counts, order_counts)
        )
        pooled_off_diagonal = pooled_power - event_count
        cycle_cross_power = pooled_power - cycle_self_power
        order_cross_power = pooled_power - order_self_power

        heat_contracts = (
            (CANCEL_PHASE_HEAT_KERNELS[0], kernel.heat20, kernel.g20),
            (CANCEL_PHASE_HEAT_KERNELS[1], kernel.heat50, kernel.g50),
        )
        for kernel_name, weights, normalizer in heat_contracts:
            event_numerator = _weighted_energy(
                kernel.multiplicity, weights, pooled_off_diagonal
            )
            cycle_numerator = _weighted_energy(
                kernel.multiplicity, weights, cycle_cross_power
            )
            order_numerator = _weighted_energy(
                kernel.multiplicity, weights, order_cross_power
            )
            values[("f136_cancel_phase_kernel_energy", period_ms, kernel_name)] = _ratio(
                event_numerator, pair_denominator * normalizer
            )
            values[("f137_cancel_phase_cross_cycle_coherence", period_ms, kernel_name)] = _ratio(
                cycle_numerator, cycle_denominator * normalizer
            )
            values[("f138_cancel_phase_cross_fitted_total_variation", period_ms, kernel_name)] = _cross_fitted_total_variation(
                cycle_phase,
                unique_cycle,
                weights,
            )
            values[("f139_cancel_phase_kernel_attention_energy", period_ms, kernel_name)] = (
                _ratio(event_numerator, float(total_orders * total_orders) * normalizer)
                if event_count >= 2 and total_orders > 0
                else math.nan
            )
            values[("f140_cancel_phase_cross_order_kernel_energy", period_ms, kernel_name)] = _ratio(
                order_numerator, order_denominator * normalizer
            )

        sharp_event_numerator = _weighted_energy(
            kernel.multiplicity, kernel.sharp, pooled_off_diagonal
        )
        sharp_order_numerator = _weighted_energy(
            kernel.multiplicity, kernel.sharp, order_cross_power
        )
        values[("f141_cancel_phase_sharp_kernel_energy", period_ms, CANCEL_PHASE_SHARP_KERNEL)] = _ratio(
            sharp_event_numerator, pair_denominator * kernel.gsharp
        )
        values[("f142_cancel_phase_cross_order_sharp_kernel_energy", period_ms, CANCEL_PHASE_SHARP_KERNEL)] = _ratio(
            sharp_order_numerator, order_denominator * kernel.gsharp
        )

    result = np.asarray(
        [
            values[(spec.family_id, spec.period_ms, spec.kernel)]
            for spec in expand_cancel_phase_specs()
        ],
        dtype=np.float64,
    )
    result.setflags(write=False)
    return result


def _validate_inputs(
    lag_ns: np.ndarray,
    order_index: np.ndarray,
    *,
    all_order_count: int,
    order_block_size: int,
) -> tuple[np.ndarray, np.ndarray, int]:
    lags = np.asarray(lag_ns)
    orders = np.asarray(order_index)
    if lags.dtype != np.int64 or orders.dtype != np.int64:
        raise TypeError("cancel phase lag_ns and order_index must be int64 arrays")
    if lags.ndim != 1 or orders.ndim != 1 or lags.shape != orders.shape:
        raise ValueError("cancel phase arrays must be aligned one-dimensional arrays")
    if not lags.flags.c_contiguous or not orders.flags.c_contiguous:
        raise ValueError("cancel phase arrays must be contiguous")
    if isinstance(all_order_count, bool) or not isinstance(
        all_order_count, (int, np.integer)
    ):
        raise TypeError("all_order_count must be an integer")
    total_orders = int(all_order_count)
    if total_orders < 0:
        raise ValueError("all_order_count must be non-negative")
    if isinstance(order_block_size, bool) or not isinstance(
        order_block_size, (int, np.integer)
    ) or int(order_block_size) <= 0:
        raise ValueError("order_block_size must be a positive integer")
    if len(lags):
        if np.any((lags < AGE_MIN_NS) | (lags >= AGE_MAX_NS)):
            raise ValueError("cancel phase lag is outside the frozen age band")
        if np.any(lags % LAG_TICK_NS != 0):
            raise ValueError("cancel phase lag must lie on the 10ms grid")
        if np.any(orders < 0):
            raise ValueError("cancel phase order_index must be non-negative")
        unique_orders = np.unique(orders)
        if not np.array_equal(unique_orders, np.arange(len(unique_orders))):
            raise ValueError("cancel phase order_index must be contiguous from zero")
        if total_orders < len(unique_orders):
            raise ValueError("all_order_count cannot be smaller than event order count")
    return lags, orders, total_orders


def _weighted_energy(
    multiplicity: np.ndarray,
    kernel_weight: np.ndarray,
    energy: np.ndarray,
) -> float:
    return float(np.dot(multiplicity * kernel_weight, energy))


def _ratio(numerator: float, denominator: float) -> float:
    return math.nan if denominator <= 0.0 else float(numerator / denominator)


def _cross_fitted_total_variation(
    cycle_phase: np.ndarray,
    cycle_ids: np.ndarray,
    heat_weight: np.ndarray,
) -> float:
    side_a = np.sum(cycle_phase[cycle_ids % 2 == 0], axis=0, dtype=np.float64)
    side_b = np.sum(cycle_phase[cycle_ids % 2 == 1], axis=0, dtype=np.float64)
    count_a = float(np.sum(side_a))
    count_b = float(np.sum(side_b))
    if count_a <= 0.0 or count_b <= 0.0:
        return math.nan
    probability_a = _circular_heat_smooth(side_a / count_a, heat_weight)
    probability_b = _circular_heat_smooth(side_b / count_b, heat_weight)
    uniform = 1.0 / len(side_a)
    residual_a = probability_a - uniform
    residual_b = probability_b - uniform
    a_to_b = 0.5 * float(np.dot(np.sign(residual_a), residual_b))
    b_to_a = 0.5 * float(np.dot(np.sign(residual_b), residual_a))
    return 0.5 * (a_to_b + b_to_a)


def _circular_heat_smooth(
    probability: np.ndarray,
    heat_weight: np.ndarray,
) -> np.ndarray:
    spectrum = np.fft.rfft(probability)
    spectrum[1:] *= heat_weight
    return np.fft.irfft(spectrum, n=len(probability))


def _order_self_power(
    phase: np.ndarray,
    orders: np.ndarray,
    *,
    order_counts: np.ndarray,
    stable_order: np.ndarray,
    bins: int,
    block_size: int,
) -> np.ndarray:
    result = np.zeros(bins // 2, dtype=np.float64)
    sorted_orders = orders[stable_order]
    sorted_phase = phase[stable_order]
    offsets = np.concatenate(
        (np.zeros(1, dtype=np.int64), np.cumsum(order_counts, dtype=np.int64))
    )
    for block_start in range(0, len(order_counts), int(block_size)):
        block_end = min(block_start + int(block_size), len(order_counts))
        event_start = int(offsets[block_start])
        event_end = int(offsets[block_end])
        local_order = sorted_orders[event_start:event_end] - block_start
        local_phase = sorted_phase[event_start:event_end]
        histogram = np.bincount(
            local_order * bins + local_phase,
            minlength=(block_end - block_start) * bins,
        ).reshape(block_end - block_start, bins)
        spectrum = np.fft.rfft(histogram, axis=1)[:, 1:]
        result += np.sum(
            np.square(spectrum.real) + np.square(spectrum.imag), axis=0
        )
    return result
