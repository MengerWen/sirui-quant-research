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


def test_prepared_response_audit_preserves_summary_publication_and_snapshot(tmp_path):
    from algobench.formal_response_audit import prepare_response_winner_audit
    from algobench.formal_derived_fragments import write_raw_bank_audit_fragments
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
    recovered = pq.ParquetFile(fragment.path).read().to_pandas()
    verify_response_winners(recovered, summary)
    assert fragment.logical_fingerprint == identities_sha256(frame_exactness_identity(recovered))
    with pytest.raises(ValueError, match="partition"):
        write_raw_bank_audit_fragments(tmp_path, run_id="wrong", date="2026-04-23", code="000001",
            tables={"response_template_winners": prepared}, metadata={})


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
