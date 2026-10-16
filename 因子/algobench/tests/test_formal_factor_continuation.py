from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from algobench.formal_factor_continuation import validate_continuation, attempt_execution
from algobench.formal_factor_run_schedule import SOURCES
from algobench.formal_model328_manifest import content_hash


@pytest.fixture
def qualification():
    original = dict(schema_version="run", canonical_dates=["2026-04-22"], priority_dates=[],
        scientific_identity={"parameters": "frozen", "registry": "same"},
        model_columns=["factor"], stock_keys_sha256={"2026-04-22": "stocks"},
        performance_policy="record_only", revision="old", business_code={"sha256": "old"},
        resource_configs={"buckets": 64}, input_preflight_content_sha256="old-preflight")
    execution = {**original, "revision": "new", "business_code": {"sha256": "new"},
        "resource_configs": {"buckets": 8}, "input_preflight_content_sha256": "new-preflight"}
    sample = dict(source="model328", date="2026-04-22", date_class="ordinary", columns=["factor"],
        identity=deepcopy(execution), role="optimized", fresh_process=True, complete_business_timing=True,
        profile_instrumented=False, business_correctness_passed=True, resource_passed=True,
        business_wall_seconds=337., source_receipts=dict.fromkeys(SOURCES, "receipt"))
    gate = dict(status="accepted", identity=deepcopy(execution), performance_policy="record_only", sample="sample",
        equivalence=dict(status="accepted", date="2026-04-22", compared_columns=1,
            values_exact=True, nan_positions_exact=True, old_scientific_evidence_sha256="science"))
    return original, execution, gate, sample


def test_qualified_execution_preserves_original_receipt_identity(qualification):
    original, execution, gate, sample = qualification
    before = deepcopy(original)
    assert validate_continuation(original, execution, gate, read_receipt=lambda _: sample) == execution
    assert original == before


@pytest.mark.parametrize("field", ["canonical_dates", "priority_dates", "scientific_identity",
                                   "model_columns", "stock_keys_sha256", "performance_policy", "schema_version"])
def test_continuation_rejects_changed_science_and_coverage(qualification, field):
    original, execution, gate, sample = qualification
    execution[field] = "changed"
    with pytest.raises(ValueError, match="scientific"):
        validate_continuation(original, execution, gate, read_receipt=lambda _: sample)


@pytest.mark.parametrize("fault", ["code", "resources", "nan", "resource_acceptance", "partial_timing"])
def test_continuation_requires_current_exact_complete_qualification(qualification, fault):
    original, execution, gate, sample = qualification
    if fault == "code": gate["identity"]["business_code"] = {"sha256": "other"}
    elif fault == "resources": gate["identity"]["resource_configs"] = {"buckets": 16}
    elif fault == "nan": gate["equivalence"]["nan_positions_exact"] = False
    elif fault == "resource_acceptance": sample["resource_passed"] = False
    else: sample["complete_business_timing"] = False
    with pytest.raises(ValueError):
        validate_continuation(original, execution, gate, read_receipt=lambda _: sample)


@pytest.mark.parametrize("fault", [None, "attempt", "identity", "schema"])
def test_attempt_execution_is_bound_to_immutable_bank_and_attempt(qualification, fault):
    original, execution, gate, sample = qualification
    document = dict(schema_version="szse-model328-continuation-execution-v1", attempt="resume-r03",
        receipt_identity_sha256=content_hash(original), execution_identity=execution, performance_gate=gate)
    if fault == "attempt": document["attempt"] = "another"
    elif fault == "identity": document["receipt_identity_sha256"] = "wrong"
    elif fault == "schema": document["schema_version"] = "unknown"
    store = SimpleNamespace(identity=original, read_json=lambda *a, **k: document)
    if fault:
        with pytest.raises(ValueError): attempt_execution(store, "resume-r03", read_receipt=lambda _: sample)
    else:
        assert attempt_execution(store, "resume-r03", read_receipt=lambda _: sample) == execution


def test_historical_attempt_uses_its_original_execution(qualification):
    original, _, _, _ = qualification
    store = SimpleNamespace(identity=original, read_json=lambda *a, **k: None)
    assert attempt_execution(store, "production-r01", read_receipt=lambda _: None) == original


def test_runner_uses_qualified_resources_without_rewriting_existing_identity(tmp_path, monkeypatch, qualification):
    import run_szse_model328_factor_recompute as runner
    import build_szse_model328_performance_gate as gate_module
    from algobench import formal_model328_sources, formal_factor_performance_contract
    original, execution, gate, sample = qualification
    root = tmp_path / "bank"
    root.mkdir()
    identity_bytes = json.dumps(original).encode()
    (root / "run_identity.json").write_bytes(identity_bytes)
    (root / "source_capabilities.json").write_text("historical-capabilities")
    paths = {}
    for name in ("feature_manifest", "input_preflight", "benchmark_dates", "resource_config", "performance_gate", "continuation_gate"):
        paths[name] = tmp_path / (name + ".json")
        paths[name].write_text(json.dumps(gate if name == "continuation_gate" else {}))
    paths["benchmark_dates"].write_text(json.dumps({"content_sha256": "dates"}))
    args = SimpleNamespace(**paths, output_root=root, hot_root=tmp_path / "hot", scratch_root=tmp_path / "scratch",
        expected_revision="new", attempt="resume-r03", priority_dates_file=paths["benchmark_dates"],
        performance_policy="record_only", resume=True, preflight_only=False, repair_date=[],
        _model_sources=SimpleNamespace(close=lambda: {"samples": 1}))
    manifest = dict(features=[dict(source="old", original_column="original", model_column="factor")], source_counts={"old": 1})
    monkeypatch.setattr(runner.subprocess, "check_output", lambda *a, **k: "new\n")
    monkeypatch.setattr(runner, "load_feature_manifest", lambda *a: manifest)
    monkeypatch.setattr(runner, "load_priority_dates", lambda *a: [])
    monkeypatch.setattr(runner, "build_run_identity", lambda *a: deepcopy(execution))
    monkeypatch.setattr(runner, "native_allocation_environment", lambda **k: {})
    monkeypatch.setattr(runner, "object_publication_settings", lambda *a: None)
    monkeypatch.setattr(formal_factor_performance_contract, "business_code_identity", lambda *a: execution["business_code"])
    monkeypatch.setattr(gate_module, "read_reference", lambda _: sample)
    seen = {}
    def adapters(_args, identity, _manifest):
        seen["execution"] = identity
        return dict.fromkeys(SOURCES, object())
    monkeypatch.setattr(formal_model328_sources, "source_adapters", adapters)
    monkeypatch.setattr(formal_model328_sources, "merge_day", lambda *a: object())
    class Controller:
        def __init__(self, store, **kwargs):
            seen["receipts"] = store.identity
        def run(self, **kwargs):
            return {"complete": True}
    monkeypatch.setattr(runner, "FactorController", Controller)
    assert runner.run(args) == 0
    assert seen == {"execution": execution, "receipts": original}
    assert (root / "run_identity.json").read_bytes() == identity_bytes
    assert (root / "source_capabilities.json").read_text() == "historical-capabilities"
    record = json.loads((root / "attempts/resume-r03/execution_identity.json").read_text())
    assert record["execution_identity"] == execution
    assert record["receipt_identity_sha256"] == content_hash(original)
