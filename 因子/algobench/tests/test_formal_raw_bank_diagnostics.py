import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

from algobench.formal_raw_bank_diagnostics import condition_groups, diagnostic_tables
from algobench.formal_raw_consensus_audit import maximum_audit
from algobench.formal_f40_stages import candidate_degree_summary


def test_stock_audit_slices_preserve_order_across_interleaved_arrow_chunks():
    import pyarrow as pa
    from algobench.formal_raw_bank_diagnostics import _stock_audit_tables
    first = pa.table(dict(code=["000002", "000002", "000001"],
        order_id=[2**54+1, -2**63, 4], W=[.5, .25, .75]))
    second = pa.table(dict(code=["000001", "000002", "000001"],
        order_id=[2**63-1, 9, 5], W=[.125, .375, .625]))
    table = pa.concat_tables([first, second])
    stocks = dict(_stock_audit_tables(table))
    assert list(stocks) == ["000002", "000001"]
    assert stocks["000002"].to_pydict() == dict(code=["000002"]*3,
        order_id=[2**54+1, -2**63, 9], W=[.5, .25, .375])
    assert stocks["000001"].to_pydict() == dict(code=["000001"]*3,
        order_id=[4, 2**63-1, 5], W=[.75, .125, .625])
    assert list(_stock_audit_tables(table.slice(0, 0))) == []
    with pytest.raises(ValueError, match="null code"):
        list(_stock_audit_tables(pa.table(dict(code=[None], order_id=[1]))))


def test_completed_order_audit_uses_authoritative_object_binding(tmp_path):
    from algobench.formal_raw_bank_diagnostics import validate_order_audit_verification, order_audit_evidence_identity
    from algobench.formal_day_buckets import formal_day_bucket_root
    manifest = dict(date="2025-11-18", factor_window_token="win_0930_0935", stock_proxy_bank_telemetry=[])
    root = tmp_path / "unseen/output"
    path = formal_day_bucket_root(root, manifest["date"], window_token=manifest["factor_window_token"]) / "manifest.json"
    counts = dict.fromkeys(("raw_consensus_orders", "f63_scale_comparison", "response_template_winners", "f40_matching_edges"), 0)
    verification = dict(date=manifest["date"], evidence_sha256=order_audit_evidence_identity(manifest),
        row_counts=counts, manifest=dict(path=str(path), file_sha256="a" * 64))
    calls = []
    class Publisher:
        def read_json(self, target, *, with_sha256=False, optional=False):
            if target.name == "ORDER_AUDIT_RELEASE.json":
                assert optional and not with_sha256
                calls.append("release_record")
                return None
            assert target == path
            assert with_sha256
            calls.append("read_json")
            return dict(metadata=dict(entries={kind: {} for kind in counts})), "a" * 64
    assert validate_order_audit_verification(root, manifest, verification, object_publication=Publisher()) is verification
    assert calls == ["release_record", "read_json"] and not root.exists()
    with pytest.raises(ValueError, match="completed order audit verification differs"):
        validate_order_audit_verification(root, manifest, {**verification, "manifest": {}}, object_publication=Publisher())


def example():
    audit = maximum_audit(np.arange(3), ["a", "b"],
        dict(a=[.5, 0, np.nan], b=[.5, .2, np.nan]),
        dict(a=[True]*3, b=[True]*3), [True]*3,
        dict(buy=[True, False, False], sell=[False, True, True]))
    stock = dict(code="000001", all_order_denominator=3,
        response_template_winners=dict(by_factor_side=[]),
        f63_scale_comparison=dict(reference_spec_hash="old", current_spec_hash="new",
            reference=dict(scale_ticks=1.), current=dict(scale_ticks=2.885),
            by_side=dict(buy=dict(order_count=1), sell=dict(order_count=2))),
        mechanism_consensus_observable_share=2/3,
        window_states=dict(time_weighted_spread_ticks=2.,
            time_weighted_two_sided_topn_depth_shares=1000., coverage_by_state={"z1": True}),
        order_contexts=dict(coverage_by_context={"x1": 2/3}),
        mechanism_audit=dict(directional_maxima={"all": audit}),
        f40_matching=[dict(positive_candidate_degree_by_side=[dict(side="B",
            **candidate_degree_summary([2, 0], [1, 1, 0]))])],
        response_templates=[dict(candidate_count={"r1": 5}, nonzero_order_count={"r1": 2},
            event_count=4, action_count=3)])
    from algobench.formal_window_state_comparison import STATE_COMPARISON_PROTOCOL
    from algobench.formal_window_states_v2 import WINDOW_STATE_IDS_V2
    from algobench.formal_contexts import WINDOW_STATE_IDS
    from algobench.formal_exactness import identities_sha256
    tokens = {name.partition("_")[0] for name in WINDOW_STATE_IDS_V2}
    evidence = dict(protocol=STATE_COMPARISON_PROTOCOL, attention=dict(buy=.2, sell=.3), states=[
        dict(version=version, state_id=name, token=name.partition("_")[0], value=.5, observed=True)
        for version, names in (("reference", WINDOW_STATE_IDS), ("current", WINDOW_STATE_IDS_V2))
        for name in names if name.partition("_")[0] in tokens])
    stock["window_state_comparison"] = dict(**evidence, content_sha256=identities_sha256(evidence))
    from algobench.formal_purpose_version_comparison import empty_purpose_version_evidence
    stock["purposes"] = dict(version_comparison=empty_purpose_version_evidence())
    from algobench.formal_context_version_comparison import CONTEXT_COMPARISON_PROTOCOL, CONTEXT_COMPARISON_TOKENS
    evidence = dict(protocol=CONTEXT_COMPARISON_PROTOCOL, registry_hash="fixture", values=[
        dict(version=version, token=token, context_id=token+"_fixture", side=side, value=.1,
            public_orders=3, side_orders=count, context_observed_orders=count, joint_observed_orders=count)
        for version in ("reference","current") for token in CONTEXT_COMPARISON_TOKENS
        for side,count in (("buy",1),("sell",2))])
    stock["context_version_comparison"] = dict(**evidence, content_sha256=identities_sha256(evidence))
    from algobench.formal_f40_streaming import candidate_margin_arrays, candidate_margin_summary, _top_two_edges
    margins = candidate_margin_arrays(2, 3)
    _top_two_edges(np.array([0, 0]), np.array([0, 1]), np.array([.9, .8]), *margins)
    stock["f40_matching"][0].update(matched_edge_count=1,
        positive_candidate_margin_by_side=[dict(side="B", matched_edges=1, **candidate_margin_summary(margins))])
    from algobench.formal_response_audit import response_action_channel_summary
    actions = pd.DataFrame(dict(side=["B","S","S"], action_kind=["replace"]*3,
        profile_values=[dict(chase=.2, active_priority=.4, retreat=0.)]*3, channel_active=[.4]*3))
    stock["response_templates"][0]["action_channel_audit"] = response_action_channel_summary(actions)
    return dict(date="2026-04-22", expected_codes=["000001", "000002"],
        available_codes=["000001"], stock_proxy_bank_telemetry=[stock])


def test_committed_diagnostics_preserve_missing_stocks_ties_and_graph_nodes():
    tables = diagnostic_tables(example())
    conditions = tables["stock_conditions"].set_index("code")
    assert conditions.loc["000001", "activity_orders_per_second"] == .01
    assert not conditions.loc["000002", "available"]
    assert conditions.loc["000002", "spread_ticks_tercile"] == -1
    assert tables["mechanism_ties"].winner_tie_count.max() == 2
    assert tables["mechanism_winners"].winning_orders.sum() == 2
    degree = tables["candidate_degrees"]
    assert degree.node_count.sum() == 5
    assert (degree.degree * degree.node_count).sum() == 4
    quality = tables["candidate_matching"].set_index("node_axis")
    assert quality.loc["episode", "conflict_nodes"] == 1
    assert quality.loc["replacement_order", "gap_count"] == 0
    assert quality.loc["episode", "matched_nodes"] == 1
    assert tables["missing_evidence"].empty


def test_diagnostic_histograms_reject_lost_orders_or_edges():
    source = example()
    source["stock_proxy_bank_telemetry"][0]["mechanism_audit"]["directional_maxima"]["all"]["by_side"]["buy"]["canonical_winner_counts"]["a"] = 0
    with pytest.raises(ValueError, match="conserve observable orders"):
        diagnostic_tables(source)
    source = example()
    source["stock_proxy_bank_telemetry"][0]["f40_matching"][0]["positive_candidate_degree_by_side"][0]["episode"]["edge_count"] = 99
    with pytest.raises(ValueError, match="conserve nodes and edges"):
        diagnostic_tables(source)


def test_condition_strata_keep_ties_and_label_missingness_out_of_ranks():
    groups = condition_groups([0., 0., 0., 1., 2., np.nan])
    np.testing.assert_array_equal(groups, [1, 1, 1, 2, 2, -1])
    source = example()
    source["stock_proxy_bank_telemetry"][0].pop("f40_matching")
    assert diagnostic_tables(source)["missing_evidence"].evidence.tolist() == ["f40_candidate_degrees"]


def test_diagnostic_publication_resumes_only_verified_daily_evidence(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    from evaluate_open5m_raw_bank import export_diagnostics
    from algobench.formal_raw_bank_startup import file_identity
    source = tmp_path / "source.json"
    source.write_text(json.dumps(example()), encoding="utf-8")
    accepted = dict(dates=["2026-04-22"], factor_manifest_files=[dict(date="2026-04-22", **file_identity(source))])
    root, local = tmp_path / "out", tmp_path / "local"
    local.mkdir()
    first = export_diagnostics(accepted, root, local)
    assert first == dict(date_count=1, stock_count=2, missing_evidence_rows=0)
    assert export_diagnostics(accepted, root, local) == first
    artifact = root / "diagnostics/2026-04-22/candidate_degrees.parquet"
    artifact.write_bytes(b"changed")
    with pytest.raises(ValueError, match="published artifact differs"):
        export_diagnostics(accepted, root, local)
