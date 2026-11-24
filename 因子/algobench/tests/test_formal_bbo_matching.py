from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_bbo_matching import BboResponseCollector
from algobench.formal_structural_calibration import _ragged_window_pairs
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


def test_bbo_shared_inputs_group_each_scored_batch_by_its_own_actions():
    from algobench.formal_bbo_matching import BboResponseInputs
    artifacts = _fixture()
    shared = BboResponseInputs(artifacts)
    batches = [
        _pairs(edge_score=[.9, .8], cancel_order_id=[1, 1], replacement_order_id=[2, 3],
            side=['B', 'B'], cancel_ts=[_ts(2), _ts(2)], replacement_submit_ts=[_ts(2.01), _ts(2.02)],
            cancel_seq=[30, 30], replacement_submit_seq=[31, 32], directed_price_change_ticks=[1., 2.],
            cancel_remaining_before=[100., 100.], replacement_submit_qty=[100., 100.]),
        _pairs(edge_score=[.9, .8], cancel_order_id=[1, 1], replacement_order_id=[2, 3],
            side=['B', 'B'], cancel_ts=[_ts(2), _ts(2)], replacement_submit_ts=[_ts(1.2), _ts(1.5)],
            cancel_seq=[30, 30], replacement_submit_seq=[31, 32], directed_price_change_ticks=[1., 2.],
            cancel_remaining_before=[100., 100.], replacement_submit_qty=[100., 100.]),
    ]
    reference = BboResponseCollector(artifacts, PARAMS)
    candidate = BboResponseCollector(artifacts, PARAMS, inputs=shared)
    for batch, groups in zip(batches, (1, 2)):
        prepared = shared.prepare_pairs(batch, PARAMS)
        assert len(shared.support_groups(prepared)[0]) == groups
        reference.consume(batch)
        candidate.consume(batch)
    pd.testing.assert_frame_equal(reference.finish().matches, candidate.finish().matches, check_exact=True)


@pytest.mark.parametrize('own',[True,False])
@pytest.mark.parametrize('minimum_window_pairs',[0,100_000])
@pytest.mark.parametrize('score',[.9,np.nextafter(0.,1.)])
@pytest.mark.parametrize('same_geometry',[True,False])
@pytest.mark.parametrize('side,shift',[('B',1),('B',-1),('S',1),('S',-1)])
def test_shared_zero_penalty_variants_preserve_exact_supports(monkeypatch,own,score,same_geometry,side,shift,minimum_window_pairs):
    import algobench.formal_bbo_matching as matching
    monkeypatch.setattr(matching,'_PRUNED_MIN_WINDOW_PAIRS',minimum_window_pairs)
    from algobench.formal_bbo_matching import consume_zero_penalty_variants
    bid_changed=(side=='B')==own
    artifacts=_fixture(bid_after=100+shift if bid_changed else 100,
        ask_after=104 if bid_changed else 104+shift,side=side,old_price=99 if side=='B' else 106)
    params=replace(PARAMS,lambda42=0.,registered_logic='best_quote_response_own_bbo' if own
        else 'best_quote_response_opposite_bbo')
    reference=[BboResponseCollector(artifacts,params,support_only=True) for _ in range(2)]
    actual=[BboResponseCollector(artifacts,params,support_only=True) for _ in range(2)]
    traversals=[]
    original=BboResponseCollector._compute_weighted_action_windows
    def observed(self,*args,**kwargs):
        traversals.append(self)
        yield from original(self,*args,**kwargs)
    monkeypatch.setattr(BboResponseCollector,'_compute_weighted_action_windows',observed)
    shared=0
    for value in (score,.5,0.):
        batches=[_pairs(edge_score=[value],side=[side]),_pairs(edge_score=[value],side=[side],
            directed_price_change_ticks=[-1.],cancel_remaining_before=[100.],replacement_submit_qty=[50.],
            cancel_ts=[_ts(2 if same_geometry else 1.5)])]
        for collector,batch in zip(reference,batches):
            collector.consume(batch)
        traversals.clear()
        telemetry=consume_zero_penalty_variants(actual,batches)
        shared+=telemetry['shared_window_pairs']
        if same_geometry and value>0:
            assert len(traversals)==(0 if 'counted_eligible_pairs' in telemetry else 1)
        for a,b in zip(actual,reference):
            np.testing.assert_array_equal(a.best.view(np.uint64),b.best.view(np.uint64))
            assert a.positive_count==b.positive_count
    assert bool(shared)==same_geometry


@pytest.mark.parametrize('bucket',[250_000_000,1_000_000_000,3_110_000_000])
@pytest.mark.parametrize('own',[False,True])
def test_pruned_action_visit_order_preserves_competing_exact_maxima(monkeypatch,bucket,own):
    import algobench.formal_bbo_matching as matching
    monkeypatch.setattr(matching,'_PRUNED_TIME_BUCKET_NS',bucket)
    monkeypatch.setattr(matching,'_PRUNED_ACTION_BLOCK',2)
    monkeypatch.setattr(matching,'_PRUNED_MIN_WINDOW_PAIRS',0)
    artifacts=_fixture(bid_after=101 if own else 100,ask_after=104 if own else 105)
    params=replace(PARAMS,lambda42=0.,registered_logic='best_quote_response_own_bbo' if own else 'best_quote_response_opposite_bbo')
    reference=[BboResponseCollector(artifacts,params,support_only=True) for _ in range(2)]
    observed=[BboResponseCollector(artifacts,params,support_only=True) for _ in range(2)]
    batch=_pairs(edge_score=[.2,.99,.3,.7],cancel_order_id=[1]*4,replacement_order_id=[2]*4,side=['B']*4,
        cancel_ts=[_ts(i) for i in (2.8,2.,1.4,2.2)],replacement_submit_ts=[_ts(i) for i in (2.81,2.01,1.41,2.21)],
        cancel_seq=[38,30,24,32],replacement_submit_seq=[39,31,25,33],directed_price_change_ticks=[1.]*4,
        cancel_remaining_before=[100.]*4,replacement_submit_qty=[100.]*4)
    for collector in reference:
        collector.consume(batch)
    matching.consume_zero_penalty_variants(observed,[batch,batch])
    for left,right in zip(reference,observed):
        assert left.positive_count==right.positive_count
        np.testing.assert_array_equal(left.best.view(np.uint64),right.best.view(np.uint64))


def test_streaming_edge_accumulator_preserves_sort_oracle_across_growth_and_ties():
    from algobench.formal_bbo_matching import BboEdgeAccumulator
    rng = np.random.default_rng(911195)
    n = 12001
    frame = pd.DataFrame(dict(event_id=rng.integers(0, 17, n), side=rng.choice(["B", "S"], n),
        episode_end_ts=np.zeros(n, dtype=np.int64), episode_end_seq=np.zeros(n, dtype=np.int64),
        action_ts=rng.integers(30, 40, n), action_seq=rng.integers(50, 60, n),
        cancel_order_id=rng.integers(1, 20, n),
        replacement_order_id=rng.choice([-(2**63), 2**63-1, 3, 4, 2**53+1], n),
        replacement_submit_ts=np.arange(n, dtype=np.int64),
        replacement_submit_seq=np.arange(n, dtype=np.int64),
        edge_score=rng.choice([.1, np.nextafter(.1, 1.), .5], n)))
    frame.episode_end_ts = frame.event_id * 7
    frame.episode_end_seq = frame.event_id * 11
    for source in (frame, frame.iloc[::-1], frame.iloc[:0]):
        accumulator = BboEdgeAccumulator()
        for ids in np.array_split(np.arange(len(source)), 89):
            rows = source.iloc[ids]
            accumulator.append(rows.event_id.to_numpy(), (rows.side == "S").to_numpy(dtype=np.int64),
                rows.replacement_order_id.to_numpy(), rows.edge_score.to_numpy(),
                rows.action_ts.to_numpy(), rows.action_seq.to_numpy(), rows.cancel_order_id.to_numpy(),
                rows.replacement_submit_ts.to_numpy(), rows.replacement_submit_seq.to_numpy())
        actual = BboResponseCollector._compact(accumulator.frame(np.arange(17)*7, np.arange(17)*11))
        unique = BboResponseCollector._compact(accumulator.frame(np.arange(17)*7, np.arange(17)*11), unique=True)
        expected = BboResponseCollector._compact(source)
        pd.testing.assert_frame_equal(actual, expected, check_exact=True)
        pd.testing.assert_frame_equal(unique, expected, check_exact=True)


def test_fused_response_eligibility_preserves_boundaries_missing_and_event_order():
    from algobench.formal_bbo_matching import _eligible_response_pairs
    rng = np.random.default_rng(4271)
    edge, event = (rng.integers(0, 19, 2001, dtype=np.int64) for _ in range(2))
    bid_changed, buy = (rng.choice([True, False], 19) for _ in range(2))
    bid, ask, old_price, submit_seq, terminal_seq = (rng.choice([np.nan, -np.inf, 0., 1., 2., 3., np.inf], 19) for _ in range(5))
    ts, seq, submit_ts, terminal_ts, action_seq = (rng.integers(-1, 4, 19, dtype=np.int64) for _ in range(5))
    for own in (False, True):
        expected = ((bid_changed[event] == buy[edge]) == own)
        expected &= np.where(buy[edge], old_price[edge] < ask[event], old_price[edge] > bid[event])
        expected &= (submit_seq[edge] < seq[event]) & (seq[event] < action_seq[edge])
        expected &= (submit_ts[edge] < ts[event]) & (ts[event] <= terminal_ts[edge])
        expected &= (~np.isfinite(terminal_seq[edge])) | (seq[event] <= terminal_seq[edge])
        actual = _eligible_response_pairs(edge, event, bid_changed, bid, ask, ts, seq, own,
            buy, old_price, submit_seq, submit_ts, terminal_ts, terminal_seq, action_seq)
        np.testing.assert_array_equal(actual, expected)


def test_unique_accumulator_graph_finishes_without_repeating_edge_deduplication(monkeypatch):
    import algobench.formal_bbo_matching as matching
    reference = ExhaustiveBboCollector(_fixture(), PARAMS)
    actual = BboResponseCollector(_fixture(), PARAMS)
    for weight in (.4, .9, .9):
        batch = _pairs(edge_score=[weight])
        reference.consume(batch)
        actual.consume(batch)
    expected = reference.finish()
    def duplicate_pass(*args, **kwargs):
        raise AssertionError("unique accumulator graph repeated edge deduplication")
    monkeypatch.setattr(matching, "_packed_edge_winner_positions", duplicate_pass)
    observed = actual.finish()
    pd.testing.assert_frame_equal(observed.matches, expected.matches, check_exact=True)
    np.testing.assert_array_equal(observed.best_positive, expected.best_positive)
    assert observed.telemetry["matching_graph_edges"] == expected.telemetry["matching_graph_edges"]


def test_fused_best_updates_equal_repeated_numpy_maximum_at():
    from algobench.formal_bbo_matching import _update_response_best
    rng = np.random.default_rng(4242)
    buy = rng.choice([True, False], 31)
    edge, event = (rng.integers(0, 31, 10001, dtype=np.int64) for _ in range(2))
    response = rng.choice([np.nan, np.inf, -np.inf, -.1, 0., -0., np.nextafter(0., 1.), .1, .9], len(edge))
    actual, expected = np.zeros((2, 31)), np.zeros((2, 31))
    for positions in np.array_split(np.arange(len(edge)), 7):
        selected = positions[np.isfinite(response[positions]) & (response[positions] > 0)]
        np.maximum.at(expected, ((~buy[edge[selected]]).astype(int), event[selected]), response[selected])
        _update_response_best(actual, buy, edge[positions], event[positions], response[positions])
    np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("readonly", [False, True])
def test_zero_penalty_response_reduction_preserves_product_bits_and_complete_counts(readonly):
    from algobench.formal_bbo_matching import (
        _reduce_zero_penalty_responses, _zero_penalty_amplitudes,
        _zero_penalty_product_count, _update_response_best,
    )
    rng = np.random.default_rng(20261022)
    count = 29
    buy = rng.choice([False, True], count)
    edge, event = (rng.integers(0, count, 3001, dtype=np.int64) for _ in range(2))
    chase = rng.choice([False, True], len(edge))
    choices = np.array([0., np.nextafter(0., 1.), 1e-300, .25,
                        np.nextafter(.25, 1.), 1., np.nan, np.inf])
    weighted = rng.choice(choices, len(edge))
    amplitudes = tuple(_zero_penalty_amplitudes(
        rng.choice(choices, 377), rng.integers(0, count, 377, dtype=np.int64), count)
        for _ in range(2))
    expected, actual = np.zeros((2, count)), np.zeros((2, count))
    if readonly:
        for value in (buy, edge, event, chase, weighted, *amplitudes[0], *amplitudes[1]):
            value.setflags(write=False)
    with np.errstate(invalid="ignore", under="ignore"):
        response = weighted * np.where(chase, amplitudes[0][2][edge], amplitudes[1][2][edge])
        _update_response_best(expected, buy, edge, event, response)
        expected_count = sum(int(_zero_penalty_product_count(
            amplitudes[kind][0], amplitudes[kind][1], amplitudes[kind][3],
            edge[chase == wanted], weighted[chase == wanted]))
            for kind, wanted in enumerate((True, False)))
        actual_count = 0
        for positions in np.array_split(np.arange(len(edge)), 7):
            actual_count += int(_reduce_zero_penalty_responses(actual, buy, edge[positions],
                event[positions], chase[positions], weighted[positions], *amplitudes))
    np.testing.assert_array_equal(actual.view(np.uint64), expected.view(np.uint64))
    assert actual_count == expected_count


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


def test_lifetime_pruning_matches_exhaustive_event_cross_product():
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
    exhaustive = ExhaustiveBboCollector(artifacts, PARAMS)
    prepared = exhaustive.inputs.prepare_pairs(pairs, PARAMS)
    prepared["starts"][:] = 0
    prepared["stops"][:] = len(exhaustive.ts)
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


@pytest.mark.parametrize("support_only", [True, False])
@pytest.mark.parametrize("logic", ["best_quote_response_own_bbo", "best_quote_response_opposite_bbo"])
@pytest.mark.parametrize("theta", [2., .00001])
@pytest.mark.parametrize("axis", ["bid", "ask", "mixed"])
@pytest.mark.parametrize("event_group_threshold", [0, 65536, "indexed"])
def test_action_groups_match_exhaustive_responses_bitwise(logic, theta, axis, support_only, event_group_threshold, monkeypatch):
    import algobench.formal_bbo_matching as matching
    monkeypatch.setattr(matching, "_EVENT_GROUP_MIN_CANDIDATES", 0 if event_group_threshold == "indexed" else event_group_threshold)
    if event_group_threshold == "indexed":
        monkeypatch.setattr(matching, "_INDEXED_MIN_CANDIDATES", 0)
        monkeypatch.setattr(matching, "_INDEXED_MIN_DENSITY", 0)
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
        reference = ExhaustiveBboCollector(artifacts, params)
        compact = BboResponseCollector(artifacts, params, support_only=support_only)
        reference.consume(arrays)
        for batch in (pieces[:57], pieces[57:]):
            compact.consume(ScoredPairArrays({name: np.concatenate([p.array(name) for p in batch]) for name in pieces[0].columns}))
        expected, actual = reference.finish(), compact.finish()
        if not support_only:
            pd.testing.assert_frame_equal(actual.matches, expected.matches, check_exact=True)
        np.testing.assert_array_equal(actual.best_positive.view(np.uint64), expected.best_positive.view(np.uint64))
        for name in ("positive_response_candidates", "penalty_rejected_candidates"):
            assert actual.telemetry[name] == expected.telemetry[name]
        if not support_only:
            traversal = actual.telemetry["traversal_diagnostics"]
            assert sum(traversal[name] for name in ("indexed_candidates", "event_candidates", "direct_candidates")) == (
                actual.telemetry["positive_response_candidates"] - actual.telemetry["penalty_rejected_candidates"])


def test_response_count_binary_search_keeps_subnormal_and_penalty_boundaries():
    from algobench.formal_bbo_matching import _product_counts, _product_ranges
    values = np.array([np.nextafter(0., 1.), 1e-300, .25, np.nextafter(.25, 1.), 1.])
    for kernel in [0., np.nextafter(0., 1.), 1e-30, .5, 1.]:
        response = kernel * values
        for penalty in [0., .125, np.nextafter(.125, 0.), 1.]:
            pos, rej = _product_counts(values, np.array([0, len(values)]), np.array([0]), np.array([kernel]), penalty)
            assert pos == int((response > 0).sum())
            assert rej == int(((response > 0) & (response <= penalty)).sum())
            _, _, starts, stops = _product_ranges(values, np.array([0, len(values)]), np.array([0]), np.array([kernel]), penalty)
            np.testing.assert_array_equal(np.arange(starts[0], stops[0]), np.flatnonzero((response > 0) & (response > penalty)))


def test_zero_penalty_group_counts_preserve_underflow_and_group_maxima():
    from algobench.formal_bbo_matching import _zero_penalty_amplitudes, _zero_penalty_product_count
    rng = np.random.default_rng(420610)
    values = rng.choice([np.nan, -1., 0., np.nextafter(0., 1.), 1e-300, .25, .5, 1.], 3001)
    groups = rng.integers(0, 31, len(values), dtype=np.int64)
    packed, offsets, maximum, minimum = _zero_penalty_amplitudes(values, groups, 33)
    for group in range(33):
        expected = values[(groups == group) & np.isfinite(values) & (values > 0)]
        np.testing.assert_array_equal(packed[offsets[group]:offsets[group + 1]], expected)
        assert maximum[group] == (expected.max() if len(expected) else 0.)
        assert minimum[group] == (expected.min() if len(expected) else np.inf)
    queries = rng.integers(0, 33, 101, dtype=np.int64)
    kernels = rng.choice([np.nan, np.inf, -1., 0., np.nextafter(0., 1.), 1e-100, .5, 1.], len(queries))
    expected_count = sum(int(np.count_nonzero(kernel * packed[offsets[group]:offsets[group + 1]] > 0))
        for group, kernel in zip(queries, kernels) if np.isfinite(kernel) and kernel > 0)
    assert _zero_penalty_product_count(packed, offsets, minimum, queries, kernels) == expected_count


def test_compact_amplitudes_preserve_group_statistics_and_full_value_order():
    from algobench.formal_bbo_matching import _zero_penalty_amplitudes, _zero_penalty_amplitude_summary
    rng=np.random.default_rng(112091)
    values=rng.choice([np.nan,-np.inf,np.inf,-1.,0.,np.nextafter(0.,1.),1e-300,.5,1.],3001)
    groups=rng.integers(0,31,len(values),dtype=np.int64)
    compact=_zero_penalty_amplitude_summary(values,groups,33)
    full=_zero_penalty_amplitudes(values,groups,33)
    assert len(compact[0])==0
    for actual,expected in zip(compact[1:],full[1:]):
        np.testing.assert_array_equal(actual.view(np.uint64),expected.view(np.uint64))
    for group in range(33):
        expected=values[(groups==group)&np.isfinite(values)&(values>0)]
        np.testing.assert_array_equal(full[0][full[1][group]:full[1][group+1]],expected)


@pytest.mark.parametrize('size',[0,1,31,3001])
def test_array_action_groups_preserve_first_occurrence_and_int64_keys(size):
    from algobench.formal_bbo_matching import _array_action_group_codes
    rng=np.random.default_rng(770121)
    bounds=np.array([-(2**63),-(2**53)-1,-1,0,1,2**53+1,2**63-1],dtype=np.int64)
    old,timestamps,sequences=(rng.choice(bounds,size) for _ in range(3))
    buy=rng.choice([False,True],size)
    expected_groups=[];expected_representatives=[];lookup={}
    for i,key in enumerate(zip(old,buy,timestamps,sequences)):
        if key not in lookup:
            lookup[key]=len(lookup);expected_representatives.append(i)
        expected_groups.append(lookup[key])
    representatives,groups=_array_action_group_codes(old,buy,timestamps,sequences)
    np.testing.assert_array_equal(representatives,expected_representatives)
    np.testing.assert_array_equal(groups,expected_groups)


@pytest.mark.parametrize('power',[1.,2.])
@pytest.mark.parametrize('score',[.9,np.nextafter(0.,1.)])
def test_shared_amplitude_storage_follows_strict_product_proof(monkeypatch,power,score):
    import algobench.formal_bbo_matching as matching
    artifacts=_fixture(bid_after=101)
    params=replace(PARAMS,lambda42=0.,p=power)
    reference=[BboResponseCollector(artifacts,params,support_only=True) for _ in range(2)]
    actual=[BboResponseCollector(artifacts,params,support_only=True) for _ in range(2)]
    batches=[_pairs(edge_score=[score]),_pairs(edge_score=[score],directed_price_change_ticks=[-1.],
        replacement_submit_qty=[50.])]
    for collector,batch in zip(reference,batches):
        collector.consume(batch)
    modes=[]
    original=matching.BboResponseInputs.prepare_zero_penalty_actions
    def observed(self,*args,**kwargs):
        modes.append(bool(kwargs.get('compact_amplitudes',False)))
        return original(self,*args,**kwargs)
    monkeypatch.setattr(matching.BboResponseInputs,'prepare_zero_penalty_actions',observed)
    monkeypatch.setattr(matching,'_PRUNED_MIN_WINDOW_PAIRS',100_000)
    matching.consume_zero_penalty_variants(actual,batches)
    assert modes[:2]==[True,True]
    assert (False in modes)==(power!=1. or score<1e-300)
    for a,b in zip(actual,reference):
        np.testing.assert_array_equal(a.best.view(np.uint64),b.best.view(np.uint64))
        assert a.positive_count==b.positive_count


def test_product_threshold_histogram_preserves_float64_underflow_boundaries():
    from algobench.formal_bbo_matching import _positive_product_thresholds, _histogram_product_count
    rng = np.random.default_rng(4210)
    kernels = np.r_[np.nextafter(0., 1.), np.nextafter(.5, 0.), .5, np.nextafter(.5, 1.),
                    np.exp(rng.uniform(-744., 0., 1501))]
    raw = _positive_product_thresholds(kernels)
    assert np.all(raw * kernels > 0.)
    assert np.all(np.nextafter(raw, 0.) * kernels == 0.)
    thresholds, counts = np.unique(raw, return_counts=True)
    cumulative = np.cumsum(counts, dtype=np.int64)
    values = np.r_[raw, np.nextafter(raw, 0.), np.nextafter(raw, 1.),
                   np.exp(rng.uniform(-744., 0., 1501))]
    values = values[values > 0.]
    expected = sum(int(np.count_nonzero(value * kernels > 0.)) for value in values)
    assert _histogram_product_count(values, 0, len(values), values.min(), thresholds, cumulative) == expected


def test_action_bitmap_counts_all_distinct_actions_in_bounded_blocks():
    from algobench.formal_bbo_matching import _register_action_bitmap, njit
    lookup = {}
    if njit:
        from numba import types
        from numba.typed import Dict
        lookup = Dict.empty(types.UniTuple(types.int64, 3), types.uint64)
    ranks = np.arange(100_003, dtype=np.int64)
    old = np.full(len(ranks), 7, dtype=np.int64)
    buy = np.ones(len(ranks), dtype=bool)
    assert not _register_action_bitmap(old, buy, ranks, lookup).any()
    assert _register_action_bitmap(old, buy, ranks[::-1], lookup).all()
    assert len(lookup) == (len(ranks) + 63) // 64
    assert not _register_action_bitmap(old, ~buy, ranks, lookup).any()


def test_whole_day_singleton_actions_and_shared_statistics_match_batch_supports():
    from algobench.formal_bbo_matching import BboResponseInputs
    artifacts = _fixture()
    artifacts.event_prestate["event_leg"] = ["cancel", "order"]
    artifacts.event_prestate["action_order_id"] = [1, 2]
    artifacts.lifecycle.loc[artifacts.lifecycle.order_id == 2, "submit_seq"] = 25
    artifacts.lifecycle.loc[artifacts.lifecycle.order_id == 2, "submit_ts"] = _ts(1.5)
    shared = BboResponseInputs(artifacts)
    params = replace(PARAMS, lambda42=0.)
    actual = BboResponseCollector(artifacts, params, inputs=shared, support_only=True, whole_day_actions=True)
    expected = BboResponseCollector(artifacts, params, support_only=True)
    batch = _pairs(replacement_submit_ts=[_ts(1.5)], replacement_submit_seq=[25])
    actual.consume(batch)
    expected.consume(batch)
    assert not actual._day_actions
    a, b = actual.finish(), expected.finish()
    np.testing.assert_array_equal(a.best_positive.view(np.uint64), b.best_positive.view(np.uint64))
    assert a.telemetry["positive_response_candidates"] == b.telemetry["positive_response_candidates"]


@pytest.mark.parametrize('budget',[0,1,1024*1024])
@pytest.mark.parametrize('activity',['superset','disjoint'])
def test_shared_batch_windows_cover_variant_specific_viability_and_capacity(budget,activity):
    from algobench.formal_bbo_matching import BboResponseInputs,BboWindowFeatureCache
    artifacts = _fixture()
    params = replace(PARAMS,lambda42=0.)
    cache = BboWindowFeatureCache(maximum_bytes=budget)
    batch = _pairs(edge_score=[.9,.8],cancel_order_id=[1,2],replacement_order_id=[2,3],
        side=['B','B'],cancel_ts=[_ts(2)]*2,replacement_submit_ts=[_ts(2.01)]*2,
        cancel_seq=[30]*2,replacement_submit_seq=[31]*2,directed_price_change_ticks=[0.,1.],
        cancel_remaining_before=[100.]*2,replacement_submit_qty=[100.]*2)
    cache.begin(batch)
    inputs = [BboResponseInputs(artifacts) for _ in range(2)]
    for value in inputs:
        cache.bind(value)
    collectors = [BboResponseCollector(artifacts,params,inputs=value,support_only=True) for value in inputs]
    reference = BboResponseCollector(artifacts,params,support_only=True)
    def activity_profiles(arrays, params, positions, profiles):
        aggressive = np.maximum(profiles[0],.5) if activity=='superset' else np.asarray([.5,0.])
        return aggressive,profiles[1],profiles[2]
    inputs[1].public_profiles = reference.inputs.public_profiles = activity_profiles
    collectors[0].consume(batch)
    collectors[1].consume(batch)
    reference.consume(batch)
    actual,expected = collectors[1].finish(),reference.finish()
    np.testing.assert_array_equal(actual.best_positive.view(np.uint64),expected.best_positive.view(np.uint64))
    assert actual.telemetry['positive_response_candidates']==expected.telemetry['positive_response_candidates']>0
    assert cache.bytes<=budget
    if budget==1024*1024:
        assert cache.hits>0
        if activity=='superset':
            assert cache.reused_window_pairs>0
        for geometry,covered,chunks,_ in cache.entries.values():
            assert covered.base is None
            assert all(array.base is None for array in geometry.values())
            assert all(array.base is None for chunk in chunks for array in chunk)
    cache.begin(object())
    assert cache.bytes==0 and not cache.entries
    with pytest.raises(ValueError,match='same event source'):
        cache.bind(BboResponseInputs(_fixture()))


@pytest.mark.parametrize("logic", ["best_quote_response_own_bbo", "best_quote_response_opposite_bbo"])
@pytest.mark.parametrize("cache_bytes", [0, 1024 * 1024])
def test_whole_day_actions_preserve_cross_batch_support_and_positive_counts(logic, cache_bytes):
    params = replace(PARAMS, lambda42=0., registered_logic=logic)
    artifacts = _fixture(bid_after=100, ask_after=105) if "opposite" in logic else _fixture()
    expected = BboResponseCollector(artifacts, params, support_only=True, record_action_diagnostics=True)
    actual = BboResponseCollector(artifacts, params, support_only=True,
                                  whole_day_actions=True, action_cache_max_bytes=cache_bytes, record_action_diagnostics=True)
    for amplitude in (.9, .3, np.nextafter(0., 1.), .99):
        batch = _pairs(edge_score=[amplitude], directed_price_change_ticks=[1.])
        expected.consume(batch)
        actual.consume(batch)
    a, b = actual.finish(), expected.finish()
    np.testing.assert_array_equal(a.best_positive.view(np.uint64), b.best_positive.view(np.uint64))
    assert a.telemetry["positive_response_candidates"] == b.telemetry["positive_response_candidates"]
    assert a.telemetry["action_diagnostics"]["unique_actions"] == 1
    assert a.telemetry["action_diagnostics"]["cross_batch_duplicate_actions"] == 3
    assert a.telemetry["action_diagnostics"]["window_traversals"] == 1
    assert b.telemetry["action_diagnostics"]["window_traversals"] == 4
    assert a.telemetry["action_diagnostics"]["cached_window_bytes"] <= cache_bytes
    assert actual.retained_bytes() < 4096


def test_optional_action_statistics_do_not_enter_the_default_response_path(monkeypatch):
    import algobench.formal_bbo_matching as matching
    params = replace(PARAMS, lambda42=0.)
    expected = BboResponseCollector(_fixture(), params, support_only=True, record_action_diagnostics=True)
    expected.consume(_pairs())
    monkeypatch.setattr(matching, "_register_action_bitmap", lambda *args: pytest.fail("disabled action statistics were evaluated"))
    actual = BboResponseCollector(_fixture(), params, support_only=True)
    actual.consume(_pairs())
    a, b = actual.finish(), expected.finish()
    np.testing.assert_array_equal(a.best_positive.view(np.uint64), b.best_positive.view(np.uint64))
    assert a.telemetry["positive_response_candidates"] == b.telemetry["positive_response_candidates"]
    assert actual.inputs.action_axis is None


@pytest.mark.parametrize("logic", ["best_quote_response_own_bbo", "best_quote_response_opposite_bbo"])
def test_zero_penalty_projects_lifetime_once_per_distinct_action(logic, monkeypatch):
    n = 257
    params = replace(PARAMS, registered_logic=logic, lambda42=0.)
    artifacts = _fixture()
    batch = _pairs(edge_score=np.resize([.9, .3, np.nan, 0., np.inf], n),
        cancel_order_id=np.resize([1, 2, 1, 999], n), replacement_order_id=np.arange(n) + 100,
        side=np.resize(["B", "S"], n), cancel_ts=[_ts(2)] * n,
        replacement_submit_ts=[_ts(2.01 if i % 3 else 1.9) for i in range(n)],
        cancel_seq=np.full(n, 30), replacement_submit_seq=np.resize([31, 29], n),
        directed_price_change_ticks=np.resize([-2., 0., 1., 3.], n),
        cancel_remaining_before=np.full(n, 100.), replacement_submit_qty=np.resize([50., 100., 130.], n))
    actual = BboResponseCollector(artifacts, params, support_only=True)
    order_index = actual.inputs.orders.index
    projected = []
    original = pd.Index.get_indexer
    def record(index, target, *args, **kwargs):
        if index is order_index:
            projected.append(len(target))
        return original(index, target, *args, **kwargs)
    monkeypatch.setattr(pd.Index, "get_indexer", record)
    actual.consume(batch)
    scores = batch.array("edge_score")
    positive = np.flatnonzero(np.isfinite(scores) & (scores > 0))
    keys = {(int(batch.array("cancel_order_id")[i]), batch.array("side")[i] == "B",
             min(batch.array("cancel_ts")[i], batch.array("replacement_submit_ts")[i]),
             min(batch.array("cancel_seq")[i], batch.array("replacement_submit_seq")[i])) for i in positive}
    assert sum(projected) <= len(keys)
    reference = ExhaustiveBboCollector(artifacts, params)
    reference.consume(batch)
    observed, expected = actual.finish(), reference.finish()
    np.testing.assert_array_equal(observed.best_positive.view(np.uint64), expected.best_positive.view(np.uint64))
    assert observed.telemetry["positive_response_candidates"] == expected.telemetry["positive_response_candidates"]


def test_action_group_keys_preserve_int64_extremes_and_canonical_first_rows():
    from algobench.formal_bbo_matching import _canonical_action_groups
    rng = np.random.default_rng(420711)
    old = rng.choice(np.array([-(2**63), 2**63-1, 2**53+1, 7], dtype=np.int64), 10003)
    buy = rng.choice([True, False], len(old))
    ts = rng.choice(np.array([-(2**63), 0, 2**63-1], dtype=np.int64), len(old))
    seq = rng.integers(-3, 4, len(old), dtype=np.int64)
    order = np.lexsort((seq, ts, buy, old))
    changed = np.ones(len(order), dtype=bool)
    changed[1:] = np.logical_or.reduce([key[order[1:]] != key[order[:-1]] for key in (old, buy, ts, seq)])
    expected_groups = np.empty(len(old), dtype=np.int64)
    expected_groups[order] = np.cumsum(changed) - 1
    for readonly in (False, True):
        for values in (old, buy, ts, seq):
            values.setflags(write=not readonly)
        representatives, groups = _canonical_action_groups(old, buy, ts, seq)
        np.testing.assert_array_equal(representatives, order[changed])
        np.testing.assert_array_equal(groups, expected_groups)
        representatives,groups=_canonical_action_groups(old,buy,ts,seq,canonical_order=False)
        first={};expected_first=[];expected_codes=[]
        for i,key in enumerate(zip(old,buy,ts,seq)):
            if key not in first:
                first[key]=len(first);expected_first.append(i)
            expected_codes.append(first[key])
        np.testing.assert_array_equal(representatives,expected_first)
        np.testing.assert_array_equal(groups,expected_codes)


@pytest.mark.parametrize("logic", ["best_quote_response_own_bbo", "best_quote_response_opposite_bbo"])
def test_zero_penalty_support_preserves_exhaustive_response_values_and_counts(logic):
    params = replace(PARAMS, lambda42=0., registered_logic=logic)
    artifacts = _fixture(bid_after=100, ask_after=105) if "opposite" in logic else _fixture()
    expected = ExhaustiveBboCollector(artifacts, params, support_only=True)
    observed = BboResponseCollector(artifacts, params, support_only=True)
    for batch in (_pairs(), _pairs(edge_score=[np.nextafter(0., 1.)]),
            _pairs(replacement_order_id=[3], edge_score=[.5], directed_price_change_ticks=[2.])):
        expected.consume(batch)
        observed.consume(batch)
    a, b = observed.finish(), expected.finish()
    np.testing.assert_array_equal(a.best_positive.view(np.uint64), b.best_positive.view(np.uint64))
    for name in ("positive_response_candidates", "penalty_rejected_candidates"):
        assert a.telemetry[name] == b.telemetry[name]


def test_dense_active_groups_use_index_when_other_batch_groups_have_no_events(monkeypatch):
    import algobench.formal_bbo_matching as matching
    monkeypatch.setattr(matching, "_INDEXED_MIN_CANDIDATES", 0)
    pieces = []
    for group in range(256):
        action = 2. + group * .001 if group < 32 else 20. + group * .001
        for replacement in range(4):
            pieces.append(_pairs(replacement_order_id=[100 + replacement],
                cancel_ts=[_ts(action)], replacement_submit_ts=[_ts(action + .01)],
                cancel_seq=[100 + group * 2], replacement_submit_seq=[101 + group * 2]))
    arrays = ScoredPairArrays({name: np.concatenate([part.array(name) for part in pieces])
        for name in pieces[0].columns})
    reference = ExhaustiveBboCollector(_fixture(), PARAMS)
    actual = BboResponseCollector(_fixture(), PARAMS)
    reference.consume(arrays)
    actual.consume(arrays)
    expected, observed = reference.finish(), actual.finish()
    pd.testing.assert_frame_equal(observed.matches, expected.matches, check_exact=True)
    np.testing.assert_array_equal(observed.best_positive, expected.best_positive)
    count = observed.telemetry["traversal_diagnostics"]["indexed_candidates"]
    assert 0 < count < matching._INDEXED_MIN_DENSITY * arrays.num_rows
    assert observed.telemetry["positive_response_candidates"] == expected.telemetry["positive_response_candidates"]


def test_source_index_reduction_preserves_expanded_edge_winners():
    rng = np.random.default_rng(195)
    collector = BboResponseCollector(_fixture(), PARAMS)
    collector.ts, collector.seq = np.arange(7,dtype=np.int64), np.arange(7,dtype=np.int64)*3
    prepared = dict(positions=np.arange(30,dtype=np.int64)*2, buy=rng.choice([True,False],30),
        old_id=rng.integers(0,5,60), new_id=rng.integers(50,60,60),
        action_ts=rng.integers(10,20,30), action_seq=rng.integers(30,60,30),
        new_ts=rng.integers(10,20,30), new_seq=rng.integers(30,60,30))
    event, original = rng.integers(0,7,5000), rng.integers(0,30,5000)
    score = rng.choice([np.nextafter(0.,1.),.1,.5,1.],5000)
    source = prepared["positions"][original]
    expanded = pd.DataFrame(dict(event_id=event, side=np.where(prepared["buy"][original],"B","S"),
        episode_end_ts=collector.ts[event], episode_end_seq=collector.seq[event],
        action_ts=prepared["action_ts"][original], action_seq=prepared["action_seq"][original],
        cancel_order_id=prepared["old_id"][source], replacement_order_id=prepared["new_id"][source],
        replacement_submit_ts=prepared["new_ts"][original], replacement_submit_seq=prepared["new_seq"][original], edge_score=score))
    pieces = [(event[index],original[index],score[index]) for index in np.array_split(np.arange(5000),17)]
    actual = collector._candidate_frame(prepared,pieces)
    expected = collector._compact(expanded,ordered=False)
    pd.testing.assert_frame_equal(actual,expected,check_exact=True)
    assert not pieces and len(actual)<len(expanded)/10


def test_packed_reduction_handles_empty_and_singleton_inputs():
    from algobench.formal_bbo_matching import _packed_edge_winner_positions
    for size in (0, 1):
        integer = np.zeros(size, dtype=np.int64)
        result = _packed_edge_winner_positions(integer, np.ones(size),
            integer, integer, integer, integer, integer)
        np.testing.assert_array_equal(result, np.arange(size, dtype=np.int64))


def test_dense_edge_reduction_preserves_full_integer_keys_and_first_source_order():
    from algobench.formal_bbo_matching import _packed_edge_winner_positions, _edge_winner_positions
    rng = np.random.default_rng(195)
    for size in (1000, 100001):
        keys = rng.choice(np.array([np.iinfo(np.int64).min, np.iinfo(np.int64).max, -1, 0, 9]), size)
        scores = rng.choice([np.nextafter(0., 1.), .1, np.nextafter(.1, 1.), 1.], size)
        fields = [rng.integers(0, 2, size, dtype=np.int64) for _ in range(5)]
        actual = _packed_edge_winner_positions(keys, scores, *fields)
        expected = _edge_winner_positions(np.zeros(size, dtype=np.int8), keys,
            np.zeros(size, dtype=np.int64), scores, *fields)
        np.testing.assert_array_equal(actual, expected)


def test_source_index_priorities_equal_expanded_sort_with_repeated_and_unused_sources():
    from algobench.formal_bbo_matching import _packed_edge_winner_positions
    rng = np.random.default_rng(195202)
    for size in (0, 1, 10001):
        positions = tuple(rng.integers(0, 19, size, dtype=np.int64) for _ in range(3))
        fields = [rng.integers(0, 4, 43, dtype=np.int64)[::-1] for _ in range(5)]
        scores = rng.choice([.1, np.nextafter(.1, 1.), .5], size)
        keys = rng.integers(0, 71, size, dtype=np.int64)
        expanded = [values[positions[axis]] for values, axis in zip(fields, [0, 0, 1, 1, 2])]
        frame = pd.DataFrame(dict(key=keys, score=-scores,
            **{f"p{i}":values for i,values in enumerate(expanded)}))
        ordered = frame.sort_values(["score", *[f"p{i}" for i in range(5)]], kind="stable")
        winner = ordered.drop_duplicates("key").reset_index().set_index("key")["index"]
        expected = winner.reindex(pd.unique(keys)).to_numpy(dtype=np.int64)
        actual = _packed_edge_winner_positions(keys, scores, *fields, positions=positions)
        np.testing.assert_array_equal(actual, expected)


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


@pytest.mark.parametrize("dense_limit", [1, 256])
@pytest.mark.parametrize("tied", [False, True])
def test_unique_graph_matching_preserves_selected_rows_and_releases_candidates(monkeypatch, dense_limit, tied):
    import algobench.formal_bbo_matching as bbo
    import algobench.formal_structural_calibration as structural
    monkeypatch.setattr(structural, "_DENSE_MATCHING_MAX_NODES", dense_limit)
    rng = np.random.default_rng(725)
    n = 6000
    frame = pd.DataFrame(dict(event_id=rng.integers(0, 200, n), side=rng.choice(["B", "S"], n),
        replacement_order_id=rng.integers(1000, 1200, n), cancel_order_id=rng.integers(0, 400, n),
        episode_end_ts=rng.integers(0, 200, n), episode_end_seq=rng.integers(0, 200, n),
        action_ts=rng.integers(200, 400, n), action_seq=rng.integers(200, 400, n),
        replacement_submit_ts=rng.integers(200, 400, n), replacement_submit_seq=rng.integers(200, 400, n),
        edge_score=rng.choice([.1, .3, .5], n) if tied else rng.uniform(.01, 1., n)))
    collector = BboResponseCollector(_fixture(), PARAMS)
    reference = BboResponseCollector(_fixture(), PARAMS)
    collector._append_edges(collector._compact(frame))
    reference._append_edges(reference._compact(frame))
    before = collector.retained_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(bbo, "_global_positive_matching_pairs", lambda data, **kw:
            structural.global_positive_matching(data, **kw).loc[:, [kw["left"], kw["right"]]])
        expected = reference.finish()
    result = collector.finish()
    pd.testing.assert_frame_equal(result.matches, expected.matches, check_exact=True)
    assert result.telemetry["matching_graph_edges"] > len(result.matches)
    assert collector.retained_bytes() < before / 2
    assert collector.finish() is result
    with pytest.raises(RuntimeError, match="already complete"):
        collector.consume(_pairs())


@pytest.mark.parametrize("block_size", [1, 17, 250000])
@pytest.mark.parametrize("readonly", [False, True])
@pytest.mark.parametrize("method", ["append_ranges", "append_event_ranges", "cached_event_ranges"])
def test_ragged_accumulator_preserves_every_candidate_and_winning_source(block_size, readonly, method):
    from algobench.formal_bbo_matching import BboEdgeAccumulator
    from algobench.formal_structural_calibration import _ragged_window_pairs
    rng = np.random.default_rng(291)
    n = 103
    starts = rng.integers(0, n, 57, dtype=np.int64)
    stops = starts + rng.integers(0, 50, len(starts), dtype=np.int64)
    sources = rng.integers(0, n, 160, dtype=np.int64)
    values = rng.choice(np.array([.1, .5, 1., np.nextafter(.5, 1.)]), len(sources))
    events = rng.integers(0, 17, len(starts), dtype=np.int64)
    kernels = rng.choice(np.array([.1, .5, 1.]), len(starts))
    prepared = dict(positions=rng.permutation(n), buy=rng.integers(0, 2, n).astype(bool),
        new_id=rng.choice(np.array([-(2**63), 2**63-1, 7, 23], dtype=np.int64), n),
        old_id=rng.integers(0, 17, n, dtype=np.int64))
    for name in ("action_ts", "action_seq", "new_ts", "new_seq"):
        prepared[name] = rng.integers(0, 31, n, dtype=np.int64)
    for name in ("new_id", "old_id"):
        prepared[name].setflags(write=not readonly)
    actual, reference = BboEdgeAccumulator(), BboEdgeAccumulator()
    extra = {}
    if method == "cached_event_ranges":
        codes, unique = pd.factorize(prepared["new_id"], sort=False)
        extra["amplitude_encoding"] = (codes[prepared["positions"][sources]] * 2
            + (~prepared["buy"][sources]).astype(np.int64), 2 * len(unique))
        method = "append_event_ranges"
    for _ in range(2):
        getattr(actual, method)(starts, stops, events, kernels, values, sources, prepared, block_size=block_size, **extra)
        for candidate, amplitude in _ragged_window_pairs(starts, stops, max_pairs=31):
            original = sources[amplitude]
            source = prepared["positions"][original]
            reference.append(events[candidate], (~prepared["buy"][original]).astype(np.int64),
                prepared["new_id"][source], kernels[candidate]*values[amplitude],
                prepared["action_ts"][original], prepared["action_seq"][original],
                prepared["old_id"][source], prepared["new_ts"][original], prepared["new_seq"][original])
    assert actual.source_count == reference.source_count == 2*int(np.sum(stops-starts))
    pd.testing.assert_frame_equal(actual.frame(np.arange(17)*7, np.arange(17)*11),
        reference.frame(np.arange(17)*7, np.arange(17)*11), check_exact=True)


@pytest.mark.parametrize("dense_limit", [1, 256])
@pytest.mark.parametrize("tied", [False, True])
def test_numeric_accumulator_matching_matches_complete_sorted_graph(monkeypatch, dense_limit, tied):
    from algobench.formal_bbo_matching import BboEdgeAccumulator
    import algobench.formal_structural_calibration as structural
    monkeypatch.setattr(structural, "_DENSE_MATCHING_MAX_NODES", dense_limit)
    rng = np.random.default_rng(5230)
    n = 6000
    ts, seq = rng.integers(0, 25, (2, 200), dtype=np.int64)
    accumulator = BboEdgeAccumulator()
    accumulator.append(rng.integers(0, 200, n, dtype=np.int64), rng.integers(0, 2, n, dtype=np.int64),
        rng.integers(1000, 1200, n, dtype=np.int64),
        rng.choice([.1, .3, .5], n) if tied else rng.uniform(.01, 1., n),
        *(rng.integers(0, 25, n, dtype=np.int64) for _ in range(5)))
    reference = BboResponseCollector(_fixture(), PARAMS)
    reference._append_edges(reference._compact(accumulator.frame(ts, seq)))
    expected = reference.finish()
    actual = accumulator.match(ts, seq, PARAMS.lambda42)
    pd.testing.assert_frame_equal(actual, expected.matches, check_exact=True)


class ExhaustiveBboCollector(BboResponseCollector):
    """Enumerate every pair/event before response filtering as an independent oracle."""

    def consume(self, arrays):
        if not len(self.ts) or arrays.num_rows == 0:
            return
        prepared = self.inputs.prepare_pairs(arrays, self.params)
        if prepared is None:
            return
        scores, old_id, new_id, positions, submit_seq, submit_ts, terminal_ts, terminal_seq, old_price, is_limit, buy, cancel_ts, new_ts, cancel_seq, new_seq, action_ts, action_seq, directed, aggressive, retreat, starts, stops = (prepared[name] for name in ('scores', 'old_id', 'new_id', 'positions', 'submit_seq', 'submit_ts', 'terminal_ts', 'terminal_seq', 'old_price', 'is_limit', 'buy', 'cancel_ts', 'new_ts', 'cancel_seq', 'new_seq', 'action_ts', 'action_seq', 'directed', 'aggressive', 'retreat', 'starts', 'stops'))
        pieces = []
        for edge, event in _ragged_window_pairs(starts, stops):
            is_own = self.bid_changed[event] == buy[edge]
            passive = np.where(buy[edge], old_price[edge] < self.ask[event], old_price[edge] > self.bid[event])
            eligible = (is_own == self.own) & is_limit[edge] & passive & (old_price[edge] > 0)
            eligible &= (submit_seq[edge] < self.seq[event]) & (self.seq[event] < action_seq[edge])
            eligible &= (submit_ts[edge] < self.ts[event]) & (self.ts[event] <= terminal_ts[edge])
            eligible &= (~np.isfinite(terminal_seq[edge])) | (self.seq[event] <= terminal_seq[edge])
            eligible &= (submit_ts[edge] != np.iinfo(np.int64).min)
            edge, event = edge[eligible], event[eligible]
            sign = np.where(buy[edge], 1, -1)
            chase = sign * self.delta[event] > 0
            profile = np.where(chase, aggressive[edge], retreat[edge])
            wall = (action_ts[edge] - self.ts[event]) / 1e9
            gap = np.maximum(action_seq[edge] - self.seq[event] - 1, 0)
            kernel = np.exp(-.5 * (wall / self.params.theta_wall_seconds) ** self.params.p
                            -.5 * (gap / self.params.theta_events) ** self.params.p)
            response = self.strength[event] * kernel * np.clip(scores[positions[edge]] * profile, 0, 1)
            positive = np.isfinite(response) & (response > 0)
            self.positive_count += int(positive.sum())
            self.rejected_count += int((positive & (response <= self.penalty)).sum())
            np.maximum.at(self.best, ((~buy[edge[positive]]).astype(int), event[positive]), response[positive])
            if self.support_only:
                continue
            keep = positive & (response > self.penalty)
            edge, event, response = edge[keep], event[keep], response[keep]
            if not len(response):
                continue
            src = positions[edge]
            pieces.append(pd.DataFrame({"event_id": event, "side": np.where(buy[edge], "B", "S"),
                "episode_end_ts": self.ts[event], "episode_end_seq": self.seq[event],
                "action_ts": action_ts[edge], "action_seq": action_seq[edge],
                "cancel_order_id": old_id[src], "replacement_order_id": new_id[src],
                "replacement_submit_ts": new_ts[edge], "replacement_submit_seq": new_seq[edge], "edge_score": response}))
        if pieces:
            self._append_edges(self._compact(pd.concat(pieces, ignore_index=True), ordered=False))
        if self._owns_inputs:
            self.inputs.clear_batch()


def test_contiguous_order_ids_have_bounded_hash_probe_work_and_complete_keys():
    from algobench.formal_bbo_matching import BboEdgeAccumulator, _edge_slot
    events = np.repeat(np.arange(200, dtype=np.int64), 1000)
    replacements = np.tile(np.arange(1000, dtype=np.int64), 200)
    n = len(events)
    zero = np.zeros(n, dtype=np.int64)
    accumulator = BboEdgeAccumulator()
    accumulator.append(events, zero, replacements, np.ones(n), zero, zero, zero, zero, zero)
    assert accumulator.count == accumulator.source_count == n
    np.testing.assert_array_equal(accumulator.data[0, :n], events)
    np.testing.assert_array_equal(accumulator.data[2, :n], replacements)
    buckets = np.flatnonzero(accumulator.slots >= 0)
    rows = accumulator.slots[buckets]
    mask = len(accumulator.slots) - 1
    homes = np.fromiter((_edge_slot(events[row], 0, replacements[row], mask) for row in rows),
        dtype=np.int64, count=n)
    displacement = (buckets - homes) & mask
    assert displacement.mean() < 2 and displacement.max() < 128


def test_event_winners_span_candidate_blocks_before_global_insertion():
    from algobench.formal_bbo_matching import BboEdgeAccumulator
    class ObservedAccumulator(BboEdgeAccumulator):
        def __init__(self):
            super().__init__()
            self.global_counts_at_reservation = []
        def _reserve(self, count):
            self.global_counts_at_reservation.append(self.count)
            super()._reserve(count)
    prepared = dict(positions=np.arange(4), buy=np.ones(4, dtype=bool), new_id=np.arange(4),
        old_id=np.arange(4), action_ts=np.arange(4), action_seq=np.arange(4),
        new_ts=np.arange(4), new_seq=np.arange(4))
    accumulator = ObservedAccumulator()
    accumulator.append_event_ranges(np.zeros(31, dtype=np.int64), np.full(31, 4, dtype=np.int64),
        np.zeros(31, dtype=np.int64), np.ones(31), np.ones(4), np.arange(4), prepared,
        block_size=1)
    assert accumulator.source_count == 124 and accumulator.count == 4
    assert accumulator.global_counts_at_reservation == [0] * 124
    assert not accumulator._event_workspace[-1].any()
    np.testing.assert_array_equal(accumulator.data[8, :4], np.arange(4))


@pytest.mark.parametrize('budget',[0,64*1024**2])
def test_shared_action_geometry_keeps_variant_amplitudes_independent(budget):
    from algobench.formal_bbo_matching import BboResponseInputs,BboWindowFeatureCache
    artifacts=_fixture()
    first,second=BboResponseInputs(artifacts),BboResponseInputs(artifacts)
    cache=BboWindowFeatureCache(maximum_bytes=budget)
    cache.bind(first);cache.bind(second)
    batch=object();cache.begin(batch)
    a=first.prepare_zero_penalty_actions(_pairs(),PARAMS)
    b=second.prepare_zero_penalty_actions(_pairs(directed_price_change_ticks=[3.]),PARAMS)
    for name in a[0]:
        np.testing.assert_array_equal(a[0][name],b[0][name])
    assert not np.array_equal(a[1][0][0],b[1][0][0])
    assert cache.projection_hits == int(bool(budget))
    assert cache.projection_peak_bytes<=cache.maximum_projection_bytes
    changed=BboResponseInputs(artifacts)
    cache.bind(changed)
    other=changed.prepare_zero_penalty_actions(_pairs(cancel_ts=[_ts(1.5)]),PARAMS)
    assert cache.projection_hits == int(bool(budget))
    assert not np.array_equal(a[0]['action_ts'],other[0]['action_ts'])
    third=BboResponseInputs(SimpleNamespace(**{**vars(artifacts),'lifecycle':artifacts.lifecycle.copy()}))
    cache.bind(third)
    third.prepare_zero_penalty_actions(_pairs(),PARAMS)
    assert cache.projection_hits == int(bool(budget))
    cache.begin(object())
    assert cache.action_projection is None


def test_shared_action_projection_keeps_group_order_modes_distinct():
    from algobench.formal_bbo_matching import BboResponseInputs,BboWindowFeatureCache
    artifacts=_fixture();cache=BboWindowFeatureCache(maximum_bytes=64*1024**2)
    first,second=BboResponseInputs(artifacts),BboResponseInputs(artifacts)
    cache.bind(first);cache.bind(second)
    batch=_pairs(edge_score=[.9,.5],cancel_order_id=[3,1],replacement_order_id=[2,2],side=['B','B'],
        cancel_ts=[_ts(2),_ts(2)],replacement_submit_ts=[_ts(2.01),_ts(2.01)],cancel_seq=[30,30],
        replacement_submit_seq=[31,31],directed_price_change_ticks=[1.,1.],
        cancel_remaining_before=[100.,100.],replacement_submit_qty=[100.,100.])
    canonical=first.prepare_zero_penalty_actions(batch,PARAMS)
    stable=second.prepare_zero_penalty_actions(batch,PARAMS,canonical_order=False)
    np.testing.assert_array_equal(canonical[0]['old_id'],[1,3])
    np.testing.assert_array_equal(stable[0]['old_id'],[3,1])
    assert cache.projection_hits==0
