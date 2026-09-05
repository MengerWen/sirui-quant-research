"""Exact hierarchical supports for structural calibration."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import uuid
from typing import Mapping, Sequence

import numpy as np


SUPPORT_SCHEMA_VERSION = "open5m-calibration-weighted-support-v2"
_EXTERNAL_MERGE_MIN_VALUES = 2_000_000
_EXTERNAL_MERGE_SCAN_VALUES = 4_000_000
_EXTERNAL_MERGE_WEIGHT_VALUES = 100_000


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
    sample = np.asarray(values, dtype=np.float64)
    if sample.ndim != 1:
        raise ValueError("stock-day values must be one-dimensional")
    sample = sample[np.isfinite(sample)]
    if len(sample) == 0:
        return WeightedSupportRun.empty()
    return _rle(sample, np.full(len(sample), 1.0 / len(sample)), len(sample))


def _mapped_array(
    workspace: Path, label: str, dtype: np.dtype | type, length: int
) -> tuple[Path, np.memmap]:
    workspace.mkdir(parents=True, exist_ok=True)
    path = workspace / f"{label}-{uuid.uuid4().hex}.bin"
    with path.open("xb+") as handle:
        handle.truncate(np.dtype(dtype).itemsize * length)
        array = np.memmap(handle, dtype=dtype, mode="r+", shape=(length,))
        if os.name == "posix":
            # 映射保留文件生命期，进程退出后由系统释放，无须上传排序中间文件。
            path.unlink()
    return path, array


def _unlink_mapping(path: Path, array: np.memmap) -> None:
    if os.name == "posix":
        # POSIX 映射在 unlink 后仍可读写；临时数据无需同步到持久存储。
        path.unlink(missing_ok=True)
    else:
        array.flush()


def _merge_equal_external(
    present: Sequence[WeightedSupportRun], workspace: Path, total_length: int
) -> WeightedSupportRun:
    combined_path, combined_values = _mapped_array(
        workspace, "combined-values", np.float64, total_length
    )
    cursor = 0
    for run in present:
        stop = cursor + len(run.values)
        combined_values[cursor:stop] = run.values
        cursor = stop
    combined_values.sort(kind="quicksort")

    unique_count = 0
    previous: float | None = None
    for start in range(0, total_length, _EXTERNAL_MERGE_SCAN_VALUES):
        chunk = np.asarray(
            combined_values[start : min(start + _EXTERNAL_MERGE_SCAN_VALUES, total_length)]
        )
        if len(chunk):
            unique_count += int(np.count_nonzero(chunk[1:] != chunk[:-1]))
            unique_count += int(previous is None or chunk[0] != previous)
            previous = float(chunk[-1])

    values_path, merged_values = _mapped_array(
        workspace, "merged-values", np.float64, unique_count
    )
    cursor = 0
    previous = None
    for start in range(0, total_length, _EXTERNAL_MERGE_SCAN_VALUES):
        chunk = np.asarray(
            combined_values[start : min(start + _EXTERNAL_MERGE_SCAN_VALUES, total_length)]
        )
        keep = np.empty(len(chunk), dtype=np.bool_)
        keep[0] = previous is None or chunk[0] != previous
        keep[1:] = chunk[1:] != chunk[:-1]
        selected = chunk[keep]
        merged_values[cursor : cursor + len(selected)] = selected
        cursor += len(selected)
        previous = float(chunk[-1])
    del chunk, keep, selected
    _unlink_mapping(combined_path, combined_values)
    combined_values._mmap.close()
    del combined_values
    if combined_path.exists():
        combined_path.unlink()

    weights_path, merged_weights = _mapped_array(
        workspace, "merged-weights", np.float64, unique_count
    )
    run_count = len(present)
    denominators = []
    for run in present:
        total = run.total_weight
        if total <= 0.0:
            raise ValueError("support run has no positive total weight")
        denominators.append(total * run_count)
    # 按完整的不同值分块；同一个值的所有日期贡献始终在同一块内精确求和。
    for start in range(0, unique_count, _EXTERNAL_MERGE_WEIGHT_VALUES):
        stop = min(start + _EXTERNAL_MERGE_WEIGHT_VALUES, unique_count)
        block_values = merged_values[start:stop]
        block_weights = merged_weights[start:stop]
        contribution_counts = np.zeros(stop - start, dtype=np.uint32)
        duplicate_weights: dict[int, list[float]] = {}
        for run, denominator in zip(present, denominators, strict=True):
            left = int(np.searchsorted(run.values, block_values[0], side="left"))
            right = int(np.searchsorted(run.values, block_values[-1], side="right"))
            if left == right:
                continue
            normalized = run.weights[left:right] / denominator
            positions = np.searchsorted(block_values, run.values[left:right])
            new = contribution_counts[positions] == 0
            block_weights[positions[new]] = normalized[new]
            for position, weight in zip(positions[~new], normalized[~new], strict=True):
                key = int(position)
                contributions = duplicate_weights.get(key)
                if contributions is None:
                    contributions = [float(block_weights[key])]
                    duplicate_weights[key] = contributions
                contributions.append(float(weight))
            contribution_counts[positions] += 1
        for position, contributions in duplicate_weights.items():
            block_weights[position] = math.fsum(sorted(contributions))
    _unlink_mapping(values_path, merged_values)
    _unlink_mapping(weights_path, merged_weights)
    return WeightedSupportRun(
        merged_values,
        merged_weights,
        sum(run.eligible_observations for run in present),
    )


def _merge_equal(
    runs: Sequence[WeightedSupportRun], *, workspace: Path | None = None
) -> WeightedSupportRun:
    present = tuple(run for run in runs if run.eligible_observations > 0)
    if not present:
        return WeightedSupportRun.empty()
    total_length = sum(len(run.values) for run in present)
    if workspace is not None and total_length >= _EXTERNAL_MERGE_MIN_VALUES:
        return _merge_equal_external(present, workspace.resolve(), total_length)
    combined_values = np.empty(total_length, dtype=np.float64)
    cursor = 0
    for run in present:
        stop = cursor + len(run.values)
        combined_values[cursor:stop] = run.values
        cursor = stop

    # Sorting only the values avoids the full-sized permutation and reordered
    # value/weight copies that made exact multi-date merges exceed the guard.
    # Stable ordering preserves the existing signed-zero representative.
    combined_values.sort(kind="mergesort")
    keep = np.empty(total_length, dtype=np.bool_)
    keep[0] = True
    keep[1:] = combined_values[1:] != combined_values[:-1]
    merged_values = combined_values[keep]
    del keep, combined_values

    merged_weights = np.empty(len(merged_values), dtype=np.float64)
    contribution_counts = np.zeros(len(merged_values), dtype=np.uint32)
    duplicate_weights: dict[int, list[float]] = {}
    date_count = len(present)
    for run in present:
        total = run.total_weight
        if total <= 0.0:
            raise ValueError("support run has no positive total weight")
        normalized = run.weights / (total * date_count)
        positions = np.searchsorted(merged_values, run.values)
        new = contribution_counts[positions] == 0
        merged_weights[positions[new]] = normalized[new]
        for position, weight in zip(positions[~new], normalized[~new], strict=True):
            key = int(position)
            contributions = duplicate_weights.get(key)
            if contributions is None:
                contributions = [float(merged_weights[key])]
                duplicate_weights[key] = contributions
            contributions.append(float(weight))
        contribution_counts[positions] += 1
    for position, contributions in duplicate_weights.items():
        merged_weights[position] = math.fsum(sorted(contributions))
    return WeightedSupportRun(
        merged_values,
        merged_weights,
        sum(run.eligible_observations for run in present),
    )


def merge_equal_stock_days(
    runs: Sequence[WeightedSupportRun], *, workspace: Path | None = None
) -> WeightedSupportRun:
    return _merge_equal(runs, workspace=workspace)


def merge_equal_dates(
    runs: Sequence[WeightedSupportRun], *, workspace: Path | None = None
) -> WeightedSupportRun:
    return _merge_equal(runs, workspace=workspace)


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
    present = tuple(run for run in runs if run.eligible_observations > 0)
    if len(present) == 1:
        run = present[0]
        total = run.total_weight
        if total <= 0.0:
            raise ValueError("support run has no positive total weight")
        merged = WeightedSupportRun(
            run.values,
            run.weights / total,
            run.eligible_observations,
        )
    else:
        merged = _merge_equal(present)
    if merged.eligible_observations == 0:
        raise ValueError("exact quantiles require at least one eligible observation")
    cumulative = np.empty_like(merged.weights, dtype=np.float64)
    running = 0.0
    compensation = 0.0
    for index, weight in enumerate(merged.weights):
        corrected = float(weight) - compensation
        updated = running + corrected
        compensation = (updated - running) - corrected
        running = updated
        cumulative[index] = running
    total = merged.total_weight
    cumulative[-1] = total
    positions = np.searchsorted(cumulative, probabilities_array * total, side="left")
    positions = np.minimum(positions, len(merged.values) - 1)
    return {
        float(probability): float(merged.values[position])
        for probability, position in zip(probabilities_array, positions, strict=True)
    }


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
