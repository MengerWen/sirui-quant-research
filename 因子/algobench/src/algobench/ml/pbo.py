"""CSCV/PBO on already-aligned Development Outer OOF RankIC matrices."""

from __future__ import annotations

from itertools import combinations
import math
from typing import Any, Mapping, Sequence

import numpy as np

from .contracts import ContractError
from .metrics import average_rank


def contiguous_blocks(length: int, blocks: int = 8) -> tuple[np.ndarray, ...]:
    if length < blocks or blocks < 1:
        raise ContractError("contiguous block partition requires length >= blocks")
    base, remainder = divmod(length, blocks)
    sizes = [base + (1 if index < remainder else 0) for index in range(blocks)]
    output: list[np.ndarray] = []
    start = 0
    for size in sizes:
        output.append(np.arange(start, start + size))
        start += size
    return tuple(output)


def compute_pbo(
    matrix: np.ndarray,
    pipeline_order: Sequence[str],
    *,
    pipeline_families: Sequence[str] | None = None,
    no_rf_contract: Mapping[str, Any] | None = None,
) -> dict[str, object]:
    if no_rf_contract is not None:
        from .no_rf_contract import validate_no_rf_family_universe

        if pipeline_families is None or len(pipeline_families) != len(pipeline_order):
            raise ContractError("no-RF PBO requires an aligned pipeline-family inventory")
        validate_no_rf_family_universe(
            pipeline_families, no_rf_contract, purpose="PBO",
        )
    values = np.asarray(matrix, dtype=np.float64)
    if values.ndim != 2 or values.shape[1] != len(pipeline_order) or len(set(pipeline_order)) != len(pipeline_order):
        raise ContractError("PBO T×S matrix and unique pipeline order must align")
    t, s = values.shape
    if s < 10:
        return {"status": "not_estimable", "reason": "eligible_pipelines_lt_10", "eligible_pipelines": s, "common_dates": t}
    if t < 80:
        return {"status": "not_estimable", "reason": "common_dates_lt_80", "eligible_pipelines": s, "common_dates": t}
    if not np.isfinite(values).all():
        return {"status": "not_estimable", "reason": "incomplete_matrix", "eligible_pipelines": s, "common_dates": t}
    blocks = contiguous_blocks(t, 8)
    logits: list[float] = []
    selected = np.zeros(s, dtype=np.int64)
    degradation: list[float] = []
    for train_blocks in combinations(range(8), 4):
        train_set = set(train_blocks)
        train_index = np.concatenate([blocks[index] for index in train_blocks])
        test_index = np.concatenate([blocks[index] for index in range(8) if index not in train_set])
        train_means = values[train_index].mean(axis=0)
        maximum = float(train_means.max())
        best = min(index for index, value in enumerate(train_means) if maximum - value <= 1e-12)
        selected[best] += 1
        test_means = values[test_index].mean(axis=0)
        ranks = average_rank(test_means)
        omega = float(ranks[best] / (s + 1))
        logits.append(math.log(omega / (1.0 - omega)))
        degradation.append(float(train_means[best] - test_means[best]))
    return {
        "status": "complete", "n_blocks": 8, "train_blocks": 4, "split_count": 70,
        "pbo": float(np.mean(np.asarray(logits) <= 0.0)), "logits": tuple(logits),
        "selected_frequency": {pipeline_order[index]: int(count) for index, count in enumerate(selected)},
        "mean_degradation": float(np.mean(degradation)),
    }


def cpcv_status(*, n: int = 8, k: int = 2) -> dict[str, object]:
    splits = math.comb(n, k)
    paths = int((k / n) * splits)
    return {
        "status": "deferred", "runner_enabled": False, "reason": "model_level_methodology_not_frozen",
        "n": n, "k": k, "split_count": splits, "assembled_paths": paths,
    }
