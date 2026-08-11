from __future__ import annotations

import numpy as np

from algobench.ml.pbo import compute_pbo, contiguous_blocks, cpcv_status


def test_remainder_goes_to_earliest_contiguous_blocks() -> None:
    blocks = contiguous_blocks(83, 8)
    assert [len(block) for block in blocks] == [11, 11, 11, 10, 10, 10, 10, 10]
    np.testing.assert_array_equal(np.concatenate(blocks), np.arange(83))


def test_pbo_n8k4_has_70_splits_and_average_rank_ties() -> None:
    rng = np.random.default_rng(29)
    matrix = rng.normal(loc=np.linspace(0.02, -0.01, 10), scale=0.05, size=(88, 10))
    pipelines = [f"p{i:02d}" for i in range(10)]
    result = compute_pbo(matrix, pipelines)
    assert result["status"] == "complete" and result["split_count"] == 70
    assert len(result["logits"]) == 70 and 0 <= result["pbo"] <= 1
    assert sum(result["selected_frequency"].values()) == 70


def test_pbo_not_estimable_gates() -> None:
    assert compute_pbo(np.ones((100, 9)), [f"p{i}" for i in range(9)])["reason"] == "eligible_pipelines_lt_10"
    assert compute_pbo(np.ones((79, 10)), [f"p{i}" for i in range(10)])["reason"] == "common_dates_lt_80"
    matrix = np.ones((80, 10)); matrix[0, 0] = np.nan
    assert compute_pbo(matrix, [f"p{i}" for i in range(10)])["reason"] == "incomplete_matrix"


def test_cpcv_n8k2_formula_but_runner_stays_deferred() -> None:
    status = cpcv_status()
    assert status["split_count"] == 28 and status["assembled_paths"] == 7
    assert status["status"] == "deferred" and status["runner_enabled"] is False
