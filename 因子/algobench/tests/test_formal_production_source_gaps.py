import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import time

import numpy as np
import pandas as pd
import pytest

from algobench import formal_production_source_gaps as gaps
from algobench.formal_calibration_source_gaps import IDENTITY_FIELDS, load_source_gap_registry, match_source_gap
from algobench.formal_calibration_lineage import REPO
from algobench.formal_cancel_source import CancellationConsumer, finalize_direction_day, validate_direction
from algobench.formal_depth_source import DepthConsumer, finalize_depth_day
from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES
from algobench.formal_model328_manifest import load_feature_manifest, source_columns, content_hash
from algobench import formal_model328_sources as sources
from algobench.formal_factor_resources import SourceFailure
from algobench.replay_options import ReplayOptions
from snapshot.scheduler import CodeDayInput, TaskRecord, DateRecord

sys.path.insert(0, str(REPO / "scripts/tests"))
from test_szse_visible_tables import frames, DAY
from test_formal_calibration_active_groups import corrected_runtime

V7 = ReplayOptions("szse-matching-episodes-v7", True)
CONFIG = REPO / "因子/algobench/configs"


def raw_stock(*, broken, code="000001"):
    raw = frames([(1, 1, "B", 100, 10., "L", "09:29:00"),
                  (2, 2, "S", 100, 10., "L", "09:29:00")],
                 [(3, 999 if broken else 1, 2, 50, 10., "N", "09:30:01")])
    for table in raw:
        table["code"] = code
    return CodeDayInput(date=DAY, code=code, order=raw[0], trade=raw[1], cancel=raw[2])


@pytest.fixture
def registered(tmp_path, monkeypatch):
    from snapshot.events import build_event_stream
    from snapshot.replay.szse import replay_source_identity
    from algobench.event_windows import canonicalize_event_block
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    item = raw_stock(broken=True)
    window = load_formal_evaluation_specs(CONFIG / "formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml").factor_windows["open5m_v1"]
    block = canonicalize_event_block(build_event_stream(item.order, item.trade, item.cancel), window_spec=window)
    entry = dict(date=DAY, code=item.code, source_identity=replay_source_identity(block.frame),
                 rejection_reason="corrected replay has unknown order references", status="registered",
                 evidence=[dict(path="synthetic-proof.json", sha256="e" * 64)])
    path = tmp_path / "source-gaps.json"
    path.write_text(json.dumps(dict(schema_version="open5m-calibration-source-gaps-v1", entries=[entry])), encoding="utf-8")
    registry = load_source_gap_registry(path, hashlib.sha256(path.read_bytes()).hexdigest())
    monkeypatch.setattr(gaps, "_registry", lambda digest: registry if digest == registry["sha256"] else None)
    return item, registry, match_source_gap(registry, **{key: entry[key] for key in IDENTITY_FIELDS})


def test_exact_registered_failure_is_reproduced_from_raw_input(registered):
    item, registry, proof = registered
    assert gaps.registered_input_gap(item, registry, V7) == proof
    changed = raw_stock(broken=True)
    changed.trade.loc[0, "qty"] += 1
    with pytest.raises(ValueError, match="unknown order references"):
        gaps.registered_input_gap(changed, registry, V7)
    with pytest.raises(ValueError, match="no longer reproduces"):
        gaps.registered_input_gap(raw_stock(broken=False), registry, V7)
    assert gaps.registered_input_gap(raw_stock(broken=True, code="000002"), registry, V7) is None


def scheduler_run(payloads):
    return SimpleNamespace(dates=(DateRecord(DAY, "done", len(payloads), .1),), tasks=tuple(
        TaskRecord("test", DAY, code, "done", 3, .01, 0, (), payload=payload)
        for code, payload in payloads.items()))


def test_auxiliary_consumers_keep_gap_nan_and_normal_stock_unchanged(registered, tmp_path):
    pytest.importorskip("numba")
    item, registry, proof = registered
    normal = raw_stock(broken=False, code="000002")
    cancel = CancellationConsumer(replay_options=V7, source_gap_registry=registry)
    regular_cancel = cancel(normal).payload
    reference_cancel = CancellationConsumer(replay_options=V7)(normal).payload
    for side in ("buy", "sell"):
        pd.testing.assert_series_equal(pd.Series(regular_cancel["results"][side][0]),
                                       pd.Series(reference_cancel["results"][side][0]))
    panels, audits, acceptance, _ = finalize_direction_day(DAY, [item.code, normal.code],
        scheduler_run({item.code: cancel(item).payload, normal.code: regular_cancel}))
    for side in panels:
        assert acceptance[side]["registered_source_gaps"] == [proof]
        assert panels[side].iloc[0, 2:].isna().all()
        audit = audits[side]
        assert audit.iloc[0].drop(["date", "code", "availability_reason"]).isna().all()
        audit.to_parquet(tmp_path / (side + ".parquet"), index=False)
        changed = audit.copy()
        changed.loc[0, "eligible_orders"] = 0
        with pytest.raises(ValueError, match="unknown measures"):
            validate_direction(panels[side], changed, DAY, [item.code, normal.code], registered_source_gaps=[proof])
    depth = DepthConsumer(replay_options=V7, source_gap_registry=registry)
    regular_depth = depth(normal).payload
    pd.testing.assert_series_equal(pd.Series(regular_depth[0]), pd.Series(DepthConsumer(replay_options=V7)(normal).payload[0]))
    panel, audit, accepted, _ = finalize_depth_day(DAY, [item.code, normal.code],
        scheduler_run({item.code: depth(item).payload, normal.code: regular_depth}))
    assert accepted["registered_source_gaps"] == [proof]
    assert panel.iloc[0, 2:].isna().all()
    assert audit.iloc[0].drop(["date", "code", "availability_reason"]).isna().all()
    audit.to_parquet(tmp_path / "depth.parquet", index=False)


def actual_proof():
    path = CONFIG / "open5m_calibration_source_gaps_v1.json"
    registry = load_source_gap_registry(path, hashlib.sha256(path.read_bytes()).hexdigest())
    return match_source_gap(registry, **{key: registry["document"]["entries"][0][key] for key in IDENTITY_FIELDS})


@pytest.mark.parametrize("invalid", [None, "zero", "one_missing_proof", "all_missing_proofs", "wrong_identity"])
def test_four_sources_preserve_exact_344_gap_contract(tmp_path, monkeypatch, invalid):
    manifest = load_feature_manifest(CONFIG / "open5m_corrected_344_scope_v3.json")
    proof = actual_proof()
    codes = ["000001", proof["code"]]
    identity = dict(canonical_dates=[DAY], priority_dates=[DAY], stock_keys_sha256={DAY: content_hash(codes)})
    store = ReceiptStore(tmp_path / "output", tmp_path / "hot", identity, manifest)
    from test_formal_model328_sources import resources, scope
    monkeypatch.setattr(sources, "observe_scope_resources", scope)
    instance = sources.ModelSources.__new__(sources.ModelSources)
    instance.identity, instance.manifest, instance.resources = identity, manifest, resources()
    instance.day_clocks = {DAY: time.perf_counter()}
    instance.codes = lambda day: codes
    instance.source_gap_registry = gaps._registry(proof["registry_sha256"])
    expected = {}
    for index, source in enumerate(SOURCES):
        columns = list(source_columns(manifest, source))
        values = np.arange(len(columns)) / 1000. + index / 10.
        expected.update({(source, column): value for column, value in zip(columns, values)})
        panel = pd.DataFrame([dict(date=DAY, code=codes[0], **dict(zip(columns, values))),
                              dict(date=DAY, code=codes[1], **dict.fromkeys(columns, np.nan))])
        if invalid == "zero" and source == "depth":
            panel.loc[1, columns[0]] = 0.
        accepted_proof = dict(proof)
        if invalid == "wrong_identity":
            accepted_proof["source_identity"] = "0" * 64
        accepted = dict(rows=2, columns=len(columns), registered_source_gaps=[accepted_proof])
        if invalid == "all_missing_proofs" or (invalid == "one_missing_proof" and source == "depth"):
            accepted.pop("registered_source_gaps")
        store.accept(sources.publish_source(store, DAY, source, "first", panel, panel[["date", "code"]],
                                             accepted, {}, resources()))
    if invalid:
        with pytest.raises((ValueError, SourceFailure), match="gap"):
            instance.merge(DAY, "first", store)
        return
    receipt = instance.merge(DAY, "first", store)
    store.accept(receipt)
    panel = pd.read_parquet(next(a["path"] for a in receipt["artifacts"] if a["role"] == "panel"))
    assert panel.shape == (2, 346)
    assert panel.iloc[1, 2:].isna().all()
    np.testing.assert_array_equal(panel.iloc[0, 2:].to_numpy(float),
        [expected[(row["source"], row["original_column"])] for row in manifest["features"]])
    audit = json.loads(Path(next(a["path"] for a in receipt["artifacts"] if a["role"] == "audit")).read_text())
    assert audit["registered_source_gaps"] == [proof]
    assert audit["availability_reason"] == gaps.REASON


@pytest.mark.parametrize("change", ["date", "code", "registry_sha256", "source_identity", "rejection_reason"])
def test_real_gap_proof_rejects_changed_identity(change):
    proof = actual_proof()
    proof[change] = "different"
    with pytest.raises(ValueError):
        gaps.validate_gap_proofs([proof], DAY)


def test_old_factor_consumer_emits_all_272_nan_with_verified_gap(registered, corrected_runtime, tmp_path, monkeypatch):
    from algobench.formal import panel
    from algobench.formal_engine import PreregisterCatalog, FormalFactorEngine, EngineConfig
    from algobench.formal_scorers import build_formal_scorer_registry
    from algobench.formal_corrected344_manifest import DEFAULT_SCOPE, OLD_REGISTRY
    from snapshot.events import build_event_stream
    import algobench.data as data
    item, registry, proof = registered
    runtime, window = corrected_runtime
    path = tmp_path / "runtime.json"
    path.write_text(json.dumps(runtime), encoding="utf-8")
    catalog = PreregisterCatalog.from_path(OLD_REGISTRY, frozen_parameters_path=path,
        feature_manifest_path=DEFAULT_SCOPE, window_spec=window)
    catalog._document["production_source_gap_registry"] = registry
    engine = FormalFactorEngine(catalog=catalog, scorer_registry=build_formal_scorer_registry(),
        config=EngineConfig(window_spec=window, phase="score", pair_scoring_mode="stream"))
    monkeypatch.setattr(panel, "_cached_engine", lambda *args, **kwargs: engine)
    monkeypatch.setattr(panel, "load_hist_baseline_bundle", lambda *args, **kwargs: {})
    monkeypatch.setattr(data, "events_from_tables", lambda order, trade, cancel, *args, **kwargs:
        build_event_stream(order, trade, cancel))
    consumer = panel.FormalPanelConsumer(cfg=SimpleNamespace(), output_root=tmp_path / "output",
        phase="score", window_spec=window, replay_options=V7, pair_scoring_mode="stream",
        derived_scratch_root=tmp_path / "scratch", derived_run_id="gap-consumer")
    result = consumer(item).payload
    assert result["registered_source_gap"] == proof
    assert len(engine.formal_columns) == 272
    assert result["row"][list(engine.formal_columns)].isna().all().all()
    assert all(row["status"] == "skipped" and row["reason"] == gaps.REASON for row in result["factor_telemetry"])
    assert not result["proxy_bank_telemetry"]


def test_gap_diagnostics_keep_input_presence_separate_from_unknown_factors():
    from test_formal_raw_bank_diagnostics import example
    from algobench.formal_raw_bank_diagnostics import diagnostic_tables, order_audit_evidence_identity
    document = example()
    document.update(date=DAY, factor_window_token="win_0930_0935", expected_codes=["000001", "302132"],
                    available_codes=["000001", "302132"])
    before = order_audit_evidence_identity(document)
    document["registered_source_gaps"] = [actual_proof()]
    assert order_audit_evidence_identity(document) != before
    conditions = diagnostic_tables(document)["stock_conditions"].set_index("code")
    assert conditions.loc["302132", "availability_reason"] == gaps.REASON
    assert not conditions.loc["302132", "available"]
    assert pd.isna(conditions.loc["302132", "all_order_count"])
    assert conditions.loc["000001", "available"]
    assert conditions.loc["000001", "all_order_count"] == 3
