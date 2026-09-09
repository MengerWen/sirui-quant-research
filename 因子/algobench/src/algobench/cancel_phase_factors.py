"""等权撤单消息相位因子的共享 NumPy 充分统计。"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math

import numpy as np
import pandas as pd

from .cancel_phase_registry import (
    CANCEL_PHASE_HEAT_KERNELS,
    CANCEL_PHASE_PERIODS_MS,
    CANCEL_PHASE_SHARP_KERNEL,
    expand_cancel_phase_specs,
)
from .formal_evaluation_specs import FactorWindowSpec


LAG_TICK_NS = 10_000_000
AGE_MIN_NS = 1_000_000_000
AGE_MAX_NS = 10_000_000_000


@dataclass(frozen=True, slots=True)
class CancelPhaseEventTable:
    """从共享 lifecycle 与 canonical cancel rows 生成的扁平事件表。"""

    lag_ns: np.ndarray
    order_index: np.ndarray
    all_order_count: int

    def __post_init__(self) -> None:
        lags = np.ascontiguousarray(self.lag_ns, dtype=np.int64)
        orders = np.ascontiguousarray(self.order_index, dtype=np.int64)
        if lags.ndim != 1 or orders.ndim != 1 or lags.shape != orders.shape:
            raise ValueError("cancel phase event arrays must be aligned and flat")
        if len(orders):
            unique = np.unique(orders)
            if not np.array_equal(unique, np.arange(len(unique), dtype=np.int64)):
                raise ValueError("cancel phase event order indices must be contiguous")
        lags.setflags(write=False)
        orders.setflags(write=False)
        object.__setattr__(self, "lag_ns", lags)
        object.__setattr__(self, "order_index", orders)
        object.__setattr__(self, "all_order_count", int(self.all_order_count))

    def phase_bins(self, period_ms: int) -> np.ndarray:
        kernel = cancel_phase_kernel(period_ms)
        values = np.ascontiguousarray(
            (self.lag_ns // LAG_TICK_NS) % kernel.bins,
            dtype=np.int64,
        )
        values.setflags(write=False)
        return values

    def cycle_indices(self, period_ms: int) -> np.ndarray:
        kernel = cancel_phase_kernel(period_ms)
        values = np.ascontiguousarray(
            (self.lag_ns // LAG_TICK_NS) // kernel.bins,
            dtype=np.int64,
        )
        values.setflags(write=False)
        return values


def build_cancel_phase_event_table(
    lifecycle: pd.DataFrame,
    canonical_events: pd.DataFrame,
    *,
    window_spec: FactorWindowSpec,
    direction: str = "total",
) -> CancelPhaseEventTable:
    """通过复合订单键一次性匹配窗口内合格撤单消息。"""

    if direction not in ("total", "buy", "sell"):
        raise ValueError("cancel phase direction must be total, buy or sell")
    if not isinstance(lifecycle, pd.DataFrame) or not isinstance(
        canonical_events, pd.DataFrame
    ):
        raise TypeError("cancel phase extraction requires DataFrame boundaries")
    if not isinstance(window_spec, FactorWindowSpec):
        raise TypeError("cancel phase extraction requires a FactorWindowSpec")
    lifecycle_required = {
        "channel_no",
        "order_id",
        "submit_ts",
        "count_eligible_pre",
        "conservation_ok",
        "ref_complete",
        "anomaly_reasons",
        "observable_for_lifecycle",
    }
    if direction != "total":
        lifecycle_required.add("side")
    cancel_required = {"channel_no", "order_id", "etype", "ts"}
    missing_lifecycle = sorted(lifecycle_required.difference(lifecycle.columns))
    missing_cancel = sorted(cancel_required.difference(canonical_events.columns))
    if missing_lifecycle:
        raise ValueError(f"cancel phase lifecycle missing columns: {missing_lifecycle}")
    if missing_cancel:
        raise ValueError(f"cancel phase canonical events missing columns: {missing_cancel}")

    channel = lifecycle["channel_no"].to_numpy(dtype=np.int64, copy=True)
    order = lifecycle["order_id"].to_numpy(dtype=np.int64, copy=True)
    key_pairs = np.column_stack((channel, order))
    if len(key_pairs) and len(np.unique(key_pairs, axis=0)) != len(key_pairs):
        raise ValueError("cancel phase lifecycle contains duplicate composite order keys")
    submit_ts = pd.to_datetime(lifecycle["submit_ts"], errors="raise").astype("datetime64[ns]")
    if submit_ts.isna().any():
        raise ValueError("cancel phase lifecycle contains missing submit timestamps")
    submit_ns = submit_ts.array.asi8.copy()

    eligible = lifecycle["count_eligible_pre"].to_numpy(dtype=bool, copy=True)
    conservation = lifecycle["conservation_ok"].to_numpy(dtype=bool, copy=True)
    complete = lifecycle["ref_complete"].to_numpy(dtype=bool, copy=True)
    observable = lifecycle["observable_for_lifecycle"].to_numpy(dtype=bool, copy=True)
    has_anomaly = np.fromiter(
        (bool(value) for value in lifecycle["anomaly_reasons"]),
        dtype=bool,
        count=len(lifecycle),
    )
    inconsistent = observable & (~conservation | ~complete | has_anomaly)
    if np.any(inconsistent):
        raise ValueError("cancel phase lifecycle contract is internally inconsistent")

    if not canonical_events.empty:
        canonical_ts = pd.to_datetime(canonical_events["ts"], errors="raise").astype("datetime64[ns]")
        if canonical_ts.isna().any():
            raise ValueError("cancel phase canonical events contain missing timestamps")
    else:
        canonical_ts = pd.Series([], index=canonical_events.index, dtype="datetime64[ns]")
    if submit_ts.empty and canonical_ts.empty:
        return CancelPhaseEventTable(
            np.empty(0, dtype=np.int64),
            np.empty(0, dtype=np.int64),
            0,
        )
    day_values = np.concatenate(
        (
            submit_ts.dt.normalize().array.asi8,
            canonical_ts.dt.normalize().array.asi8,
        )
    )
    days = np.unique(day_values)
    if len(days) != 1:
        raise ValueError("cancel phase extraction requires one stock-day")
    day_ns = int(days[0])
    window_start_ns = day_ns + _time_ns(window_spec.evidence_start)
    window_end_ns = day_ns + _time_ns(window_spec.evidence_end_exclusive)
    submit_in_window = (submit_ns >= window_start_ns) & (submit_ns < window_end_ns)
    valid_lifecycle = eligible & observable & conservation & complete & ~has_anomaly & submit_in_window
    if direction != "total":
        sides = lifecycle["side"].astype(str)
        if not sides.loc[valid_lifecycle].isin(("B", "S")).all():
            raise ValueError("eligible cancel phase orders require known B/S direction")
        valid_lifecycle &= sides.eq("B" if direction == "buy" else "S").to_numpy()
    valid_positions = np.flatnonzero(valid_lifecycle).astype(np.int64, copy=False)
    all_order_count = int(len(valid_positions))

    cancel_kind = canonical_events["etype"].astype(str).eq("cancel").to_numpy()
    cancel_ns_all = canonical_ts.array.asi8.copy()
    cancel_in_window = (cancel_ns_all >= window_start_ns) & (
        cancel_ns_all < window_end_ns
    )
    selected_cancel = np.flatnonzero(cancel_kind & cancel_in_window)
    if not len(selected_cancel) or not len(valid_positions):
        return CancelPhaseEventTable(
            np.empty(0, dtype=np.int64),
            np.empty(0, dtype=np.int64),
            all_order_count,
        )

    key_dtype = np.dtype([("channel", "<i8"), ("order", "<i8")])
    lifecycle_keys = np.empty(len(valid_positions), dtype=key_dtype)
    lifecycle_keys["channel"] = channel[valid_positions]
    lifecycle_keys["order"] = order[valid_positions]
    key_order = np.argsort(lifecycle_keys, order=("channel", "order"), kind="stable")
    sorted_keys = lifecycle_keys[key_order]

    cancel_keys = np.empty(len(selected_cancel), dtype=key_dtype)
    cancel_keys["channel"] = canonical_events["channel_no"].to_numpy(
        dtype=np.int64, copy=False
    )[selected_cancel]
    cancel_keys["order"] = canonical_events["order_id"].to_numpy(
        dtype=np.int64, copy=False
    )[selected_cancel]
    insertion = np.searchsorted(sorted_keys, cancel_keys)
    in_bounds = insertion < len(sorted_keys)
    matched = np.zeros(len(cancel_keys), dtype=bool)
    matched[in_bounds] = sorted_keys[insertion[in_bounds]] == cancel_keys[in_bounds]
    matched_cancel_positions = selected_cancel[matched]
    if not len(matched_cancel_positions):
        return CancelPhaseEventTable(
            np.empty(0, dtype=np.int64),
            np.empty(0, dtype=np.int64),
            all_order_count,
        )
    matched_lifecycle_positions = valid_positions[key_order[insertion[matched]]]
    lags = cancel_ns_all[matched_cancel_positions] - submit_ns[matched_lifecycle_positions]
    if np.any(lags < 0):
        raise ValueError("cancel phase matched cancellation precedes its submission")
    if np.any(lags % LAG_TICK_NS != 0):
        raise ValueError("cancel phase lag must lie on the 10ms grid")
    in_age = (lags >= AGE_MIN_NS) & (lags < AGE_MAX_NS)
    lags = lags[in_age]
    matched_lifecycle_positions = matched_lifecycle_positions[in_age]

    order_indices = _stable_contiguous_codes(matched_lifecycle_positions)
    return CancelPhaseEventTable(
        np.ascontiguousarray(lags, dtype=np.int64),
        order_indices,
        all_order_count,
    )


def _time_ns(value) -> int:
    return int(
        (
            value.hour * 3_600
            + value.minute * 60
            + value.second
        )
        * 1_000_000_000
        + value.microsecond * 1_000
    )


def _stable_contiguous_codes(values: np.ndarray) -> np.ndarray:
    if not len(values):
        return np.empty(0, dtype=np.int64)
    _, first_position, sorted_inverse = np.unique(
        values,
        return_index=True,
        return_inverse=True,
    )
    first_seen_order = np.argsort(first_position, kind="stable")
    remap = np.empty(len(first_seen_order), dtype=np.int64)
    remap[first_seen_order] = np.arange(len(first_seen_order), dtype=np.int64)
    return np.ascontiguousarray(remap[sorted_inverse], dtype=np.int64)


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
            values[("cph01_cancel_phase_kernel_energy", period_ms, kernel_name)] = _ratio(
                event_numerator, pair_denominator * normalizer
            )
            values[("cph02_cancel_phase_cross_cycle_coherence", period_ms, kernel_name)] = _ratio(
                cycle_numerator, cycle_denominator * normalizer
            )
            values[("cph03_cancel_phase_cross_fitted_total_variation", period_ms, kernel_name)] = _cross_fitted_total_variation(
                cycle_phase,
                unique_cycle,
                weights,
            )
            values[("cph04_cancel_phase_kernel_attention_energy", period_ms, kernel_name)] = (
                _ratio(event_numerator, float(total_orders * total_orders) * normalizer)
                if event_count >= 2 and total_orders > 0
                else math.nan
            )
            values[("cph05_cancel_phase_cross_order_kernel_energy", period_ms, kernel_name)] = _ratio(
                order_numerator, order_denominator * normalizer
            )

        sharp_event_numerator = _weighted_energy(
            kernel.multiplicity, kernel.sharp, pooled_off_diagonal
        )
        sharp_order_numerator = _weighted_energy(
            kernel.multiplicity, kernel.sharp, order_cross_power
        )
        values[("cph06_cancel_phase_sharp_kernel_energy", period_ms, CANCEL_PHASE_SHARP_KERNEL)] = _ratio(
            sharp_event_numerator, pair_denominator * kernel.gsharp
        )
        values[("cph07_cancel_phase_cross_order_sharp_kernel_energy", period_ms, CANCEL_PHASE_SHARP_KERNEL)] = _ratio(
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
