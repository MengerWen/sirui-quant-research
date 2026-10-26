from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_production_audit import aggressive_censoring_counts, sum_censoring_counts
from algobench.formal_pair_reducers import PairReducerSink, PairReductionPlan
from algobench.formal_pairing import PairCandidateBatchView


def test_gap_counts_cover_all_candidates_before_scoring_and_mark_unavailable_history():
    sink = PairReducerSink(PairReductionPlan(()))
    assert sink.telemetry_details()["special_positive_gap_edges"] == 0
    view = PairCandidateBatchView.from_arrays({
        "price_gate_lane": np.array(["special_or_marketable"] * 4 + ["ordinary"]),
        "special_marketability_tick_gap": np.array([2., 0., -1., np.nan, 9.]),
    }, metadata={})
    sink.consume_view(view)
    sink.consume_view(view)
    result = sink.telemetry_details()
    assert result["special_positive_gap_edges"] == 2
    assert result["special_gap_audited_rows"] == result["accepted_pair_rows"] == 10
    sink.consume_view(PairCandidateBatchView.from_arrays({"legacy": np.array([1])}, metadata={}))
    assert sink.telemetry_details()["special_positive_gap_edges"] is None


def test_censoring_counts_keep_unmasked_scores_and_quality_population():
    context = SimpleNamespace(order_id=np.array([2**53+1, 2**53+2, 3, 4, 5]),
        lifecycle_quality_mask=np.array([True, True, False, True, True]),
        count_base_mask=np.array([True, True, True, False, True]))
    scores = np.array([.6, .4, 10., 10., np.nan])
    observed = np.array([True, False, False, False, False])
    result = aggressive_censoring_counts(context, context.order_id[:4], scores, observed)
    assert result == dict(nodes=4, censored_nodes=3, positive_count_numerator=1.,
        censored_positive_count_numerator=.4)
    assert scores[1] == .4
    with pytest.raises(ValueError, match="outside"):
        aggressive_censoring_counts(context, [99], scores, observed)
    with pytest.raises(ValueError, match="duplicate"):
        aggressive_censoring_counts(context, [3, 3], scores, observed)


def test_monthly_gate_pools_counts_instead_of_averaging_stock_fractions():
    first = dict(nodes=1, censored_nodes=1, positive_count_numerator=.5,
        censored_positive_count_numerator=.5)
    second = dict(nodes=99, censored_nodes=0, positive_count_numerator=9.5,
        censored_positive_count_numerator=.5)
    result = sum_censoring_counts([first, second])
    assert result["censored_node_fraction"] == .01
    assert result["censored_positive_numerator_fraction"] == .10
    assert result["passed"]
    assert not sum_censoring_counts([first, {**second, "censored_positive_count_numerator": .501}])["passed"]
    assert sum_censoring_counts([])["passed"]
    with pytest.raises(ValueError, match="incomplete"):
        sum_censoring_counts([{}])
    with pytest.raises(ValueError, match="exceeds"):
        sum_censoring_counts([{**first, "censored_nodes": 2}])
    with pytest.raises(ValueError, match="finite"):
        sum_censoring_counts([{**first, "positive_count_numerator": float('nan')}])


def test_formal_engine_uses_existing_cluster_cache_and_retains_censoring_evidence(monkeypatch):
    from algobench.formal_engine import EngineConfig, FormalFactorEngine, PreregisterCatalog
    from algobench.formal_scorers import build_formal_scorer_registry
    import algobench.formal_scorers as scorers
    from test_formal_engine import _synthetically_calibrated_document, _synthetic_events
    document = deepcopy(_synthetically_calibrated_document())
    document["records"] = [r for r in document["records"] if r["base_logic"] == "aggressive_burst"]
    for row in document["records"]:
        row["specification_id"] = "f26_adjacent_v2"
    built = []
    original = scorers.build_aggressive_clusters
    def build(*args, **kwargs):
        value = original(*args, **kwargs)
        built.append(value)
        return value
    monkeypatch.setattr(scorers, "build_aggressive_clusters", build)
    engine = FormalFactorEngine(catalog=PreregisterCatalog.from_document(document),
        scorer_registry=build_formal_scorer_registry(), config=EngineConfig())
    result = engine.run_stock_day(_synthetic_events())
    evidence = result.proxy_bank_telemetry["aggressive_censoring"]
    assert len(built) == 1
    assert evidence["nodes"] == len(built[0].nodes)
    assert evidence["observation"] == "strict_lt_fixed_3.11_seconds"
    assert evidence["message_axis"] == "S"
    assert evidence["censored_nodes"] <= evidence["nodes"]
    import algobench.formal_production_audit as audit
    monkeypatch.setattr(audit, "aggressive_censoring_counts", lambda *args: {})
    reference = engine.run_stock_day(_synthetic_events())
    pd.testing.assert_frame_equal(result.row, reference.row, check_exact=True)
