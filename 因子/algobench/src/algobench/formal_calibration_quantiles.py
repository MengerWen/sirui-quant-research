"""Exact hierarchical supports for structural calibration."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
from typing import Callable, Mapping, Sequence

import numpy as np

try:
    from numba import njit
    from numba.typed import List
except ImportError:
    njit = None


SUPPORT_SCHEMA_VERSION = "open5m-calibration-weighted-support-v2"
_REDUCTION_ARRAY_BUDGET = 72 * 1024**3


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


@dataclass(frozen=True)
class WeightedSupportRun:
    """A sorted, run-length encoded exact support."""

    values: np.ndarray
    weights: np.ndarray
    eligible_observations: int

    def __post_init__(self) -> None:
        values = np.asarray(self.values, dtype=np.float64)
        weights = np.asarray(self.weights, dtype=np.float64)
        if values.ndim != 1 or weights.ndim != 1 or len(values) != len(weights):
            raise ValueError("support values and weights must be equal one-dimensional arrays")
        if not np.isfinite(values).all() or not np.isfinite(weights).all():
            raise ValueError("support values and weights must be finite")
        if np.any(weights <= 0.0):
            raise ValueError("support weights must be strictly positive")
        if len(values) and np.any(values[1:] <= values[:-1]):
            raise ValueError("support values must be strictly increasing")
        eligible = int(self.eligible_observations)
        if eligible < 0 or eligible != self.eligible_observations:
            raise ValueError("eligible_observations must be a non-negative integer")
        if (eligible == 0) != (len(values) == 0):
            raise ValueError("empty supports and eligible_observations must agree")
        values = np.ascontiguousarray(values)
        weights = np.ascontiguousarray(weights)
        values.setflags(write=False)
        weights.setflags(write=False)
        object.__setattr__(self, "values", values)
        object.__setattr__(self, "weights", weights)
        object.__setattr__(self, "eligible_observations", eligible)

    @classmethod
    def empty(cls) -> "WeightedSupportRun":
        return cls(np.empty(0, dtype=np.float64), np.empty(0, dtype=np.float64), 0)

    @property
    def total_weight(self) -> float:
        return math.fsum(map(float, self.weights))

    def to_artifact(self, *, weight_level: str) -> dict[str, object]:
        if not weight_level:
            raise ValueError("weight_level must not be empty")
        core = {
            "schema_version": SUPPORT_SCHEMA_VERSION,
            "dtype": "float64",
            "sort_order": "ascending",
            "weight_level": str(weight_level),
            "eligible_observations": self.eligible_observations,
            "values": self.values.tolist(),
            "weights": self.weights.tolist(),
        }
        return {**core, "content_sha256": hashlib.sha256(_canonical_json(core)).hexdigest()}

    @classmethod
    def from_artifact(cls, artifact: Mapping[str, object]) -> "WeightedSupportRun":
        core = {key: value for key, value in artifact.items() if key != "content_sha256"}
        if artifact.get("schema_version") != SUPPORT_SCHEMA_VERSION:
            raise ValueError("support schema version mismatch")
        if artifact.get("dtype") != "float64" or artifact.get("sort_order") != "ascending":
            raise ValueError("support dtype or ordering contract mismatch")
        if not str(artifact.get("weight_level", "")):
            raise ValueError("support weight level is missing")
        expected = hashlib.sha256(_canonical_json(core)).hexdigest()
        if artifact.get("content_sha256") != expected:
            raise ValueError("support content hash mismatch")
        try:
            return cls(
                np.asarray(artifact["values"], dtype=np.float64),
                np.asarray(artifact["weights"], dtype=np.float64),
                int(artifact["eligible_observations"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("invalid weighted support artifact") from exc


def _rle(values: np.ndarray, weights: np.ndarray, eligible: int) -> WeightedSupportRun:
    if len(values) == 0:
        return WeightedSupportRun.empty()
    order = np.argsort(values, kind="mergesort")
    ordered_values = values[order]
    ordered_weights = weights[order]
    unique, starts, counts = np.unique(
        ordered_values,
        return_index=True,
        return_counts=True,
    )
    grouped = np.empty(len(unique), dtype=np.float64)
    single = counts == 1
    grouped[single] = ordered_weights[starts[single]]
    for position in np.flatnonzero(~single):
        start = int(starts[position])
        stop = start + int(counts[position])
        grouped[position] = math.fsum(
            sorted(float(value) for value in ordered_weights[start:stop])
        )
    return WeightedSupportRun(unique, grouped, eligible)


def reduce_stock_day(values: np.ndarray) -> WeightedSupportRun:
    from .formal_stock_support_native import stock_support_arrays, stock_support_function

    sample = np.asarray(values, dtype=np.float64)
    if sample.ndim != 1:
        raise ValueError("stock-day values must be one-dimensional")
    native = stock_support_function()
    if native is not None:
        return WeightedSupportRun(*stock_support_arrays(native, sample))
    sample = sample[np.isfinite(sample)]
    if len(sample) == 0:
        return WeightedSupportRun.empty()
    return _rle(sample, np.full(len(sample), 1.0 / len(sample)), len(sample))


def _sum_sorted_positive(values, count, partials):
    """误差无损展开及末尾半偶修正，保持 math.fsum 的正权重合同。"""
    size = 0
    for position in range(count):
        x = values[position]
        used = 0
        for i in range(size):
            y = partials[i]
            if abs(x) < abs(y):
                x, y = y, x
            high = x + y
            low = y - (high - x)
            if low != 0.:
                partials[used] = low
                used += 1
            x = high
        partials[used] = x
        size = used + 1
    high = 0.
    low = 0.
    if size:
        size -= 1
        high = partials[size]
        while size:
            x = high
            size -= 1
            y = partials[size]
            high = x + y
            low = y - (high - x)
            if low != 0.:
                break
        if size and ((low < 0. and partials[size-1] < 0.) or (low > 0. and partials[size-1] > 0.)):
            y = low * 2.
            x = high + y
            if y == x - high:
                high = x
    return high


def _heap_less(a, b, heads):
    va, vb = heads[a], heads[b]
    return va < vb or (va == vb and a < b)


def _merge_sorted_runs(values, weights, denominators, output_values, output_weights):
    count = len(values)
    if count == 2:
        left, right = values[0], values[1]
        wl, wr = weights[0], weights[1]
        i = j = emitted = 0
        while i < len(left) and j < len(right):
            if left[i] == right[j]:
                output_values[emitted] = left[i]
                output_weights[emitted] = wl[i]/denominators[0] + wr[j]/denominators[1]
                i += 1
                j += 1
            elif left[i] < right[j]:
                output_values[emitted] = left[i]
                output_weights[emitted] = wl[i]/denominators[0]
                i += 1
            else:
                output_values[emitted] = right[j]
                output_weights[emitted] = wr[j]/denominators[1]
                j += 1
            emitted += 1
        for position in range(i, len(left)):
            output_values[emitted] = left[position]
            output_weights[emitted] = wl[position]/denominators[0]
            emitted += 1
        for position in range(j, len(right)):
            output_values[emitted] = right[position]
            output_weights[emitted] = wr[position]/denominators[1]
            emitted += 1
        return emitted
    positions = np.zeros(count, dtype=np.int64)
    heads = np.array([run[0] for run in values])
    heap = np.arange(count, dtype=np.int64)
    active = count
    group = np.empty(count, dtype=np.float64)
    partials = np.empty(count, dtype=np.float64)
    for root in range(count // 2 - 1, -1, -1):
        current = root
        while 2 * current + 1 < active:
            child = 2 * current + 1
            if child + 1 < active and _heap_less(heap[child+1], heap[child], heads):
                child += 1
            if not _heap_less(heap[child], heap[current], heads):
                break
            heap[current], heap[child] = heap[child], heap[current]
            current = child
    emitted = 0
    while active:
        key = heads[heap[0]]
        members = 0
        while active and heads[heap[0]] == key:
            run = heap[0]
            group[members] = weights[run][positions[run]] / denominators[run]
            members += 1
            positions[run] += 1
            if positions[run] == len(values[run]):
                active -= 1
                heap[0] = heap[active]
            else:
                heads[run] = values[run][positions[run]]
            current = 0
            while 2 * current + 1 < active:
                child = 2 * current + 1
                if child + 1 < active and _heap_less(heap[child+1], heap[child], heads):
                    child += 1
                if not _heap_less(heap[child], heap[current], heads):
                    break
                heap[current], heap[child] = heap[child], heap[current]
                current = child
        output_values[emitted] = key
        if members == 1:
            output_weights[emitted] = group[0]
        else:
            ordered = np.sort(group[:members])
            output_weights[emitted] = _sum_sorted_positive(ordered, members, partials)
        emitted += 1
    return emitted


if njit:
    _sum_sorted_positive = njit(cache=True, nogil=True)(_sum_sorted_positive)
    _heap_less = njit(cache=True, inline="always")(_heap_less)
    _merge_sorted_runs = njit(cache=True, nogil=True)(_merge_sorted_runs)


def _merge_equal(runs: Sequence[WeightedSupportRun], *, sorted_merge: bool = True) -> WeightedSupportRun:
    present = tuple(run for run in runs if run.eligible_observations > 0)
    if not present:
        return WeightedSupportRun.empty()
    if len(present) == 1:
        run = present[0]
        total = run.total_weight
        if total <= 0.0:
            raise ValueError("support run has no positive total weight")
        return WeightedSupportRun(run.values, run.weights / total, run.eligible_observations)
    capacity = sum(len(run.values) for run in present)
    if sorted_merge and capacity * 48 > _REDUCTION_ARRAY_BUDGET:
        raise MemoryError("exact support reduction exceeds its 72 GiB array admission budget")
    if not sorted_merge and capacity * 96 > _REDUCTION_ARRAY_BUDGET:
        raise MemoryError("daily stock support reduction exceeds its 72 GiB array admission budget")
    from .formal_stock_support_native import merge_support_arrays, merge_support_function
    native = merge_support_function()
    if native is not None:
        return WeightedSupportRun(*merge_support_arrays(native, present, capacity))
    if not sorted_merge:
        return _rle(np.concatenate([run.values for run in present]),
            np.concatenate([run.weights / (run.total_weight * len(present)) for run in present]),
            sum(run.eligible_observations for run in present))
    values = List() if njit else []
    weights = List() if njit else []
    denominators = np.empty(len(present), dtype=np.float64)
    for position, run in enumerate(present):
        total = run.total_weight
        if total <= 0.0:
            raise ValueError("support run has no positive total weight")
        values.append(run.values)
        weights.append(run.weights)
        denominators[position] = total * len(present)
    merged_values = np.empty(capacity, dtype=np.float64)
    merged_weights = np.empty(capacity, dtype=np.float64)
    length = _merge_sorted_runs(values, weights, denominators, merged_values, merged_weights)
    if length < capacity // 2:
        merged_values = merged_values[:length].copy()
        merged_weights = merged_weights[:length].copy()
    return WeightedSupportRun(
        merged_values[:length],
        merged_weights[:length],
        sum(run.eligible_observations for run in present),
    )


def merge_equal_stock_days(runs: Sequence[WeightedSupportRun]) -> WeightedSupportRun:
    return _merge_equal(runs, sorted_merge=False)


def minimum_quantile_certificate(counts, *, population_size, maximum_observations,
                                  probability, lower_bound):
    """由等权股票在共同最小值上的整数频数证明分位数；未观察分布取最坏界。"""
    from fractions import Fraction
    if (type(population_size) is not int or population_size<=0 or
            type(maximum_observations) is not int or maximum_observations<=0 or
            not math.isfinite(lower_bound) or not math.isfinite(probability) or
            not 0<probability<1 or len(counts)>population_size):
        raise ValueError('minimum quantile certificate requires bounded positive population and probability')
    mass_units=0
    mass_denominator=2**64
    empty=observations=0
    for at_minimum,total in counts:
        if (type(at_minimum) is not int or type(total) is not int or
                not 0<=at_minimum<=total):
            raise ValueError('minimum quantile certificate requires exact integer frequencies')
        if total:
            mass_units+=(at_minimum*mass_denominator)//total
        else:
            empty+=1
        observations+=total
    if observations>maximum_observations:
        raise ValueError('observed supports exceed their complete population bound')
    possible_nonempty=population_size-empty
    if not possible_nonempty or not mass_units:
        return None
    # 正权重 RLE、两次归一化、fsum 和累计比较均计入；使用双精度 epsilon 放宽单位舍入。
    operations=64*(maximum_observations+population_size+1)
    if operations>=2**52:
        return None
    error=4*Fraction(operations,2**52-operations)
    lower_cdf=Fraction(mass_units,mass_denominator*possible_nonempty)
    if lower_cdf<=Fraction.from_float(float(probability))+error:
        return None
    return dict(value=float(lower_bound),probability=float(probability),
        population_size=population_size,completed_stock_days=len(counts),
        known_empty_stock_days=empty,remaining_stock_days=population_size-len(counts),
        maximum_observations=maximum_observations,observed_observations=observations,
        mass_quantization_denominator=mass_denominator,
        lower_cdf_numerator=lower_cdf.numerator,lower_cdf_denominator=lower_cdf.denominator,
        floating_guard_numerator=error.numerator,floating_guard_denominator=error.denominator)


def merge_equal_dates(runs: Sequence[WeightedSupportRun]) -> WeightedSupportRun:
    return _merge_equal(runs)


def _compensated_cumulative(weights, cumulative):
    running = 0.
    compensation = 0.
    for index in range(len(weights)):
        corrected = weights[index] - compensation
        updated = running + corrected
        compensation = (updated - running) - corrected
        running = updated
        cumulative[index] = running


if njit:
    _compensated_cumulative = njit(cache=True, nogil=True)(_compensated_cumulative)


def right_continuous_quantiles(
    runs: Sequence[WeightedSupportRun], probabilities: Sequence[float]
) -> dict[float, float]:
    probabilities_array = np.asarray(probabilities, dtype=np.float64)
    if probabilities_array.ndim != 1 or not len(probabilities_array):
        raise ValueError("probabilities must be a non-empty one-dimensional sequence")
    if not np.isfinite(probabilities_array).all() or np.any(
        (probabilities_array < 0.0) | (probabilities_array > 1.0)
    ):
        raise ValueError("probabilities must be finite values in [0, 1]")
    from .formal_stock_support_native import support_quantile_function, support_quantile_positions
    native = support_quantile_function()
    if native is not None:
        present = [run for run in runs if run.eligible_observations > 0]
        if not present:
            raise ValueError("exact quantiles require at least one eligible observation")
        single = len(present) == 1
        support = present[0] if single else _merge_equal(present)
        positions = support_quantile_positions(native, support.weights, probabilities_array, normalize=single)
        return {float(q): float(support.values[i]) for q, i in zip(probabilities_array, positions, strict=True)}
    merged = _merge_equal(runs)
    if merged.eligible_observations == 0:
        raise ValueError("exact quantiles require at least one eligible observation")
    cumulative = np.empty_like(merged.weights, dtype=np.float64)
    _compensated_cumulative(merged.weights, cumulative)
    total = merged.total_weight
    cumulative[-1] = total
    positions = np.searchsorted(cumulative, probabilities_array * total, side="left")
    positions = np.minimum(positions, len(merged.values) - 1)
    return {
        float(probability): float(merged.values[position])
        for probability, position in zip(probabilities_array, positions, strict=True)
    }


def _append_positive_partial(value, partials, size):
    used = 0
    for position in range(size):
        other = partials[position]
        if abs(value) < abs(other):
            value, other = other, value
        high = value + other
        low = other - (high - value)
        if low != 0.:
            partials[used] = low
            used += 1
        value = high
    partials[used] = value
    return used + 1


def _finish_positive_partials(partials, size):
    high = low = 0.
    if size:
        size -= 1
        high = partials[size]
        while size:
            value = high
            size -= 1
            other = partials[size]
            high = value + other
            low = other - (high - value)
            if low != 0.:
                break
        if size and ((low < 0. and partials[size-1] < 0.) or (low > 0. and partials[size-1] > 0.)):
            other = low * 2.
            value = high + other
            if other == value - high:
                high = value
    return high


def _stream_sorted_phase(values, weights, denominators, mode, divisor, thresholds):
    count = len(values)
    positions = np.zeros(count, dtype=np.int64)
    heads = np.array([run[0] for run in values])
    heap = np.arange(count, dtype=np.int64)
    active = count
    group = np.empty(count, dtype=np.float64)
    group_partials = np.empty(count, dtype=np.float64)
    sum_partials = np.empty(128, dtype=np.float64)
    sum_size = 0
    output = np.empty(len(thresholds), dtype=np.float64)
    emitted = assigned = 0
    running = compensation = 0.
    key = 0.
    for root in range(count // 2 - 1, -1, -1):
        current = root
        while 2 * current + 1 < active:
            child = 2 * current + 1
            if child + 1 < active and _heap_less(heap[child+1], heap[child], heads):
                child += 1
            if not _heap_less(heap[child], heap[current], heads):
                break
            heap[current], heap[child] = heap[child], heap[current]
            current = child
    while active:
        key = heads[heap[0]]
        members = 0
        while active and heads[heap[0]] == key:
            run = heap[0]
            group[members] = weights[run][positions[run]] / denominators[run]
            members += 1
            positions[run] += 1
            if positions[run] == len(values[run]):
                active -= 1
                heap[0] = heap[active]
            else:
                heads[run] = values[run][positions[run]]
            current = 0
            while 2 * current + 1 < active:
                child = 2 * current + 1
                if child + 1 < active and _heap_less(heap[child+1], heap[child], heads):
                    child += 1
                if not _heap_less(heap[child], heap[current], heads):
                    break
                heap[current], heap[child] = heap[child], heap[current]
                current = child
        weight = group[0] if members == 1 else _sum_sorted_positive(
            np.sort(group[:members]), members, group_partials)
        if mode:
            weight /= divisor
        if not np.isfinite(weight) or weight <= 0.:
            raise ValueError("support weights must be strictly positive and finite")
        emitted += 1
        if mode < 2:
            sum_size = _append_positive_partial(weight, sum_partials, sum_size)
        else:
            corrected = weight - compensation
            updated = running + corrected
            compensation = (updated - running) - corrected
            running = updated
            while assigned < len(thresholds) and running >= thresholds[assigned]:
                output[assigned] = key
                assigned += 1
            if assigned == len(thresholds):
                return running, output, emitted
    if mode < 2:
        return _finish_positive_partials(sum_partials, sum_size), output, emitted
    # 与累计数组末项写入精确总权重及搜索位置截断的合同一致。
    for position in range(assigned, len(thresholds)):
        output[position] = key
    return running, output, emitted


if njit:
    _append_positive_partial = njit(cache=True, nogil=True)(_append_positive_partial)
    _finish_positive_partials = njit(cache=True, nogil=True)(_finish_positive_partials)
    _stream_sorted_phase = njit(cache=True, nogil=True)(_stream_sorted_phase)


def equal_date_quantiles(runs: Sequence[WeightedSupportRun], probabilities: Sequence[float], *,
                         progress_callback: Callable[[Mapping[str, object]], None] | None = None) -> dict[float, float]:
    """日期等权合并后的右连续分位数，保留两次归一化与精确求和顺序。"""
    present = tuple(run for run in runs if run.eligible_observations > 0)
    if not present:
        raise ValueError("exact quantiles require at least one eligible observation")
    requested = np.asarray(probabilities, dtype=np.float64)
    if requested.ndim != 1 or not len(requested):
        raise ValueError("probabilities must be a non-empty one-dimensional sequence")
    if not np.isfinite(requested).all() or np.any((requested < 0.) | (requested > 1.)):
        raise ValueError("probabilities must be finite values in [0, 1]")
    capacity = sum(len(run.values) for run in present)
    if capacity * 48 <= _REDUCTION_ARRAY_BUDGET:
        return right_continuous_quantiles((merge_equal_dates(present),), requested)
    workspace_bytes = len(present) * 64 + 128 * 8 + len(requested) * 48
    input_bytes = sum(run.values.nbytes + run.weights.nbytes for run in present)
    if input_bytes + workspace_bytes > _REDUCTION_ARRAY_BUDGET:
        raise MemoryError("exact quantile inputs exceed the reduction array admission budget")
    values = List() if njit else []
    weights = List() if njit else []
    denominators = np.empty(len(present), dtype=np.float64)
    for position, run in enumerate(present):
        values.append(run.values)
        weights.append(run.weights)
        denominators[position] = run.total_weight * len(present)
    ordered = np.sort(requested)
    total = 1.
    merged_total = 1.
    for mode in range(3):
        if progress_callback is not None:
            progress_callback({"reduction_pass": mode + 1, "reduction_pass_count": 3,
                "input_support_values": capacity, "input_array_bytes": input_bytes,
                "workspace_array_bytes": workspace_bytes})
        thresholds = ordered * total
        mass, selected, _ = _stream_sorted_phase(values, weights, denominators, mode,
                                                merged_total, thresholds)
        if mode == 0:
            merged_total = mass
        elif mode == 1:
            total = mass
    return {float(probability): float(value) for probability, value in zip(ordered, selected, strict=True)}


def write_support_run(path: Path, run: WeightedSupportRun, *, weight_level: str) -> dict[str, object]:
    artifact = run.to_artifact(weight_level=weight_level)
    encoded = _canonical_json(artifact)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.pending")
    temporary.write_bytes(encoded)
    temporary.replace(path)
    return artifact


def read_support_run(path: Path) -> WeightedSupportRun:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError("weighted support file must contain a mapping")
    return WeightedSupportRun.from_artifact(payload)
