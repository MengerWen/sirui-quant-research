from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench import formal_scorers as scorers


def projection_inputs(rows=4000):
    rng = np.random.default_rng(315)
    ids = np.arange(2**53 + 1, 2**53 + 102, dtype=np.int64)
    base = pd.Timestamp("2026-03-19 09:30:00").value
    artifacts = SimpleNamespace(pair_stock_context=None, lifecycle=pd.DataFrame(dict(
        order_id=ids, last_cancel_ts=pd.to_datetime(base + np.arange(len(ids)) * 100))))
    frame = pd.DataFrame(dict(cancel_order_id=rng.choice(ids, rows),
        replacement_order_id=rng.choice(ids, rows),
        edge_score=rng.choice(np.array([0., .1, .3, 1., np.nan]), rows),
        cancel_ts=pd.to_datetime(base + rng.integers(0, 1000, rows)),
        response_action_ts=pd.to_datetime(base + rng.integers(0, 1000, rows)),
        cancel_seq=np.arange(rows), sequence_mode="residual", response_source="same"))
    return artifacts, frame


@pytest.mark.parametrize("rows", [0, 1, 4000])
def test_response_array_projection_preserves_all_scores_anchors_and_ties(monkeypatch, rows):
    artifacts, frame = projection_inputs(rows)
    evidence = [((int(row.cancel_order_id), int(row.replacement_order_id)),
        float(row.edge_score), pd.Timestamp(row.response_action_ts), "")
        for row in frame.itertuples(index=False) if not pd.isna(row.edge_score)]
    expected = scorers._evidence_output(artifacts, "response", evidence)
    monkeypatch.setattr(scorers, "_collect_local_best_pair_edges", lambda *a, **k: frame)
    monkeypatch.setattr(scorers, "_build_response_pair_transform", lambda *a, **k: None)
    actual = scorers._score_response_pairs(artifacts, None, name="response", rules=())
    pd.testing.assert_series_equal(actual.scores, expected.scores, check_exact=True)
    pd.testing.assert_series_equal(actual.horizon_anchors, expected.horizon_anchors, check_exact=True)


@pytest.mark.parametrize("score", [np.inf, -np.inf, -.1, 1.01])
def test_native_evidence_rejects_invalid_scores(score):
    artifacts, frame = projection_inputs(1)
    frame["edge_score"] = score
    with pytest.raises(ValueError, match="evidence score"):
        scorers._pair_evidence_output(artifacts, "response", frame, reject_nonfinite=True)


def test_component_projection_keeps_nan_coverage_and_unknown_order_rejection():
    artifacts, frame = projection_inputs()
    evidence = [((int(row.cancel_order_id), int(row.replacement_order_id)),
        float(row.edge_score), pd.Timestamp(row.cancel_ts), "")
        for row in frame.itertuples(index=False) if not pd.isna(row.edge_score)]
    expected = scorers._evidence_output(artifacts, "component", evidence)
    for oid in set(frame.loc[frame.edge_score.isna(), ["cancel_order_id", "replacement_order_id"]].to_numpy().ravel()):
        expected.scores.loc[int(oid)] = np.nan
    actual = scorers._matched_component_output(artifacts, "component", frame)
    pd.testing.assert_series_equal(actual.scores, expected.scores, check_exact=True)
    pd.testing.assert_series_equal(actual.horizon_anchors, expected.horizon_anchors, check_exact=True)
    frame.loc[0, ["cancel_order_id", "edge_score"]] = [1, .5]
    with pytest.raises(KeyError, match="unknown order"):
        scorers._matched_component_output(artifacts, "component", frame)


def test_projection_retains_non_native_types_for_the_general_path():
    _, frame = projection_inputs(1)
    assert scorers._native_pair_evidence(frame, "cancel_ts")
    frame["cancel_order_id"] = frame["cancel_order_id"].astype(object)
    assert not scorers._native_pair_evidence(frame, "cancel_ts")
