from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_bbo_matching import BboResponseCollector
from algobench.formal_engine import ScoreParameters
from algobench.formal_response_engine import ScoredPairArrays
from algobench.formal_pair_reducers import PairReductionPlan


def _ts(second):
    return pd.Timestamp("2024-01-02 09:30:00") + pd.Timedelta(seconds=second)


def _fixture(*, ask_after=104, bid_after=101, side="B", old_submit=0, terminal=4, old_price=99):
    rows = pd.DataFrame({"event_pos": [0, 1], "seq": [20, 21], "channel_no": [1, 1],
        "ts": [_ts(1), _ts(1.001)], "best_bid_tick_pre": [100, bid_after], "best_ask_tick_pre": [104, ask_after]})
    orders = pd.DataFrame({"order_id": [1, 2, 3], "ord_type": ["L"] * 3, "side": [side] * 3,
        "submit_seq": [10, 11, 12], "submit_ts": [_ts(old_submit)] * 3, "terminal_ts": [_ts(terminal)] * 3,
        "submit_price_tick": [old_price] * 3})
    return SimpleNamespace(event_prestate=rows, lifecycle=orders)


def _pairs(**changes):
    values = {"edge_score": [.9], "cancel_order_id": [1], "replacement_order_id": [2], "side": ["B"],
        "cancel_ts": [_ts(2)], "replacement_submit_ts": [_ts(2.01)], "cancel_seq": [30], "replacement_submit_seq": [31],
        "directed_price_change_ticks": [1.], "cancel_remaining_before": [100.], "replacement_submit_qty": [100.]}
    values.update(changes)
    return ScoredPairArrays({name: np.asarray(value) for name, value in values.items()})


PARAMS = ScoreParameters(theta_wall_seconds=2, theta_events=100, contract_version=2,
    sequence="seq_both", matching="match_global1to1", registered_logic="best_quote_response_own_bbo", lambda42=.001)


@pytest.mark.parametrize("changes", [{"old_submit": 1}, {"terminal": .9}, {"old_price": 104},
    {"bid_after": 101, "ask_after": 105}, {"ask_after": np.nan}])
def test_invalid_exposure_or_joint_bbo_is_excluded(changes):
    collector = BboResponseCollector(_fixture(**changes), PARAMS)
    collector.consume(_pairs())
    assert collector.finish().matches.empty


def test_own_and_opponent_use_only_their_single_side_event():
    for kwargs, expected in [({}, "own"), ({"bid_after": 100, "ask_after": 105}, "opp")]:
        for name, logic in [("own", "best_quote_response_own_bbo"), ("opp", "best_quote_response_opposite_bbo")]:
            collector = BboResponseCollector(_fixture(**kwargs), replace(PARAMS, registered_logic=logic))
            collector.consume(_pairs())
            assert len(collector.finish().matches) == int(name == expected)


def test_response_transformation_precedes_base_local_best_and_batches_agree():
    first = _pairs(directed_price_change_ticks=[0.], edge_score=[.99])
    second = _pairs(replacement_order_id=[3], directed_price_change_ticks=[2.], edge_score=[.5])
    collector = BboResponseCollector(_fixture(), PARAMS)
    support = BboResponseCollector(_fixture(), PARAMS, support_only=True)
    for values in (first, second):
        collector.consume(values)
        support.consume(values)
    result = collector.finish()
    assert result.matches.replacement_order_id.tolist() == [3]
    np.testing.assert_array_equal(result.best_positive, support.finish().best_positive)
    assert result.matches.edge_score.iloc[0] == result.best_positive[0]
    rejected = BboResponseCollector(_fixture(), replace(PARAMS, lambda42=result.best_positive[0]))
    rejected.consume(second)
    assert rejected.finish().matches.empty


def test_replacement_is_unique_across_real_events():
    artifacts = _fixture()
    row = artifacts.event_prestate.iloc[-1].copy()
    row["seq"], row["event_pos"], row["ts"], row["best_bid_tick_pre"] = 22, 2, _ts(1.002), 102
    artifacts.event_prestate = pd.concat([artifacts.event_prestate, row.to_frame().T], ignore_index=True)
    collector = BboResponseCollector(artifacts, PARAMS)
    collector.consume(_pairs())
    result = collector.finish()
    assert len(result.best_positive) == 2
    assert len(result.matches) == 1
    assert result.telemetry["matching_graph_edges"] == 2


def test_lifetime_pruning_matches_exhaustive_event_cross_product(monkeypatch):
    import algobench.formal_bbo_matching as module
    artifacts = _fixture(old_submit=.9, terminal=1.05)
    rows = artifacts.event_prestate.iloc[:1].copy()
    artifacts.event_prestate = pd.concat([rows] * 21, ignore_index=True)
    artifacts.event_prestate["event_pos"] = np.arange(21)
    artifacts.event_prestate["seq"] = np.arange(20, 41)
    artifacts.event_prestate["ts"] = [_ts(x / 10) for x in range(21)]
    artifacts.event_prestate["best_bid_tick_pre"] = 100 + np.arange(21) % 2
    pairs = _pairs(cancel_seq=[50], replacement_submit_seq=[51], cancel_ts=[_ts(2.5)], replacement_submit_ts=[_ts(2.51)])
    fast = BboResponseCollector(artifacts, PARAMS)
    fast.consume(pairs)
    expected = fast.finish()
    ragged = module._ragged_window_pairs
    monkeypatch.setattr(module, "_ragged_window_pairs", lambda starts, stops: ragged(np.zeros_like(starts), np.full_like(stops, 20)))
    exhaustive = BboResponseCollector(artifacts, PARAMS)
    exhaustive.consume(pairs)
    actual = exhaustive.finish()
    assert len(expected.matches) == 1
    pd.testing.assert_frame_equal(actual.matches, expected.matches)
    np.testing.assert_array_equal(actual.best_positive, expected.best_positive)


def test_f42_plan_uses_global_response_collector_and_preserves_f45_plan():
    f45 = replace(PARAMS, contract_version=1, registered_logic="spread_narrowing_response")
    old = PairReductionPlan.from_parameter_specs([("spread_change_response", f45)])
    new = PairReductionPlan.from_parameter_specs([("best_quote_response", PARAMS), ("spread_change_response", f45)])
    assert len(new.bbo_specs) == 1
    assert new.transform_specs == old.transform_specs
    assert new.response_plan == old.response_plan
    assert new.bbo_specs[0].signature.include_price is False
    assert new.bbo_specs[0].signature.quantity_gate_fraction == .1


def test_response_candidate_merge_is_invariant_to_batches_and_input_order():
    batches = [_pairs(replacement_order_id=[2 + i % 2], edge_score=[.3 + .05 * (i % 7)],
                      directed_price_change_ticks=[1. + i % 3]) for i in range(13)]
    combined = ScoredPairArrays({name: np.concatenate([row.array(name) for row in batches]) for name in batches[0].columns})
    reference = BboResponseCollector(_fixture(), PARAMS)
    reference.consume(combined)
    expected = reference.finish()
    for sequence in (batches, batches[::-1]):
        collector = BboResponseCollector(_fixture(), PARAMS)
        for batch in sequence:
            collector.consume(batch)
        actual = collector.finish()
        pd.testing.assert_frame_equal(actual.matches, expected.matches)
        np.testing.assert_array_equal(actual.best_positive, expected.best_positive)


@pytest.mark.parametrize("logic", ["best_quote_response_own_bbo", "best_quote_response_opposite_bbo"])
@pytest.mark.parametrize("theta", [2., .00001])
@pytest.mark.parametrize("axis", ["bid", "ask", "mixed"])
def test_support_action_groups_match_exhaustive_responses_bitwise(logic, theta, axis):
    rng = np.random.default_rng(9231)
    artifacts = _fixture()
    rows = pd.concat([artifacts.event_prestate.iloc[:1]] * 41, ignore_index=True)
    rows["event_pos"], rows["seq"] = np.arange(41), np.arange(20, 61)
    rows["ts"] = [_ts(.8 + i * .001137) for i in range(41)]
    rows["best_bid_tick_pre"] = 100 + np.cumsum(rng.integers(-1, 2, 41))
    rows["best_ask_tick_pre"] = rows["best_bid_tick_pre"].max() + 6
    if axis == "ask":
        rows["best_ask_tick_pre"] = rows["best_bid_tick_pre"].to_numpy() + 25
        rows["best_bid_tick_pre"] = 90
    elif axis == "mixed":
        changes = rng.integers(-1, 2, 41)
        rows["best_bid_tick_pre"] = 90 + np.cumsum(np.where(np.arange(41) % 2 == 0, changes, 0))
        rows["best_ask_tick_pre"] = 120 + np.cumsum(np.where(np.arange(41) % 2 == 1, changes, 0))
    artifacts.event_prestate = rows
    artifacts.lifecycle["terminal_seq"] = [80., np.nan, 30.]
    pieces = []
    for i in range(113):
        pieces.append(_pairs(cancel_order_id=[1 + i % 3], replacement_order_id=[200+i],
            side=["B" if i % 5 else "S"], edge_score=[rng.uniform(.01, 1)],
            directed_price_change_ticks=[rng.choice([-2., 0., .5, 2.])],
            cancel_remaining_before=[100.], replacement_submit_qty=[rng.choice([20., 100., 130.])],
            cancel_ts=[_ts(1. + (i % 3) * .01)], replacement_submit_ts=[_ts(1.2 if i % 2 else .9)],
            cancel_seq=[90+i%3], replacement_submit_seq=[100 if i%2 else 70]))
    arrays = ScoredPairArrays({name: np.concatenate([p.array(name) for p in pieces]) for name in pieces[0].columns})
    for penalty in [0., .001, .3, 1.]:
        params = replace(PARAMS, registered_logic=logic, theta_wall_seconds=theta, lambda42=penalty)
        reference = BboResponseCollector(artifacts, params)
        compact = BboResponseCollector(artifacts, params, support_only=True)
        reference.consume(arrays)
        for batch in (pieces[:57], pieces[57:]):
            compact.consume(ScoredPairArrays({name: np.concatenate([p.array(name) for p in batch]) for name in pieces[0].columns}))
        expected, actual = reference.finish(), compact.finish()
        np.testing.assert_array_equal(actual.best_positive.view(np.uint64), expected.best_positive.view(np.uint64))
        for name in ("positive_response_candidates", "penalty_rejected_candidates"):
            assert actual.telemetry[name] == expected.telemetry[name]


def test_response_count_binary_search_keeps_subnormal_and_penalty_boundaries():
    from algobench.formal_bbo_matching import _product_counts
    values = np.array([np.nextafter(0., 1.), 1e-300, .25, np.nextafter(.25, 1.), 1.])
    for kernel in [0., np.nextafter(0., 1.), 1e-30, .5, 1.]:
        response = kernel * values
        for penalty in [0., .125, np.nextafter(.125, 0.), 1.]:
            pos, rej = _product_counts(values, np.array([0, len(values)]), np.array([0]), np.array([kernel]), penalty)
            assert pos == int((response > 0).sum())
            assert rej == int(((response > 0) & (response <= penalty)).sum())


def test_compact_preserves_full_sort_winners_ties_and_all_column_dtypes():
    rng = np.random.default_rng(73021)
    n = 5000
    frame = pd.DataFrame(dict(side=rng.choice(["B", "S"], n), event_id=rng.integers(0, 7, n),
        replacement_order_id=rng.integers(0, 13, n), cancel_order_id=rng.integers(0, 4, n),
        episode_end_ts=rng.integers(0, 3, n), episode_end_seq=rng.integers(0, 3, n),
        action_ts=rng.integers(3, 6, n), action_seq=rng.integers(3, 6, n),
        edge_score=rng.choice([np.nextafter(0., 1.), .1, .5, 1.], n), payload=np.arange(n)))
    for source in (frame, frame.iloc[::-1], frame.iloc[:0]):
        expected = source.sort_values(["edge_score", "episode_end_ts", "episode_end_seq", "action_ts",
            "action_seq", "cancel_order_id", "replacement_order_id"],
            ascending=[False, True, True, True, True, True, True], kind="stable").drop_duplicates(
                ["side", "event_id", "replacement_order_id"]).reset_index(drop=True)
        pd.testing.assert_frame_equal(BboResponseCollector._compact(source), expected, check_exact=True)
        chunks = [BboResponseCollector._compact(source.iloc[positions], ordered=False)
            for positions in np.array_split(np.arange(len(source)), 7)]
        combined = BboResponseCollector._compact(pd.concat(chunks, ignore_index=True))
        pd.testing.assert_frame_equal(combined, expected, check_exact=True)
