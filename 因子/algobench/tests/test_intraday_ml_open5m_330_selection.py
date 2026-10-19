"""Strategy-result selection tests for the 330-factor study."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_contract import (
    DEFAULT_CONFIG_PATH,
    load_open5m_330_contract,
)
from algobench.ml.open5m_330_evaluation import (
    merge_accumulators,
    return_accumulator,
    sharpe_from_accumulator,
    summarize_returns,
)
from algobench.ml.open5m_330_selection import (
    build_development_selection,
    build_test_report,
    select_strategy_result,
    sharpe_prefix,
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


def _shape(days: int) -> np.ndarray:
    """A fixed pattern with exactly zero mean and unit population spread."""

    pattern = np.arange(days, dtype=np.float64) - (days - 1) / 2.0
    return pattern / pattern.std(ddof=0)


def _rows(
    *, method_id: str, tree_id: str, curves: dict[str, list[float]],
    candidate_id: str = "c330-a", seed: int = 11, spread: float = 0.01,
) -> pd.DataFrame:
    """Per-round metrics for one (method, tree) across all fifteen folds.

    ``curves`` maps a portfolio prefix to one mean daily return per iteration.
    Days are built so each fold's sample mean is exactly the curve value and
    the spread is identical everywhere, which makes the concatenated Sharpe a
    strictly increasing function of the curve.  Random draws would not: with
    308 days and a 1% daily spread the sampling error swamps the differences
    these tests are about.
    """

    records = []
    for index, fold in enumerate(FOLDS):
        days = FOLD_DATES[index]
        for iteration in range(1, len(next(iter(curves.values()))) + 1):
            row = {
                "candidate_id": candidate_id,
                "method_id": method_id,
                "tree_id": tree_id,
                "fold_id": fold,
                "iteration": iteration,
                "oof_date_count": days,
                "mean_daily_rankic": 0.01 * iteration,
                "mean_ndcg_at_10": 0.5,
                "mean_ndcg_at_20": 0.5,
            }
            for prefix, curve in curves.items():
                daily = curve[iteration - 1] + spread * _shape(days)
                row.update({
                    f"{prefix}_{key}": value
                    for key, value in return_accumulator(daily).items()
                })
            records.append(row)
    return pd.DataFrame(records)


SINGLE_RESULT = {
    "strategy_result_id": "regression_pure_long-R1-a0-full_no_decay",
    "result_id": "regression_pure_long",
    "portfolio_id": "pure_long_top20",
    "sharpe_metric": "long_sharpe",
    "is_joint": False,
    "history_id": "full_no_decay",
    "method_ids": ["R1-a0-full_no_decay"],
    "model_count": 1,
}


def test_sharpe_prefix_rejects_a_diagnostic(contract) -> None:
    assert sharpe_prefix(contract, "long_sharpe") == "long"
    assert sharpe_prefix(contract, "short_sharpe") == "short"
    assert sharpe_prefix(contract, "long_short_sharpe") == "long_short"
    with pytest.raises(ContractError):
        sharpe_prefix(contract, "mean_daily_rankic")


def test_additive_sharpe_equals_the_concatenated_series() -> None:
    rng = np.random.default_rng(5)
    folds = [rng.normal(0.0008, 0.011, size=n) for n in FOLD_DATES]
    direct = summarize_returns(np.concatenate(folds))
    additive = sharpe_from_accumulator(
        merge_accumulators([return_accumulator(fold) for fold in folds])
    )
    assert additive["sharpe"] == pytest.approx(direct["sharpe"], abs=1e-12)
    assert additive["std"] == pytest.approx(direct["std"], abs=1e-12)
    assert additive["effective_days"] == direct["effective_days"] == 308


def test_selection_picks_the_best_tree_and_round_on_sharpe(contract) -> None:
    metrics = pd.concat([
        _rows(method_id="R1-a0-full_no_decay", tree_id="t1",
              curves={"long": [0.0002, 0.0004, 0.0003]}, seed=1),
        _rows(method_id="R1-a0-full_no_decay", tree_id="t2",
              curves={"long": [0.0001, 0.0009, 0.0005]}, seed=1),
    ], ignore_index=True)
    selection = select_strategy_result(
        contract, strategy_result=SINGLE_RESULT, round_metrics=metrics,
        expected_folds=15, expected_oof_dates=308,
    )
    assert selection.tree_id == "t2"
    assert selection.selected_iteration == 2
    assert selection.effective_days == 308
    assert selection.sharpe > 0
    assert selection.runner_up_sharpe is not None
    assert selection.runner_up_sharpe < selection.sharpe


def test_selection_refuses_an_incomplete_fold_or_date_set(contract) -> None:
    metrics = _rows(method_id="R1-a0-full_no_decay", tree_id="t1",
                    curves={"long": [0.0002, 0.0004]})
    short_folds = metrics[metrics["fold_id"] != FOLDS[-1]]
    with pytest.raises(ContractError):
        select_strategy_result(
            contract, strategy_result=SINGLE_RESULT, round_metrics=short_folds,
            expected_folds=15, expected_oof_dates=308,
        )
    with pytest.raises(ContractError):
        select_strategy_result(
            contract, strategy_result=SINGLE_RESULT, round_metrics=metrics,
            expected_folds=15, expected_oof_dates=300,
        )


def test_a_lane_only_reads_its_own_portfolio(contract) -> None:
    """The two regression lanes may land on different trees and rounds."""

    metrics = pd.concat([
        _rows(method_id="R1-a0-full_no_decay", tree_id="t1",
              curves={"long": [0.0001, 0.0009], "long_short": [0.0008, 0.0001]},
              seed=3),
        _rows(method_id="R1-a0-full_no_decay", tree_id="t2",
              curves={"long": [0.0002, 0.0003], "long_short": [0.0002, 0.0002]},
              seed=3),
    ], ignore_index=True)
    pure_long = select_strategy_result(
        contract, strategy_result=SINGLE_RESULT, round_metrics=metrics,
        expected_folds=15, expected_oof_dates=308,
    )
    long_short = select_strategy_result(
        contract,
        strategy_result=dict(
            SINGLE_RESULT, result_id="regression_long_short",
            strategy_result_id="regression_long_short-R1-a0-full_no_decay",
            sharpe_metric="long_short_sharpe",
            portfolio_id="long_short_top10_bottom10",
        ),
        round_metrics=metrics, expected_folds=15, expected_oof_dates=308,
    )
    assert pure_long.tree_id == "t1" and pure_long.selected_iteration == 2
    assert long_short.tree_id == "t1" and long_short.selected_iteration == 1
    # Same method, same rows, two genuinely independent answers.
    assert pure_long.selected_iteration != long_short.selected_iteration


def test_diagnostics_travel_with_the_choice_but_do_not_make_it(contract) -> None:
    # RankIC rises monotonically while the Sharpe peaks in the middle.
    metrics = _rows(method_id="R1-a0-full_no_decay", tree_id="t1",
                    curves={"long": [0.0002, 0.0009, 0.0003]}, seed=7)
    selection = select_strategy_result(
        contract, strategy_result=SINGLE_RESULT, round_metrics=metrics,
        expected_folds=15, expected_oof_dates=308,
    )
    assert selection.selected_iteration == 2
    # The iteration with the highest RankIC (3) was not chosen.
    assert selection.diagnostics["mean_daily_rankic"] == pytest.approx(0.02)


def _manifest_for(contract, methods, strategy_results, metrics):
    return build_development_selection(
        contract, strategy_results, methods, metrics,
        contract_hash="c" * 64, input_hash="i" * 64, candidate_hash="m" * 64,
    )


def test_every_method_survives_with_its_lanes(contract) -> None:
    methods = [
        {"method_id": "R1-a0-full_no_decay", "family": "regression",
         "target_id": "R1", "history_id": "full_no_decay"},
    ]
    strategy_results = [
        SINGLE_RESULT,
        dict(SINGLE_RESULT, result_id="regression_long_short",
             strategy_result_id="regression_long_short-R1-a0-full_no_decay",
             sharpe_metric="long_short_sharpe",
             portfolio_id="long_short_top10_bottom10"),
    ]
    metrics = _rows(method_id="R1-a0-full_no_decay", tree_id="t1",
                    curves={"long": [0.0002, 0.0006],
                            "long_short": [0.0005, 0.0002]})
    selection = _manifest_for(contract, methods, strategy_results, metrics)
    assert len(selection) == 2
    assert set(selection["result_id"]) == {
        "regression_pure_long", "regression_long_short",
    }
    receipt = validate_development_selection(
        contract, selection, strategy_results, methods,
        contract_hash="c" * 64, input_hash="i" * 64, candidate_hash="m" * 64,
    )
    assert receipt["status"] == "pass"
    assert receipt["strategy_result_count"] == 2
    assert receipt["model_count"] == 2
    assert receipt["sharpe_formula"] == "sqrt(252) * mean / std(ddof=1)"
    assert receipt["diagnostics_may_not_select"] is True


def test_a_joint_pair_is_one_result_naming_two_models(contract) -> None:
    methods = [
        {"method_id": "LONG10-full_no_decay", "family": "ranking",
         "target_id": "LONG10", "history_id": "full_no_decay"},
        {"method_id": "SHORT10-full_no_decay", "family": "ranking",
         "target_id": "SHORT10", "history_id": "full_no_decay"},
    ]
    joint = {
        "strategy_result_id": "rank10_pair_long_short-full_no_decay",
        "result_id": "rank10_pair_long_short",
        "portfolio_id": "long_short_top10_bottom10",
        "sharpe_metric": "long_short_sharpe",
        "is_joint": True,
        "history_id": "full_no_decay",
        "method_ids": ["LONG10-full_no_decay", "SHORT10-full_no_decay"],
        "model_count": 2,
    }
    # The paired rows are stored under the joined method id.
    metrics = _rows(
        method_id="LONG10-full_no_decay+SHORT10-full_no_decay", tree_id="t1",
        curves={"long_short": [0.0002, 0.0007]},
        candidate_id="c330-long+c330-short",
    )
    selection = _manifest_for(contract, methods, [joint], metrics)
    assert len(selection) == 1
    row = selection.iloc[0]
    assert row["is_joint"]
    assert row["method_id"] == "LONG10-full_no_decay+SHORT10-full_no_decay"
    assert row["target_id"] == "LONG10+SHORT10"
    assert row["selected_iteration"] == 2
    receipt = validate_development_selection(
        contract, selection, [joint], methods,
        contract_hash="c" * 64, input_hash="i" * 64, candidate_hash="m" * 64,
    )
    # One result, two models to refit.
    assert receipt["strategy_result_count"] == 1
    assert receipt["model_count"] == 2


def test_validation_rejects_a_dropped_method_or_a_missing_lane(contract) -> None:
    methods = [
        {"method_id": "R1-a0-full_no_decay", "family": "regression",
         "target_id": "R1", "history_id": "full_no_decay"},
    ]
    metrics = _rows(method_id="R1-a0-full_no_decay", tree_id="t1",
                    curves={"long": [0.0002, 0.0006],
                            "long_short": [0.0005, 0.0002]})
    one_lane = _manifest_for(contract, methods, [SINGLE_RESULT], metrics)
    # A regression method that produced only one of its two lanes is a failure.
    with pytest.raises(ContractError):
        validate_development_selection(
            contract, one_lane, [SINGLE_RESULT], methods,
            contract_hash="c" * 64, input_hash="i" * 64, candidate_hash="m" * 64,
        )
    # A method that vanished from the table is a failure.
    with pytest.raises(ContractError):
        validate_development_selection(
            contract, one_lane, [SINGLE_RESULT],
            methods + [{"method_id": "R2-a0-full_no_decay",
                        "family": "regression", "target_id": "R2",
                        "history_id": "full_no_decay"}],
            contract_hash="c" * 64, input_hash="i" * 64, candidate_hash="m" * 64,
        )


def test_validation_rejects_a_foreign_hash(contract) -> None:
    methods = [
        {"method_id": "LONG20-full_no_decay", "family": "ranking",
         "target_id": "LONG20", "history_id": "full_no_decay"},
    ]
    result = {
        "strategy_result_id": "long20_pure_long-LONG20-full_no_decay",
        "result_id": "long20_pure_long", "portfolio_id": "pure_long_top20",
        "sharpe_metric": "long_sharpe", "is_joint": False,
        "history_id": "full_no_decay",
        "method_ids": ["LONG20-full_no_decay"], "model_count": 1,
    }
    metrics = _rows(method_id="LONG20-full_no_decay", tree_id="t1",
                    curves={"long": [0.0002, 0.0006]})
    selection = _manifest_for(contract, methods, [result], metrics)
    with pytest.raises(ContractError):
        validate_development_selection(
            contract, selection, [result], methods,
            contract_hash="d" * 64, input_hash="i" * 64, candidate_hash="m" * 64,
        )


def test_test_report_joins_the_evidence_and_ranks_nothing(contract) -> None:
    methods = [
        {"method_id": "LONG20-full_no_decay", "family": "ranking",
         "target_id": "LONG20", "history_id": "full_no_decay"},
    ]
    result = {
        "strategy_result_id": "long20_pure_long-LONG20-full_no_decay",
        "result_id": "long20_pure_long", "portfolio_id": "pure_long_top20",
        "sharpe_metric": "long_sharpe", "is_joint": False,
        "history_id": "full_no_decay",
        "method_ids": ["LONG20-full_no_decay"], "model_count": 1,
    }
    metrics = _rows(method_id="LONG20-full_no_decay", tree_id="t1",
                    curves={"long": [0.0002, 0.0006]})
    selection = _manifest_for(contract, methods, [result], metrics)
    summary = pd.DataFrame({
        "strategy_result_id": ["long20_pure_long-LONG20-full_no_decay"],
        "sharpe": [0.42], "test_date_count": [176],
    })
    report = build_test_report(contract, selection, summary)
    assert report["strategy_result_count"] == 1
    assert report["model_count"] == 1
    assert report["retraining_in_test"] is False
    assert report["test_refit_count"] == 0
    assert report["diagnostics_did_not_select"] is True
    table = report["table"]
    assert table.loc[0, "test_sharpe"] == pytest.approx(0.42)
    assert table.loc[0, "development_sharpe"] == pytest.approx(
        selection.loc[0, "sharpe"]
    )
    for poisoned in ("composite_score", "rank_sharpe", "winner"):
        with pytest.raises(ContractError):
            build_test_report(
                contract, selection,
                summary.assign(**{poisoned: 1}),
            )
