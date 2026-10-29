import gzip
import hashlib
import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import retire_completed_trial_payloads as operation
from algobench import formal_trial_retention as policy
from algobench.formal_artifact_retirement import HistoricalArtifactRetiredError


def telemetry_key():
    return (policy.BANK + "speed-sz1-sz7-r03/old256/runs/2026-03-19/a/"
            "panel_win0930_0935/shards/date=2026-03-19.telemetry.json.gz")


def detail_key():
    return (policy.DETAIL_ROOTS[0] + "old256/runs/2026-03-19/a/derived_day_buckets/"
            "formal_derived_day_buckets_v1/win_0930_0935/date=2026-03-19/generations/g1/"
            "response_template_winners/bucket=000.parquet")


def certificate(key, kind):
    return dict(schema=policy.SCHEMA, status="retired", key=key, category=kind,
                plan_sha256="a" * 64, original_sha256="b" * 64, original_bytes=10000)


def test_fixed_scope_protects_best_final_production_and_order_summaries():
    assert policy.category(telemetry_key()) == "telemetry"
    assert policy.category(detail_key()) == "order_details"
    for run in ("speed-lifecycle-constant-r01", "cpp-speed-final-r01", "v6-formal-d-20261029-r04", "new-run"):
        with pytest.raises(ValueError):
            policy.category(telemetry_key().replace("speed-sz1-sz7-r03", run))
    for key in (detail_key().replace("response_template_winners", "order_audit_summary"),
                detail_key().replace("bucket=000.parquet", "../bucket=000.parquet"),
                detail_key().replace("date=2026-03-19", "date=2026-03-20")):
        with pytest.raises(ValueError):
            policy.category(key)


def test_historical_day_reader_uses_bound_summary_and_detects_tampering(tmp_path, monkeypatch):
    monkeypatch.setenv("SIRUI_TRIAL_RETENTION_REGISTRY", str(tmp_path))
    key = telemetry_key()
    raw = gzip.compress(json.dumps(dict(date="2026-03-19", status="success", expected_codes=["000001"])).encode())
    value = certificate(key, "telemetry")
    value.update(storage="ext4", summary_sha256=hashlib.sha256(raw).hexdigest(), summary_bytes=len(raw))
    policy.publish_record(value, payload=raw)
    from algobench.formal.panel import resolve_day_manifest
    from algobench.formal_accepted_detail_retention import matches_identity, current_hash
    path = policy.MOUNT + key
    reference = dict(date="2026-03-19", manifest_reference=dict(path=path, sha256="b" * 64, compression="gzip"))
    assert resolve_day_manifest(reference)["expected_codes"] == ["000001"]
    assert matches_identity(path, "b" * 64, current_hash(path))
    assert not matches_identity(path, "c" * 64, current_hash(path))
    policy.control_path(key).with_suffix(".payload").write_bytes(raw + b"changed")
    with pytest.raises(ValueError):
        resolve_day_manifest(reference)


def test_old_order_reader_reports_retirement_before_io(tmp_path, monkeypatch):
    monkeypatch.setenv("SIRUI_TRIAL_RETENTION_REGISTRY", str(tmp_path))
    key = detail_key()
    root = key.split("/generations/")[0]
    policy.publish_record(dict(schema=policy.SCHEMA, status="retired", category="bucket", key=root,
                               plan_sha256="a" * 64, targets=[dict(key=key, sha256="b" * 64)]))
    from algobench.formal_order_audit_retention import require_order_audits
    with pytest.raises(HistoricalArtifactRetiredError):
        require_order_audits(policy.MOUNT + root)
    policy.require_full_artifact(policy.MOUNT + root + "/manifest.json")


def test_summary_preserves_scientific_aggregates_stock_diagnostics_and_timing():
    value = dict(status="success", date="2026-03-19", factor_window_token="win_0930_0935",
                 output_rows=2, timing_seconds=dict(cpu=42), top_slow_stocks=[dict(code="000001", seconds=9)],
                 stock_day_phase_rows=[dict(code="000001", evidence_status="no_evidence", worker_total=9)],
                 stock_proxy_bank_telemetry=[dict(code="000001", unknown_side_order_count=3,
                     diagnostics=dict(anomaly_count=2), response_template_winners=[1] * 100)],
                 stock_day_exactness_evidence=[dict(code="000001", stock_day_sha256="a" * 64)])
    result = operation.telemetry_summary(value, "b" * 64)
    for name in ("timing_seconds", "output_rows", "top_slow_stocks", "stock_day_phase_rows"):
        assert result[name] == value[name]
    assert "stock_day_phase_rows" not in result["detail_retention"]["retired_fields"]
    row = result["stock_diagnostic_summaries"][0]
    assert row["diagnostics"]["anomaly_count"] == 2 and row["unknown_side_order_count"] == 3
    assert "response_template_winners" not in row
    assert result["stock_day_exactness_identities"][0]["stock_day_sha256"] == "a" * 64
    with pytest.raises(ValueError):
        operation.telemetry_summary({**value, "status": "failed"}, "b" * 64)


def test_assessment_preserves_all_nineteen_order_summaries():
    path = Path(__file__).resolve().parents[2] / "reports/2026-10/2026-10-30-wangly-storage-cleanup-evidence/candidate-assessment.json"
    assessment = json.loads(path.read_bytes())
    targets, retained = operation.selected(assessment)
    assert len(targets) == 516 and len(retained) == 19
    assert sum(row["bytes"] for row in targets) == 22_771_630_423
    assessment["groups"][0]["objects"][0]["bytes"] += 1
    with pytest.raises(ValueError):
        operation.selected(assessment)


def test_order_payload_hashes_must_match_original_component_manifest(monkeypatch):
    key = detail_key()
    root = key.split("/generations/")[0]
    row = dict(target=dict(key=key, bytes=20), sha256="b" * 64, proof=dict(category="order_details"))
    manifest = dict(generation_id="g1", components=[dict(name="response_template_winners__000",
        relative_path="response_template_winners/bucket=000.parquet", byte_size=20)],
        metadata=dict(component_file_sha256={"response_template_winners__000": "b" * 64}))
    monkeypatch.setattr(operation, "small_document", lambda *args: (manifest, {}))
    plan = dict(entries=[row], buckets={root: []})
    assert operation.verify_component_bindings(None, plan) == 1
    manifest["metadata"]["component_file_sha256"]["response_template_winners__000"] = "c" * 64
    with pytest.raises(ValueError, match="manifest"):
        operation.verify_component_bindings(None, plan)
    manifest["generation_id"] = "another-generation"
    with pytest.raises(ValueError, match="generation"):
        operation.verify_component_bindings(None, plan)


def test_deletion_requires_a_durable_matching_retirement_record(tmp_path, monkeypatch):
    monkeypatch.setenv("SIRUI_TRIAL_RETENTION_REGISTRY", str(tmp_path / "registry"))
    key = detail_key()
    row = dict(target=dict(key=key, bytes=20, uid="1007", mode="33152", etag="one"), sha256="b" * 64,
               classification="obsolete", reason="trial complete", proof=dict(category="order_details"))
    plan = dict(schema="wangly-s3-cleanup-v1", bucket="wangly", retention_schema=policy.SCHEMA,
                assessment_sha256=operation.ASSESSMENT_SHA, allowed_prefixes=[policy.DETAIL_ROOTS[0]],
                entries=[row], max_delete_bytes=20, preserved=[], buckets={})
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    monkeypatch.setattr(operation, "EXPECTED_OBJECTS", 1)
    monkeypatch.setattr(operation, "EXPECTED_BYTES", 20)
    monkeypatch.setattr(operation, "register", lambda *args: None)
    monkeypatch.setattr(operation, "verify_readers", lambda *args: {})
    monkeypatch.setattr(operation, "no_references", lambda *args: None)
    class Objects:
        deleted = False
        def account(self):
            return dict(details=dict(versioning=False, versioningSuspended=False))
        def delete(self, identity):
            self.deleted = True
    objects = Objects()
    with pytest.raises(ValueError, match="退役凭证"):
        operation.retire(objects, tmp_path, hashlib.sha256(path.read_bytes()).hexdigest())
    assert not objects.deleted
