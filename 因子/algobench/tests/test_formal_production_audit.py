from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_production_audit import aggressive_censoring_counts, sum_censoring_counts
from algobench.formal_pair_reducers import PairReducerSink, PairReductionPlan
from algobench.formal_pairing import PairCandidateBatchView
from test_formal_calibration_active_groups import corrected_runtime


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


def daily_manifest(day="2026-06-01", *, censored=1, gap_edges=0, market="XSHE"):
    return dict(date=day, expected_codes=["000001", "000002"], available_codes=["000001"],
        no_evidence_codes=["000002"], stock_proxy_bank_telemetry=[dict(code="000001",
            special_positive_gap_edges=gap_edges, aggressive_censoring=dict(nodes=100, censored_nodes=censored,
                positive_count_numerator=100., censored_positive_count_numerator=float(censored),
                specification_id="f26_adjacent_v2", observation="strict_lt_fixed_3.11_seconds",
                message_axis="Q_equity" if market == "XSHG" else "S"))])


def test_daily_audit_preserves_unknown_rows_and_exact_registered_gap():
    from algobench.formal_production_audit import daily_production_audit, validate_daily_audit
    from test_formal_production_source_gaps import actual_proof
    document = daily_manifest("2026-06-30", gap_edges=3)
    document["expected_codes"].append("302132")
    document["available_codes"].append("302132")
    document["registered_source_gaps"] = [actual_proof()]
    record = daily_production_audit(document, market="XSHE")
    assert validate_daily_audit(record) == record
    assert record["special_positive_gap_edges"] == 3
    assert record["censoring"]["censored_node_fraction"] == .01
    assert record["unavailable_stock_days"] == dict(registered_source_gap=1, no_evidence=1)
    for row in record["stocks"][1:]:
        assert row["nodes"] is None and row["special_positive_gap_edges"] is None
    altered = deepcopy(record)
    altered["censoring"]["nodes"] = 101
    from algobench.formal_model328_manifest import content_hash
    altered["content_sha256"] = content_hash({key: value for key, value in altered.items() if key != "content_sha256"})
    with pytest.raises(ValueError, match="counts or content identity"):
        validate_daily_audit(altered)


@pytest.mark.parametrize("change", ["missing_stock", "duplicate_stock", "missing_gap_count", "fractional_gap_count",
                                    "missing_censoring", "wrong_axis", "wrong_observation", "overlap", "duplicate_expected"])
def test_daily_audit_rejects_incomplete_or_changed_measurement(change):
    from algobench.formal_production_audit import daily_production_audit
    document = daily_manifest()
    row = document["stock_proxy_bank_telemetry"][0]
    if change == "missing_stock":document["stock_proxy_bank_telemetry"] = []
    elif change == "duplicate_stock":document["stock_proxy_bank_telemetry"].append(deepcopy(row))
    elif change == "missing_gap_count":row.pop("special_positive_gap_edges")
    elif change == "fractional_gap_count":row["special_positive_gap_edges"] = .5
    elif change == "missing_censoring":row["aggressive_censoring"].pop("nodes")
    elif change == "wrong_axis":row["aggressive_censoring"]["message_axis"] = "Q_equity"
    elif change == "wrong_observation":row["aggressive_censoring"]["observation"] = "event_end"
    elif change == "overlap":document["no_evidence_codes"].append("000001")
    elif change == "duplicate_expected":document["expected_codes"].append("000002")
    with pytest.raises(ValueError):
        daily_production_audit(document, market="XSHE")


def audit_store(tmp_path, monkeypatch, values):
    from algobench.formal_production_audit import daily_production_audit
    from algobench.formal_model328_manifest import load_feature_manifest, source_columns, content_hash
    from algobench.formal_corrected344_manifest import CURRENT_METHOD_SCOPE
    from algobench.formal_factor_run_schedule import ReceiptStore
    from algobench import formal_model328_sources as sources
    from test_formal_model328_sources import resources, scope
    manifest = load_feature_manifest(CURRENT_METHOD_SCOPE)
    days = [row["date"] for row in values]
    codes = ["000001", "000002"]
    identity = dict(canonical_dates=days, priority_dates=[], stock_keys_sha256={day: content_hash(codes) for day in days})
    store = ReceiptStore(tmp_path / "output", tmp_path / "hot", identity, manifest)
    monkeypatch.setattr(sources, "observe_scope_resources", scope)
    columns = source_columns(manifest, "old")
    for document in values:
        day = document["date"]
        panel = pd.DataFrame([dict(date=day, code=code, **dict.fromkeys(columns, .25)) for code in codes])
        accepted = dict(production_audits=[daily_production_audit(document, market="XSHE")])
        store.accept(sources.publish_source(store, day, "old", "first", panel, panel[["date", "code"]], accepted, {}, resources()))
    return store


def test_month_gate_persists_failure_and_resume_rechecks_accepted_daily_sha(tmp_path, monkeypatch):
    from algobench.formal_production_audit import ProductionAuditJournal
    from algobench.formal_factor_resources import SourceFailure
    store = audit_store(tmp_path, monkeypatch, [daily_manifest("2026-06-01", censored=10),
        daily_manifest("2026-06-02", censored=11), daily_manifest("2026-06-03")])
    journal = ProductionAuditJournal(store)
    assert journal.record("2026-06-01")["passed"]
    with pytest.raises(SourceFailure, match="monthly"):
        journal.record("2026-06-02")
    month = store.read_json("production_audits/2026-06.json")
    assert not month["passed"] and month["censoring"]["censored_node_fraction"] == .105
    assert [row["date"] for row in month["days"]] == ["2026-06-01", "2026-06-02"]
    with pytest.raises(ValueError, match="canonical order"):
        journal.record("2026-06-03")
    resumed = ProductionAuditJournal(store)
    assert resumed.record("2026-06-01")["passed"]
    with pytest.raises(SourceFailure):resumed.record("2026-06-02")
    original = store.load("2026-06-01", "old")
    from pathlib import Path
    accepted_path = next(Path(row["path"]) for row in original["artifacts"] if Path(row["path"]).name == "acceptance.json")
    accepted_path.write_bytes(accepted_path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="hash differs"):
        ProductionAuditJournal(store).record("2026-06-01")


def test_month_boundary_keeps_denominators_and_old_scopes_are_unchanged(tmp_path, monkeypatch):
    from algobench.formal_production_audit import ProductionAuditJournal
    store = audit_store(tmp_path, monkeypatch, [daily_manifest("2026-05-29", censored=10),
                                               daily_manifest("2026-06-01", censored=1)])
    journal = ProductionAuditJournal(store)
    with pytest.raises(ValueError, match="canonical order"):journal.record("2026-06-01")
    journal.record("2026-05-29")
    june = journal.record("2026-06-01")
    assert june["censoring"]["censored_nodes"] == 1 and len(june["days"]) == 1
    store.manifest = {}
    assert ProductionAuditJournal(store).record("unused") is None


def test_sse_positive_gap_is_recorded_and_stops_after_durable_month_record(tmp_path, monkeypatch):
    import algobench.formal_production_audit as audit
    record = audit.daily_production_audit(daily_manifest(market="XSHG", gap_edges=1), market="XSHG")
    assert not record["special_gap_passed"] and record["message_axis"] == "Q_equity"
    records = {}
    store = SimpleNamespace(manifest={"content_sha256": next(key for key, value in audit.CURRENT_SCOPES.items() if value == "XSHG")},
        identity=dict(canonical_dates=[record["date"]]), identity_hash="run", write_json=lambda path, value: records.update({str(path): value}))
    monkeypatch.setattr(audit, "read_accepted_day_audit", lambda *args: (record, dict(path="accepted.json", sha256="e" * 64)))
    from algobench.formal_factor_resources import SourceFailure
    with pytest.raises(SourceFailure, match="SSE positive-gap"):
        audit.ProductionAuditJournal(store).record(record["date"])
    assert len(records) == 1 and not next(iter(records.values()))["passed"]


def test_current_raw_engine_supplies_both_daily_measurements(corrected_runtime, tmp_path, monkeypatch):
    pytest.importorskip("numba")
    import hashlib
    import json
    import algobench.formal_scope_runtime as contrast
    from algobench.formal_engine import PreregisterCatalog, FormalFactorEngine, EngineConfig
    from algobench.formal_corrected344_manifest import CURRENT_METHOD_SCOPE, CURRENT_METHOD_REGISTRY
    from algobench.formal_scorers import build_formal_scorer_registry
    from algobench.formal_production_audit import daily_production_audit
    from test_formal_engine import _synthetic_events
    runtime, window = corrected_runtime
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(runtime), encoding="utf-8")
    monkeypatch.setattr(contrast, "Z3_OLD_RUNTIME_SHA", hashlib.sha256(path.read_bytes()).hexdigest())
    catalog = PreregisterCatalog.from_path(CURRENT_METHOD_REGISTRY, frozen_parameters_path=path,
        window_spec=window, feature_manifest_path=CURRENT_METHOD_SCOPE, scope_runtime_contrast=contrast.Z3_CONTRAST)
    engine = FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(window_spec=window, phase="score", pair_scoring_mode="stream", event_replay_mode="fused"))
    events = _synthetic_events()
    events["ts"] = pd.Timestamp(contrast.Z3_DATE) + (events.ts - events.ts.dt.normalize())
    result = engine.run_stock_day(events, code="000001", date=contrast.Z3_DATE)
    telemetry = dict(result.proxy_bank_telemetry)
    assert type(telemetry["special_positive_gap_edges"]) is int
    record = daily_production_audit(dict(date=contrast.Z3_DATE, expected_codes=["000001"],
        available_codes=["000001"], no_evidence_codes=[], stock_proxy_bank_telemetry=[dict(code="000001", **telemetry)]), market="XSHE")
    assert record["observed_stock_days"] == 1
    assert record["stocks"][0]["special_positive_gap_edges"] == result.pair_reduction_telemetry["special_positive_gap_edges"]
