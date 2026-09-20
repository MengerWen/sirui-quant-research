"""Development selector and Test ranking tests for the 330-factor study."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_contract import (
    DEFAULT_CONFIG_PATH,
    load_open5m_330_contract,
)
from algobench.ml.open5m_330_selection import (
    RANK_COLUMNS,
    build_development_selection,
    build_test_rankings,
    primary_metric_column,
    review_tables,
    select_candidate_iteration,
    validate_development_selection,
)


FOLDS = [
    "fold_2024-07", "fold_2024-08", "fold_2024-09", "fold_2024-10",
    "fold_2024-11", "fold_2024-12", "fold_2025-01", "fold_2025-02",
    "fold_2025-03", "fold_2025-04", "fold_2025-05", "fold_2025-06",
    "fold_2025-07", "fold_2025-08", "fold_2025-09",
]
# 308 OOF trading days spread across the fifteen folds.
FOLD_DATES = [21] * 14 + [14]
assert sum(FOLD_DATES) == 308


@pytest.fixture(scope="module")
def contract():
    return load_open5m_330_contract(DEFAULT_CONFIG_PATH)


def _fold_metrics(
    metric: str, curve, *, candidate_id: str = "c330-a", folds=None, dates=None,
) -> pd.DataFrame:
    folds = folds or FOLDS
    dates = dates or FOLD_DATES
    rows = []
    for index, fold in enumerate(folds):
        for iteration, value in enumerate(curve, start=1):
            rows.append({
                "candidate_id": candidate_id,
                "fold_id": fold,
                "iteration": iteration,
                metric: float(value) + index * 0.0,
                "oof_date_count": dates[index],
            })
    return pd.DataFrame(rows)


def test_primary_metric_columns_follow_the_objective(contract) -> None:
    assert primary_metric_column(contract, "R1") == "mean_daily_rankic"
    assert primary_metric_column(contract, "R5") == "mean_daily_rankic"
    assert primary_metric_column(contract, "LONG20") == "mean_ndcg_at_20"
    assert primary_metric_column(contract, "LONG10") == "mean_ndcg_at_10"
    # The Short metric is the same NDCG computed against the short tail, so it
    # reads the same per-round column while keeping its contract name.
    assert primary_metric_column(contract, "SHORT20") == "mean_ndcg_at_20"
    assert primary_metric_column(contract, "SHORT10") == "mean_ndcg_at_10"
    with pytest.raises(ContractError):
        primary_metric_column(contract, "R9")


def test_regression_selects_the_best_oof_rankic(contract) -> None:
    curve = [0.01, 0.03, 0.05, 0.04, 0.02]
    metrics = _fold_metrics("mean_daily_rankic", curve)
    selection = select_candidate_iteration(
        contract, candidate_id="c330-a", target_id="R1", family="regression",
        fold_metrics=metrics, expected_folds=15, expected_oof_dates=308,
    )
    assert selection.selected_iteration == 3
    assert selection.primary_value == pytest.approx(0.05)
    assert selection.primary_metric == "mean_daily_rankic"
    assert selection.fold_count == 15
    assert selection.oof_date_count == 308


@pytest.mark.parametrize(
    "target_id,metric",
    [("LONG20", "mean_ndcg_at_20"), ("LONG10", "mean_ndcg_at_10"),
     ("SHORT20", "mean_ndcg_at_20"), ("SHORT10", "mean_ndcg_at_10")],
)
def test_rankers_select_on_their_own_ndcg(contract, target_id, metric) -> None:
    metrics = _fold_metrics(metric, [0.5, 0.9, 0.7])
    selection = select_candidate_iteration(
        contract, candidate_id="c330-r", target_id=target_id, family="ranking",
        fold_metrics=metrics, expected_folds=15, expected_oof_dates=308,
    )
    assert selection.selected_iteration == 2
    assert selection.primary_metric == contract.selection.primary_metric_for(target_id)


def test_selecting_a_ranker_on_the_wrong_metric_fails(contract) -> None:
    metrics = _fold_metrics("mean_daily_rankic", [0.1, 0.2])
    with pytest.raises(ContractError):
        select_candidate_iteration(
            contract, candidate_id="c330-r", target_id="LONG20", family="ranking",
            fold_metrics=metrics, expected_folds=15, expected_oof_dates=308,
        )


def test_incomplete_folds_or_dates_block_selection(contract) -> None:
    short_folds = _fold_metrics(
        "mean_daily_rankic", [0.1, 0.2], folds=FOLDS[:14], dates=FOLD_DATES[:14],
    )
    with pytest.raises(ContractError):
        select_candidate_iteration(
            contract, candidate_id="c330-a", target_id="R1", family="regression",
            fold_metrics=short_folds, expected_folds=15, expected_oof_dates=308,
        )
    short_dates = _fold_metrics(
        "mean_daily_rankic", [0.1, 0.2], dates=[20] * 15,
    )
    with pytest.raises(ContractError):
        select_candidate_iteration(
            contract, candidate_id="c330-a", target_id="R1", family="regression",
            fold_metrics=short_dates, expected_folds=15, expected_oof_dates=308,
        )


def test_a_round_missing_from_one_fold_cannot_win(contract) -> None:
    metrics = _fold_metrics("mean_daily_rankic", [0.01, 0.99])
    # Round 2 is evaluated on fourteen folds only; that must fail, not win.
    metrics = metrics.drop(
        metrics[(metrics["fold_id"] == FOLDS[0]) & (metrics["iteration"] == 2)].index
    )
    with pytest.raises(ContractError):
        select_candidate_iteration(
            contract, candidate_id="c330-a", target_id="R1", family="regression",
            fold_metrics=metrics, expected_folds=15, expected_oof_dates=308,
        )


def test_a_nan_primary_metric_fails(contract) -> None:
    metrics = _fold_metrics("mean_daily_rankic", [0.1, 0.2])
    metrics.loc[0, "mean_daily_rankic"] = np.nan
    with pytest.raises(ContractError):
        select_candidate_iteration(
            contract, candidate_id="c330-a", target_id="R1", family="regression",
            fold_metrics=metrics, expected_folds=15, expected_oof_dates=308,
        )


def test_ties_break_on_worst_fold_then_spread_then_iteration(contract) -> None:
    rows = []
    # Three iterations share the same OOF mean; their fold shapes differ.
    shapes = {
        1: [0.05] * 7 + [0.03] * 8,   # worst fold 0.03
        2: [0.06] * 7 + [0.02] * 8,   # worst fold 0.02
        3: [0.05] * 7 + [0.03] * 8,   # identical to iteration 1
    }
    for iteration, values in shapes.items():
        for fold, value, dates in zip(FOLDS, values, FOLD_DATES, strict=True):
            rows.append({
                "candidate_id": "c330-t", "fold_id": fold, "iteration": iteration,
                "mean_daily_rankic": value, "oof_date_count": dates,
            })
    selection = select_candidate_iteration(
        contract, candidate_id="c330-t", target_id="R1", family="regression",
        fold_metrics=pd.DataFrame(rows), expected_folds=15, expected_oof_dates=308,
    )
    # Iterations 1 and 3 share the best worst-fold value and the same spread,
    # so the smaller iteration number wins.
    assert selection.selected_iteration == 1
    assert selection.worst_fold_value == pytest.approx(0.03)
    assert selection.tie_candidates >= 2


def test_selection_covers_every_candidate_or_fails(contract) -> None:
    candidates = [
        {"candidate_id": "c330-a", "target_id": "R1", "family": "regression"},
        {"candidate_id": "c330-b", "target_id": "LONG10", "family": "ranking"},
    ]
    metrics = pd.concat([
        _fold_metrics("mean_daily_rankic", [0.02, 0.04], candidate_id="c330-a"),
        _fold_metrics("mean_ndcg_at_10", [0.6, 0.5], candidate_id="c330-b"),
    ], ignore_index=True)
    selection = build_development_selection(
        contract, candidates, metrics, contract_hash="c" * 64,
        input_hash="i" * 64, candidate_hash="m" * 64,
    )
    assert len(selection) == 2
    assert list(selection["selected_iteration"]) == [2, 1]
    receipt = validate_development_selection(
        contract, selection, candidates, contract_hash="c" * 64,
        input_hash="i" * 64, candidate_hash="m" * 64,
    )
    assert receipt["status"] == "pass"
    assert receipt["candidate_count"] == 2
    assert receipt["automatic_continue_to_test"] is True

    with pytest.raises(ContractError):
        build_development_selection(
            contract, candidates + [
                {"candidate_id": "c330-c", "target_id": "R2", "family": "regression"},
            ],
            metrics, contract_hash="c" * 64, input_hash="i" * 64,
            candidate_hash="m" * 64,
        )


def test_validation_rejects_a_foreign_hash(contract) -> None:
    candidates = [{"candidate_id": "c330-a", "target_id": "R1", "family": "regression"}]
    metrics = _fold_metrics("mean_daily_rankic", [0.02, 0.04])
    selection = build_development_selection(
        contract, candidates, metrics, contract_hash="c" * 64,
        input_hash="i" * 64, candidate_hash="m" * 64,
    )
    with pytest.raises(ContractError):
        validate_development_selection(
            contract, selection, candidates, contract_hash="d" * 64,
            input_hash="i" * 64, candidate_hash="m" * 64,
        )
    with pytest.raises(ContractError):
        validate_development_selection(
            contract, selection,
            candidates + [
                {"candidate_id": "c330-z", "target_id": "R1", "family": "regression"},
            ],
            contract_hash="c" * 64, input_hash="i" * 64, candidate_hash="m" * 64,
        )


def test_test_rankings_are_per_metric_and_name_no_winner(contract) -> None:
    summary = pd.DataFrame({
        "candidate_id": ["c330-a", "c330-b", "c330-c"],
        "mean_daily_rankic": [0.02, 0.05, 0.01],
        "mean_ndcg": [0.60, 0.55, 0.70],
        "long_sharpe": [1.2, 0.8, 1.9],
        "short_sharpe": [0.4, 1.5, 0.9],
        "long_short_sharpe": [1.0, 1.1, 0.7],
    })
    ranked = build_test_rankings(contract, summary)
    assert set(RANK_COLUMNS) <= set(ranked.columns)
    assert list(ranked["rank_rankic"]) == [2, 1, 3]
    assert list(ranked["rank_ndcg"]) == [2, 3, 1]
    assert list(ranked["rank_long"]) == [2, 3, 1]
    assert list(ranked["rank_short"]) == [3, 1, 2]
    assert list(ranked["rank_long_short"]) == [2, 1, 3]
    # No single candidate tops every metric, and the table refuses to pick one.
    assert not {"winner", "champion", "best_config", "composite_score"} & set(ranked.columns)


def test_a_summary_that_already_names_a_winner_is_rejected(contract) -> None:
    summary = pd.DataFrame({
        "candidate_id": ["c330-a"], "mean_daily_rankic": [0.02], "mean_ndcg": [0.6],
        "long_sharpe": [1.0], "short_sharpe": [1.0], "long_short_sharpe": [1.0],
        "composite_score": [0.9],
    })
    with pytest.raises(ContractError):
        build_test_rankings(contract, summary)


def test_review_keeps_development_and_test_apart(contract) -> None:
    candidates = [{"candidate_id": "c330-a", "target_id": "R1", "family": "regression"}]
    selection = build_development_selection(
        contract, candidates,
        _fold_metrics("mean_daily_rankic", [0.02, 0.04]),
        contract_hash="c" * 64, input_hash="i" * 64, candidate_hash="m" * 64,
    )
    summary = pd.DataFrame({
        "candidate_id": ["c330-a"], "mean_daily_rankic": [0.011], "mean_ndcg": [0.5],
        "long_sharpe": [0.9], "short_sharpe": [0.3], "long_short_sharpe": [0.6],
    })
    merged = review_tables(selection, build_test_rankings(contract, summary))
    assert merged.loc[0, "development_primary_value"] == pytest.approx(0.04)
    assert merged.loc[0, "test_mean_daily_rankic"] == pytest.approx(0.011)
    assert "development_selected_iteration" in merged.columns
    assert merged.loc[0, "development_selected_iteration"] == 2
