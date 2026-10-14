import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from algobench.formal_response_templates import score_response_factor_bank, _score_response_factor_bank_reference
from algobench.formal_response_audit import RESPONSE_WINNER_SCHEMA, response_winner_summary, verify_response_winners


def test_action_channel_audit_keeps_missing_ties_and_all_prepared_actions():
    from algobench.formal_response_audit import response_action_channel_summary
    from algobench.formal_response_templates import _EncodedResponseActions
    frame = pd.DataFrame(dict(side=["B", "B", "S", "S", "B", "S"],
        action_kind=["replace"]*4+["cancel"]*2,
        profile_values=[dict(chase=.2, active_priority=.7, retreat=0.),
            dict(chase=.5, active_priority=.5, retreat=0.),
            dict(chase=.8, active_priority=.8, retreat=0.),
            dict(chase=np.nan, active_priority=np.nan, retreat=np.nan),
            dict(retreat=.1), dict(retreat=np.nan)],
        channel_active=[.7, .5, .1, .2, np.nan, np.nan],
        channel_shrink=[np.nan]*4+[.1, np.nan]))
    expected = response_action_channel_summary(frame)
    assert expected["action_count"] == 6
    buy = expected["rows"][0]
    assert buy["observed_max_actions"] == 2 and buy["tied_actions"] == 1
    assert buy["chase_winners"] == buy["active_winners"] == 1
    assert expected["rows"][2]["observed_max_actions"] == 1
    for row in expected["rows"]:
        summaries = list(row["channels"].values()) + ([row["gap"]] if "gap" in row else [])
        for summary in summaries:
            histogram = summary["fixed_histogram"]
            assert sum(histogram["counts"]) == summary["count"]
            assert sum(histogram["counts"]) + histogram["missing_count"] == row["action_count"]
            assert histogram["underflow_count"] == histogram["overflow_count"] == 0
    arrays = [np.zeros(len(frame)) for _ in range(17)]
    arrays[3] = frame.side.map({"B":0,"S":1}).to_numpy()
    arrays[6] = frame.action_kind.eq("replace").to_numpy()
    for index, name in ((14,"chase"),(15,"active_priority"),(16,"retreat")):
        arrays[index] = np.array([row.get(name,np.nan) for row in frame.profile_values])
    encoded = _EncodedResponseActions(tuple(arrays), audit_columns={name:frame[name].to_numpy()
        for name in ("channel_active","channel_shrink")})
    assert response_action_channel_summary(encoded) == expected
    frame.loc[3, "profile_values"]["active_priority"] = .2
    with pytest.raises(ValueError, match="complete observability"):
        response_action_channel_summary(frame)


@pytest.mark.parametrize("order_count", [0, 5])
def test_zero_positive_responses_publish_typed_complete_empty_evidence(tmp_path, order_count):
    from algobench.formal_response_audit import gather_response_winners
    from algobench.formal_response_templates import RESPONSE_TEMPLATE_SPECS
    frame = gather_response_winners(None, None, None, None,
        np.zeros((len(RESPONSE_TEMPLATE_SPECS), order_count)))
    summary = response_winner_summary(frame, 1., 10.)
    table = pa.Table.from_pandas(frame.assign(date="2026-04-22", code="000001").loc[:, RESPONSE_WINNER_SCHEMA.names],
        schema=RESPONSE_WINNER_SCHEMA, preserve_index=False)
    path = tmp_path/"empty.parquet"
    pq.write_table(table, path)
    verify_response_winners(pq.read_table(path).to_pandas(), summary)
    assert summary["order_count"] == 0
    assert summary["quantity_gate_unverifiable"] == 0


def example():
    lifecycle = pd.DataFrame(dict(order_id=[10, 20]))
    events = pd.DataFrame(dict(seq=[2], ts_ns=[100_000_000], event_type=["order"],
        predicate_id=["own_bbo_single_side_tick_change_v1"], branch=["aggressive"],
        response_side=["B"], trigger_order_ids=[(99,)],
        prestate=[dict(best_bid_tick_pre=100., best_ask_tick_pre=102., action_side="B", price_tick=101., qty=10.)],
        poststate=[dict(best_bid_tick_pre=101., best_ask_tick_pre=102.)]))
    actions = pd.DataFrame(dict(action_order_id=[20], old_order_id=[10], side=["B"], seq=[3], ts_ns=[200_000_000],
        action_kind=["replace"], profile_values=[dict(chase=.8, active_priority=.7, retreat=0.)], pair_quality=[.9],
        old_submit_seq=[1], old_terminal_seq=[10], old_effective_price=[100.], new_effective_price=[101.],
        new_qty_ahead=[0.], new_is_market=[False], pair_wall_seconds=[.1], pair_event_distance=[1.],
        replacement_quantity=[100.], remaining_quantity=[100.], residual_log_quantity_distance=[0.]))
    evidence, reference = [], []
    kwargs = dict(theta_wall_seconds=1., theta_events=10.)
    score_response_factor_bank(lifecycle, events, actions, evidence_sink=evidence.append, **kwargs)
    _score_response_factor_bank_reference(lifecycle, events, actions, evidence_sink=reference.append, **kwargs)
    pd.testing.assert_frame_equal(evidence[0], reference[0], check_exact=True)
    return evidence[0], response_winner_summary(evidence[0], **kwargs)


def test_response_winners_roundtrip_and_corruption(tmp_path):
    frame, summary = example()
    assert summary["quantity_gate_unverifiable"] == 0
    table = pa.Table.from_pandas(frame.assign(date="2026-04-22", code="000001").loc[:, RESPONSE_WINNER_SCHEMA.names],
        schema=RESPONSE_WINNER_SCHEMA, preserve_index=False)
    path = tmp_path / "winners.parquet"
    pq.write_table(table, path)
    recovered = pq.read_table(path).to_pandas()
    verify_response_winners(recovered, summary)
    recovered.loc[0, "score"] = np.nextafter(recovered.loc[0, "score"], 1.)
    with pytest.raises(ValueError, match="identity"):
        verify_response_winners(recovered, summary)


@pytest.mark.parametrize("empty", [False, True])
def test_stock_response_audit_groups_only_observed_dictionary_specs(empty):
    from algobench.formal_exactness import canonical_table_frame
    from algobench.formal_response_templates import RESPONSE_TEMPLATE_SPECS
    frame, _ = example()
    if empty:
        frame = frame.iloc[:0]
    expected = response_winner_summary(frame, 1., 10.)
    table = pa.Table.from_pandas(frame, preserve_index=False).replace_schema_metadata(None)
    actual_ids = list(dict.fromkeys(frame.factor_id))
    unused = next(spec.factor_id for spec in RESPONSE_TEMPLATE_SPECS if spec.factor_id not in actual_ids)
    dictionary = [unused, *actual_ids]
    codes = pa.array([dictionary.index(value) for value in frame.factor_id], type=pa.int32())
    column = table.column_names.index("factor_id")
    table = table.set_column(column, "factor_id", pa.DictionaryArray.from_arrays(codes, pa.array(dictionary)))
    recovered = canonical_table_frame(table, arrow_strings=True, arrow_int64_lists=True)
    verify_response_winners(recovered, expected)
    assert response_winner_summary(recovered, 1., 10.) == expected


def test_prepared_response_audit_preserves_summary_publication_and_snapshot(tmp_path):
    from algobench.formal_response_audit import prepare_response_winner_audit
    from algobench.formal_derived_fragments import write_raw_bank_audit_fragments, read_derived_fragment
    from algobench.formal_exactness import frame_exactness_identity, identities_sha256
    frame, expected = example()
    frame["trigger_order_ids"] = [value.copy() for value in frame.trigger_order_ids]
    prepared, summary = prepare_response_winner_audit(frame, 1., 10., date="2026-04-22", code="1")
    assert summary == expected
    canonical = prepared.table.to_pandas()
    assert prepared.logical_fingerprint == identities_sha256(frame_exactness_identity(canonical))
    frame.loc[0, "score"] = .99
    frame.at[0, "trigger_order_ids"][0] = 123456
    pd.testing.assert_frame_equal(prepared.table.to_pandas(), canonical, check_exact=True)
    fragments = write_raw_bank_audit_fragments(tmp_path, run_id="prepared", date="2026-04-22", code="000001",
        tables={"response_template_winners": prepared}, metadata={})
    fragment = next(item for item in fragments if item.kind == "response_template_winners")
    recovered = read_derived_fragment(fragment.path).to_pandas()
    verify_response_winners(recovered, summary)
    assert fragment.logical_fingerprint == identities_sha256(frame_exactness_identity(recovered))
    with pytest.raises(ValueError, match="partition"):
        write_raw_bank_audit_fragments(tmp_path, run_id="wrong", date="2026-04-23", code="000001",
            tables={"response_template_winners": prepared}, metadata={})


@pytest.mark.parametrize("encoded", [False, True])
def test_arrow_winners_preserve_persisted_identity_summary_and_source_isolation(monkeypatch, tmp_path, encoded):
    import algobench.formal_response_audit as audit
    from algobench.formal_response_templates import _prepare_response_event_arrays, _EncodedResponseEvents
    from algobench.formal_derived_fragments import write_raw_bank_audit_fragments, read_derived_fragment
    gather = audit.gather_response_winners
    captured = []
    def capture(*args, **kwargs):
        captured.append(args)
        return gather(*args, **kwargs)
    monkeypatch.setattr(audit, "gather_response_winners", capture)
    frame, expected = example()
    lifecycle, events, actions, trace, results = captured[-1]
    if encoded:
        arrays, specs, profiles, sides, _, offsets, triggers, _ = _prepare_response_event_arrays(events)
        events = _EncodedResponseEvents(arrays, specs, profiles, sides, offsets, triggers,
            np.array(["order"], dtype=object), np.array(["aggressive"], dtype=object))
    owned = gather(lifecycle, events, actions, trace, results, as_arrow=True)
    pd.testing.assert_frame_equal(owned.table.to_pandas(), frame, check_exact=True)
    prepared, actual = audit.prepare_response_winner_audit(owned, 1., 10., date="2026-04-22", code="1")
    reference, _ = audit.prepare_response_winner_audit(frame, 1., 10., date="2026-04-22", code="1")
    assert actual == expected
    assert prepared.logical_fingerprint == reference.logical_fingerprint
    pd.testing.assert_frame_equal(prepared.table.to_pandas(), reference.table.to_pandas(), check_exact=True)
    results[:] = 0
    lifecycle.loc[:, "order_id"] = -1
    actions.loc[:, "pair_quality"] = 0
    if encoded:
        events.trigger_values[:] = -1
        events.event_types[:] = "changed"
    pd.testing.assert_frame_equal(owned.table.to_pandas(), frame, check_exact=True)
    fragments = write_raw_bank_audit_fragments(tmp_path, run_id="arrow", date="2026-04-22", code="000001",
        tables={"response_template_winners": prepared}, metadata={})
    fragment = next(item for item in fragments if item.kind == "response_template_winners")
    recovered = read_derived_fragment(fragment.path).to_pandas()
    verify_response_winners(recovered, actual)
    assert fragment.logical_fingerprint == reference.logical_fingerprint


def test_empty_arrow_winners_keep_complete_schema_and_identity():
    from algobench.formal_response_audit import gather_response_winners, prepare_response_winner_audit
    from algobench.formal_response_templates import RESPONSE_TEMPLATE_SPECS
    results = np.zeros((len(RESPONSE_TEMPLATE_SPECS), 4))
    frame = gather_response_winners(None, None, None, None, results)
    owned = gather_response_winners(None, None, None, None, results, as_arrow=True)
    expected, e_summary = prepare_response_winner_audit(frame, 1., 10., date="2026-04-22", code="1")
    actual, a_summary = prepare_response_winner_audit(owned, 1., 10., date="2026-04-22", code="1")
    assert actual.logical_fingerprint == expected.logical_fingerprint
    assert a_summary == e_summary


def test_trigger_event_hash_gather_matches_persisted_arrays_for_repeated_and_long_lists():
    from types import SimpleNamespace
    from algobench.formal_response_audit import _gather_trigger_hashes
    from algobench.formal_exactness import _hashable_series
    payloads = [[], [0], [2**63-1, -2**63], list(range(21)), [99, 2**54+1, 99]]
    offsets = np.r_[0, np.cumsum(list(map(len, payloads)))].astype(np.int32)
    values = np.asarray([item for row in payloads for item in row], dtype=np.int64)
    selected = np.random.default_rng(391).integers(0, len(payloads), 33001, dtype=np.int64)
    events = SimpleNamespace(trigger_offsets=offsets, trigger_values=values)
    actual = _gather_trigger_hashes(events, selected)
    table = pa.table({"trigger_order_ids": pa.ListArray.from_arrays(offsets, values).take(pa.array(selected))})
    canonical = _hashable_series(table.to_pandas().trigger_order_ids)
    np.testing.assert_array_equal(actual, pd.util.hash_array(canonical._values, categorize=True))
    assert not actual.flags.writeable


def test_response_winner_formula_and_causal_gate_are_independent_of_hash():
    frame, summary = example()
    from algobench.formal_exactness import frame_exactness_identity
    frame.loc[0, "event_distance"] = 0
    summary["identity"] = frame_exactness_identity(frame)
    with pytest.raises(ValueError, match="causal"):
        verify_response_winners(frame, summary)


@pytest.mark.parametrize("theta", [.01, .5, 3.11])
def test_columnar_winner_validation_matches_scalar_libm_at_float_boundaries(theta):
    import math
    frame, _ = example()
    rng = np.random.default_rng(1042)
    size = 3000
    values = frame.iloc[np.zeros(size, dtype=int)].reset_index(drop=True)
    values["response_order_id"] = np.arange(size)+100000
    values["old_order_id"] = np.arange(size)+200000
    values["trigger_order_ids"] = [np.array([9999999], dtype=np.int64)]*size
    values["wall_seconds"] = rng.uniform(0, 3.11, size)
    values["event_distance"] = rng.integers(1, 1000, size)
    values["pair_quality"] = rng.uniform(.01, 1, size)
    values["profile_strength"] = rng.uniform(.01, 1, size)
    values["score"] = [min(max(math.sqrt(math.exp(-row.wall_seconds/theta)*math.exp(-row.event_distance/50.))
        *row.pair_quality*row.profile_strength, 0.), 1.) for row in values.itertuples(index=False)]
    values = values.loc[values.score.gt(0)].reset_index(drop=True)
    summary = response_winner_summary(values, theta, 50.)
    verify_response_winners(values, summary)
    corrupted = values.copy()
    triggers = corrupted.trigger_order_ids.tolist()
    triggers[0] = np.array([int(corrupted.at[0, "old_order_id"])])
    corrupted["trigger_order_ids"] = triggers
    with pytest.raises(ValueError, match="triggering"):
        verify_response_winners(corrupted, summary, verify_identity=False)
    corrupted = values.copy()
    corrupted.loc[0, "score"] = np.nextafter(corrupted.loc[0, "score"], 1.)
    with pytest.raises(ValueError, match="exactly"):
        verify_response_winners(corrupted, summary, verify_identity=False)
