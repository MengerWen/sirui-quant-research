import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from algobench.formal_response_templates import score_response_factor_bank, _score_response_factor_bank_reference
from algobench.formal_response_audit import RESPONSE_WINNER_SCHEMA, response_winner_summary, verify_response_winners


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
