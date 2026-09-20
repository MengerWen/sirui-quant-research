"""Evaluation and portfolio tests for the 330-factor Open5m study."""

from __future__ import annotations

import math

import numpy as np
import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_contract import (
    DEFAULT_CONFIG_PATH,
    load_open5m_330_contract,
)
from algobench.ml.open5m_330_evaluation import (
    assert_candidate_has_a_live_score,
    cumulative_round_scores,
    daily_rankic,
    evaluate_rounds,
    long_short_day,
    proportional_ndcg,
    pure_long_day,
    pure_short_day,
    select_quantile_group,
    summarize_returns,
    TrainingRoundTimer,
)


@pytest.fixture(scope="module")
def contract():
    return load_open5m_330_contract(DEFAULT_CONFIG_PATH)


# --------------------------------------------------------------------------
# Selection
# --------------------------------------------------------------------------

def test_selection_size_is_ceil_of_q_times_n() -> None:
    scores = np.arange(10, dtype=np.float64)
    for quantile, expected in ((0.10, 1), (0.20, 2), (0.15, 2)):
        group = select_quantile_group(scores, quantile=quantile, tail="top")
        assert group.boundary_size == expected
        assert int(group.members.sum()) == expected
    odd = np.arange(11, dtype=np.float64)
    assert select_quantile_group(odd, quantile=0.10, tail="top").boundary_size == 2


def test_every_stock_tied_at_the_boundary_joins_the_group() -> None:
    scores = np.array([5.0, 4.0, 4.0, 4.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    group = select_quantile_group(scores, quantile=0.20, tail="top")
    assert group.boundary_size == 2
    # The boundary score 4.0 is shared by three names; all three come in.
    assert list(np.flatnonzero(group.members)) == [0, 1, 2, 3]
    assert group.tie_inclusions == 2

    bottom = select_quantile_group(scores, quantile=0.10, tail="bottom")
    assert bottom.boundary_size == 1
    assert int(bottom.members.sum()) == 5
    assert bottom.tie_inclusions == 4


def test_direction_exclusion_never_backfills() -> None:
    scores = np.arange(10, dtype=np.float64)
    returns = np.full(10, 0.01)
    tradable = np.ones(10, dtype=bool)
    tradable[9] = False  # the single best-scoring name cannot be bought
    result = pure_long_day(scores, returns, tradable, quantile=0.20)
    assert result["long_selected"] == 2
    assert result["long_tradable"] == 1
    assert result["long_priced"] == 1
    assert result["empty_portfolio"] is False


def test_rank_happens_before_the_direction_filter() -> None:
    """Filtering first would promote the 3rd-best name; the contract does not."""

    scores = np.array([10.0, 9.0, 8.0, 7.0, 6.0, 5.0, 4.0, 3.0, 2.0, 1.0])
    returns = np.array([0.10, 0.09, 0.00, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    tradable = np.ones(10, dtype=bool)
    tradable[0] = False
    result = pure_long_day(scores, returns, tradable, quantile=0.20)
    assert result["long_priced"] == 1
    assert result["long_return"] == pytest.approx(0.09)


def test_empty_leg_books_zero_with_a_marker() -> None:
    scores = np.arange(10, dtype=np.float64)
    returns = np.full(10, 0.01)
    result = pure_long_day(scores, returns, np.zeros(10, dtype=bool), quantile=0.20)
    assert result["long_return"] == 0.0
    assert result["empty_portfolio"] is True
    assert result["long_priced"] == 0


def test_missing_exit_leaves_selection_but_not_the_mean() -> None:
    scores = np.arange(10, dtype=np.float64)
    returns = np.full(10, 0.01)
    returns[9] = np.nan
    result = pure_long_day(scores, returns, np.ones(10, dtype=bool), quantile=0.20)
    assert result["long_selected"] == 2
    assert result["long_tradable"] == 2
    assert result["long_priced"] == 1
    assert result["long_missing_exit"] == 1
    assert result["long_return"] == pytest.approx(0.01)


def test_short_leg_is_booked_as_pnl() -> None:
    scores = np.arange(10, dtype=np.float64)
    returns = np.full(10, -0.02)
    result = pure_short_day(scores, returns, np.ones(10, dtype=bool), quantile=0.20)
    # The bottom two scores are shorted; a falling stock pays the short.
    assert result["short_return"] == pytest.approx(0.02)


def test_short_ranker_shorts_its_highest_scores(contract) -> None:
    """A Short-20 ranker's high score means 'good to short', not 'good to buy'."""

    assert contract.evaluation.short20_ranker_portfolio == "highest_score_group"
    scores = np.arange(10, dtype=np.float64)
    returns = np.array([0.05] * 8 + [-0.03, -0.04])
    tradable = np.ones(10, dtype=bool)
    from_high = pure_short_day(scores, returns, tradable, quantile=0.20, tail="top")
    from_low = pure_short_day(scores, returns, tradable, quantile=0.20, tail="bottom")
    assert from_high["short_return"] == pytest.approx(0.035)
    assert from_low["short_return"] == pytest.approx(-0.05)


def test_long_short_nets_overlapping_names() -> None:
    long_scores = np.array([9.0, 8.0, 7.0, 6.0, 5.0, 4.0, 3.0, 2.0, 1.0, 0.0])
    short_scores = long_scores.copy()
    returns = np.linspace(0.05, -0.05, 10)
    tradable = np.ones(10, dtype=bool)
    result = long_short_day(
        long_scores, short_scores, returns, tradable, tradable, quantile=0.10,
    )
    assert result["long_short_netted_names"] == 0
    assert result["long_short_return"] == pytest.approx(0.05 - (-0.05))

    overlapping = long_short_day(
        long_scores, -long_scores, returns, tradable, tradable, quantile=0.10,
    )
    # Both legs point at the same name, so it nets out and both legs empty.
    assert overlapping["long_short_netted_names"] == 1
    assert overlapping["long_short_return"] == 0.0
    assert overlapping["empty_portfolio"] is True


def test_long_short_books_zero_when_a_leg_is_empty() -> None:
    long_scores = np.arange(10, dtype=np.float64)
    short_scores = -long_scores
    returns = np.linspace(-0.05, 0.05, 10)
    long_ok = np.ones(10, dtype=bool)
    short_ok = np.zeros(10, dtype=bool)
    result = long_short_day(
        long_scores, short_scores, returns, long_ok, short_ok, quantile=0.10,
    )
    assert result["long_short_return"] == 0.0
    assert result["empty_portfolio"] is True


# --------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------

def test_daily_rankic_is_hand_checkable() -> None:
    scores = np.array([1.0, 2.0, 3.0, 4.0])
    returns = np.array([0.01, 0.02, 0.03, 0.04])
    value, marker = daily_rankic(scores, returns)
    assert value == pytest.approx(1.0)
    assert marker is None
    reversed_value, _ = daily_rankic(scores, -returns)
    assert reversed_value == pytest.approx(-1.0)


def test_short_rankic_uses_the_negated_return() -> None:
    scores = np.array([1.0, 2.0, 3.0, 4.0])
    returns = np.array([0.04, 0.03, 0.02, 0.01])
    long_value, _ = daily_rankic(scores, returns, side="long")
    short_value, _ = daily_rankic(scores, returns, side="short")
    assert long_value == pytest.approx(-1.0)
    assert short_value == pytest.approx(1.0)
    with pytest.raises(ContractError):
        daily_rankic(scores, returns, side="neutral")


def test_constant_score_gives_nan_and_a_marker() -> None:
    value, marker = daily_rankic(np.ones(5), np.linspace(0, 1, 5))
    assert math.isnan(value)
    assert marker == "constant_score"
    assert_candidate_has_a_live_score([None, "constant_score"])
    with pytest.raises(ContractError):
        assert_candidate_has_a_live_score(["constant_score", "constant_score"])


def test_all_equal_raw_returns_fail_the_date() -> None:
    with pytest.raises(ContractError):
        daily_rankic(np.linspace(0, 1, 5), np.full(5, 0.01))


def test_ndcg_is_one_for_a_perfect_ranking(contract) -> None:
    returns = np.linspace(-0.05, 0.05, 200)
    perfect = returns.copy()
    assert proportional_ndcg(
        contract, perfect, returns, quantile=0.10,
    ) == pytest.approx(1.0)
    assert proportional_ndcg(
        contract, perfect, returns, quantile=0.20,
    ) == pytest.approx(1.0)
    worst = proportional_ndcg(contract, -returns, returns, quantile=0.10)
    assert 0.0 <= worst < 0.05


def test_ndcg_orients_towards_the_short_tail(contract) -> None:
    returns = np.linspace(-0.05, 0.05, 200)
    short_optimal = -returns
    assert proportional_ndcg(
        contract, short_optimal, returns, quantile=0.20, side="short",
    ) == pytest.approx(1.0)
    assert proportional_ndcg(
        contract, returns, returns, quantile=0.20, side="short",
    ) < 0.05


def test_ndcg_depth_follows_the_quantile(contract) -> None:
    """A top name demoted to rank 15 is invisible at 10% but counted at 20%."""

    returns = np.linspace(-0.05, 0.05, 100)
    scores = returns.copy()
    scores[99] = returns[85] - 1e-9
    at10 = proportional_ndcg(contract, scores, returns, quantile=0.10)
    at20 = proportional_ndcg(contract, scores, returns, quantile=0.20)
    assert at10 < at20 < 1.0
    perfect10 = proportional_ndcg(contract, returns, returns, quantile=0.10)
    assert at10 < perfect10 == pytest.approx(1.0)


def test_sharpe_is_reported_with_its_inputs() -> None:
    returns = [0.01, -0.005, 0.02, 0.0, 0.015]
    summary = summarize_returns(returns)
    values = np.asarray(returns)
    assert summary["mean"] == pytest.approx(values.mean())
    assert summary["std"] == pytest.approx(values.std(ddof=1))
    assert summary["sharpe"] == pytest.approx(
        math.sqrt(252) * values.mean() / values.std(ddof=1)
    )
    assert summary["effective_days"] == 5
    assert set(summary) == {"mean", "std", "sharpe", "effective_days"}


def test_sharpe_handles_degenerate_series() -> None:
    assert summarize_returns([])["effective_days"] == 0
    single = summarize_returns([0.01])
    assert single["effective_days"] == 1 and math.isnan(single["sharpe"])
    flat = summarize_returns([0.01, 0.01, 0.01])
    assert math.isnan(flat["sharpe"]) and flat["std"] == pytest.approx(0.0)
    with_nan = summarize_returns([0.01, math.nan, 0.03])
    assert with_nan["effective_days"] == 2


# --------------------------------------------------------------------------
# Per-round recording
# --------------------------------------------------------------------------

def _fitted_booster(contract, rounds: int):
    from algobench.ml.open5m_330_candidates import build_candidate_manifest
    from algobench.ml.open5m_330_ranking import (
        build_dataset, build_training_spec,
    )

    manifest = build_candidate_manifest(contract)
    candidate = next(
        row for row in manifest["formal_candidates"]
        if row["target_id"] == "R1" and row["min_data_in_leaf"] == 100
    )
    rng = np.random.default_rng(5)
    features = rng.normal(size=(600, 6))
    raw_return = features[:, 0] * 0.01 + rng.normal(size=600) * 0.003
    spec = build_training_spec(contract, candidate, num_threads=1)
    dataset = build_dataset(spec, features, raw_return, np.ones(600))
    from algobench.ml.open5m_330_ranking import fit_candidate

    booster = fit_candidate(spec, dataset, num_boost_round=rounds)
    return candidate, booster, features, raw_return


def test_round_scores_accumulate_without_refitting(contract) -> None:
    candidate, booster, features, _ = _fitted_booster(contract, rounds=12)
    collected = dict(cumulative_round_scores(booster, features, rounds=12))
    assert sorted(collected) == list(range(1, 13))
    for iteration in (1, 5, 12):
        reference = booster.predict(features, num_iteration=iteration, raw_score=True)
        assert np.allclose(collected[iteration], reference, atol=1e-9)
    with pytest.raises(ContractError):
        dict(cumulative_round_scores(booster, features, rounds=99))


def test_per_round_metrics_cover_every_round(contract) -> None:
    candidate, booster, features, raw_return = _fitted_booster(contract, rounds=8)
    group_sizes = [200, 200, 200]
    tradable = np.ones(600, dtype=bool)
    records = evaluate_rounds(
        contract, booster, candidate=candidate, features=features,
        raw_return=raw_return, group_sizes=group_sizes,
        tradable_long=tradable, tradable_short=tradable, rounds=8,
    )
    assert [row["iteration"] for row in records] == list(range(1, 9))
    for row in records:
        assert row["candidate_id"] == candidate["candidate_id"]
        assert -1.0 <= row["mean_daily_rankic"] <= 1.0
        assert 0.0 <= row["mean_ndcg_at_10"] <= 1.0
        assert 0.0 <= row["mean_ndcg_at_20"] <= 1.0
        assert row["evaluation_seconds"] >= 0.0
        assert row["constant_score_days"] == 0
    # The recorded signal should improve as the booster learns the planted edge.
    assert records[-1]["mean_daily_rankic"] > records[0]["mean_daily_rankic"]


def test_round_timer_separates_training_from_evaluation(contract) -> None:
    from algobench.ml.open5m_330_candidates import build_candidate_manifest
    from algobench.ml.open5m_330_ranking import (
        build_dataset, build_training_spec, fit_candidate,
    )

    manifest = build_candidate_manifest(contract)
    candidate = next(
        row for row in manifest["formal_candidates"]
        if row["target_id"] == "R1" and row["min_data_in_leaf"] == 100
    )
    rng = np.random.default_rng(3)
    features = rng.normal(size=(400, 5))
    target = rng.normal(size=400)
    spec = build_training_spec(contract, candidate, num_threads=1)
    dataset = build_dataset(spec, features, target, np.ones(400))
    timer = TrainingRoundTimer()
    fit_candidate(spec, dataset, num_boost_round=10, callbacks=[timer])
    assert [row["iteration"] for row in timer.rounds] == list(range(1, 11))
    assert all(row["train_seconds"] >= 0.0 for row in timer.rounds)
