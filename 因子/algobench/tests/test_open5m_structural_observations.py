from copy import deepcopy
import importlib.util
import json
import hashlib
from pathlib import Path

import pytest


def comparator():
    path = Path(__file__).resolve().parents[3]/"scripts/compare_open5m_structural_observations.py"
    spec = importlib.util.spec_from_file_location("structural_observation_comparison", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("changed", [None, "f85", "coverage", "metadata", "enabled"])
def test_disabled_support_canary_checks_all_retained_arrays_counts_and_daily_boards(tmp_path, monkeypatch, changed):
    module = comparator()
    reference, actual = tmp_path/"before", tmp_path/"after"
    reference.mkdir(); actual.mkdir()
    for root in (reference, actual):
        (root/"day_pack.arrow").write_bytes(b"receipt-bound-pack")
    a = {"supports": {("f85.two_sided_best_depth", "stock", "000001"): ("sha", 3, 2)},
        "coverage": {"f85.two_sided_best_depth": {"eligible": 3}}, "date": "2025-04-02",
        "stock_metadata": {"000001": {"board": "MainBoard"}}, "universe_hash": "same",
        "facts": [{"code": "000001"}], "no_evidence_codes": []}
    b = deepcopy(a)
    for name in module.R19_ONLY_SUPPORTS:
        a["supports"][name, "support", "global"] = ("r19", 3, 2)
        a["coverage"][name] = {"eligible": 3}
    if changed == "f85": b["supports"]["f85.two_sided_best_depth", "stock", "000001"] = ("different", 3, 2)
    if changed == "coverage": b["coverage"]["f85.two_sided_best_depth"]["eligible"] = 2
    if changed == "metadata": b["stock_metadata"]["000001"]["board"] = "GEM"
    if changed == "enabled": b["supports"]["lambda_RV.v32", "support", "global"] = ("r19", 3, 2)
    monkeypatch.setattr(module, "observation_identity", lambda root: deepcopy(a if root == reference else b))
    if changed:
        with pytest.raises(ValueError):
            module.compare(reference, actual, r19_only_supports_disabled=True)
    else:
        result = module.compare(reference, actual, r19_only_supports_disabled=True)
        assert result["passed"] and result["support_count"] == 1
        assert result["disabled_r19_only_supports"] == sorted(module.R19_ONLY_SUPPORTS)


@pytest.mark.parametrize("fault", [None, "missing", "conflicting", "date"])
@pytest.mark.parametrize('native', [False, True])
def test_positive_count_trace_covers_every_evidence_stock_and_rejects_conflicts(tmp_path, fault, native, monkeypatch):
    module = comparator()
    root = tmp_path/"daily_supports/date=2025-04-02"
    root.mkdir(parents=True)
    trace = tmp_path/"daily_evidence/date=2025-04-02/scheduler_progress.jsonl"
    trace.parent.mkdir(parents=True)
    records = [{"date": "2025-04-02", "code": code,
        "details": {"phase": "structural_calibration_stock_complete", "bbo_telemetry": {
            name: {"positive_response_candidates": 44_236_042_322} for name in module.BBO_LOGICS}}}
        for code in ("000001", "000002")]
    if fault == "missing": records.pop()
    if fault == "conflicting":
        duplicate = deepcopy(records[0]); duplicate["details"]["bbo_telemetry"][next(iter(module.BBO_LOGICS))]["positive_response_candidates"] = 2
        records.append(duplicate)
    if fault == "date": records[0]["date"] = "2024-12-30"
    trace.write_text("\n".join(json.dumps(row) for row in records)+"\n")
    if native:
        from algobench.artifact_io import ObjectPublication
        raw = trace.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        class Publication:
            def readback_sha256(self, path):
                assert path == trace
                return digest
            def stage_verified(self, path, destination, *, expected_sha256, maximum_bytes):
                assert path == trace and expected_sha256 == digest and maximum_bytes >= len(raw)
                destination.write_bytes(raw)
        monkeypatch.setattr(ObjectPublication, 'for_path', lambda path: Publication() if path == trace else None)
        original = Path.open
        def open_local(path, *args, **kwargs):
            if path == trace:
                raise PermissionError('挂载元数据尚未刷新')
            return original(path, *args, **kwargs)
        monkeypatch.setattr(Path, 'open', open_local)
    identity = {"date": "2025-04-02", "facts": [{"code": code} for code in ("000001", "000002")]}
    if fault:
        with pytest.raises(ValueError): module.lambda42_positive_counts(root, identity)
    else:
        counts, path = module.lambda42_positive_counts(root, identity)
        assert path == trace and len(counts) == 2
        assert counts["000001"][next(iter(module.BBO_LOGICS))] == 44_236_042_322
