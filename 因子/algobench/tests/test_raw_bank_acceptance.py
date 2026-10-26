from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from build_open5m_raw_bank_acceptance import guard_acceptance, panel_invariants


@pytest.mark.parametrize("object_mode", [False, True])
def test_verified_manifest_reuses_parsing_and_rechecks_persistent_bytes(tmp_path, monkeypatch, object_mode):
    import gzip, hashlib, json
    import build_open5m_raw_bank_acceptance as acceptance
    from algobench.paths import formal_panel_telemetry_path
    date = "2025-11-18"
    value = dict(date=date, factor_window_token="win_0930_0935", status="success")
    path = formal_panel_telemetry_path(tmp_path, date, window_token=value["factor_window_token"]).with_suffix(".json.gz")
    payload = gzip.compress(json.dumps(value).encode(), mtime=0)
    path.parent.mkdir(parents=True)
    path.write_bytes(payload)
    record = dict(date=date, manifest_reference=dict(path=str(path),
        sha256=hashlib.sha256(payload).hexdigest(), compression="gzip"))
    calls = []
    class Publisher:
        def readback_sha256(self, target):
            assert target == path
            calls.append(target)
            return hashlib.sha256(payload).hexdigest()
    publisher = Publisher() if object_mode else None
    monkeypatch.setattr(acceptance, "resolve_day_manifest", lambda *a, **k:
        pytest.fail("verified content must not be parsed twice"))
    arguments = dict(compression="gzip", object_publication=publisher, verified_readback=(record, value))
    assert acceptance.factor_diagnostics_identity(tmp_path, date, record, **arguments)[0] is value
    assert calls == ([path] if object_mode else [])
    changed = {**record, "manifest_reference": {**record["manifest_reference"], "sha256": "foreign"}}
    with pytest.raises(ValueError, match="readback reference differs"):
        acceptance.factor_diagnostics_identity(tmp_path, date, changed, **arguments)
    with pytest.raises(ValueError, match="readback reference differs"):
        acceptance.factor_diagnostics_identity(tmp_path, "2025-11-19", record, **arguments)
    payload += b"corrupt"
    path.write_bytes(payload)
    with pytest.raises(ValueError, match="hash differs"):
        acceptance.factor_diagnostics_identity(tmp_path, date, record, **arguments)


@pytest.mark.parametrize("compression", [None, "gzip"])
def test_acceptance_binds_diagnostics_path_hash_and_launch_compression(tmp_path, compression):
    import gzip
    import hashlib
    import json
    from build_open5m_raw_bank_acceptance import factor_diagnostics_identity
    from algobench.paths import formal_panel_telemetry_path
    date = "2026-04-22"
    manifest = dict(date=date, factor_window_token="win_0930_0935", status="success")
    path = formal_panel_telemetry_path(tmp_path, date, window_token=manifest["factor_window_token"])
    payload = json.dumps(manifest).encode()
    if compression:
        path = path.with_suffix(path.suffix + ".gz")
        payload = gzip.compress(payload)
    path.parent.mkdir(parents=True)
    path.write_bytes(payload)
    reference = dict(path=str(path), sha256=hashlib.sha256(payload).hexdigest())
    if compression:
        reference["compression"] = compression
    record = dict(date=date, manifest_reference=reference)
    actual, identity = factor_diagnostics_identity(tmp_path, date, record, compression=compression)
    assert actual == manifest and identity["file_sha256"] == reference["sha256"]
    if not compression:
        assert factor_diagnostics_identity(tmp_path, date, manifest)[0] == manifest
    with pytest.raises(ValueError, match="path or compression"):
        factor_diagnostics_identity(tmp_path, date, record, compression=None if compression else "gzip")
    other = path.with_name("foreign" + path.name)
    other.write_bytes(payload)
    with pytest.raises(ValueError, match="path or compression"):
        factor_diagnostics_identity(tmp_path, date, dict(date=date,
            manifest_reference={**reference, "path":str(other)}), compression=compression)
    path.write_bytes(payload + b"corrupt")
    with pytest.raises(ValueError, match="hash differs"):
        factor_diagnostics_identity(tmp_path, date, record, compression=compression)


@pytest.mark.parametrize("corrupt", [False, True])
def test_object_diagnostics_verify_gzip_identity_without_mount_visibility(tmp_path, corrupt):
    import gzip, hashlib, json
    from build_open5m_raw_bank_acceptance import factor_diagnostics_identity
    from algobench.paths import formal_panel_telemetry_path
    date = "2025-11-18"
    root = tmp_path / "mount/output"
    manifest = dict(date=date, factor_window_token="win_0930_0935", status="success")
    path = formal_panel_telemetry_path(root, date, window_token=manifest["factor_window_token"]).with_suffix(".json.gz")
    payload = gzip.compress(json.dumps(manifest).encode(), mtime=0)
    digest = hashlib.sha256(payload).hexdigest()
    record = dict(date=date, manifest_reference=dict(path=str(path), sha256=digest, compression="gzip"))
    class Publisher:
        def stage_verified(self, remote, local, *, expected_sha256, maximum_bytes):
            assert Path(remote) == path and expected_sha256 == digest
            assert maximum_bytes == 512 * 1024**2
            local.write_bytes(payload + b"corrupt" if corrupt else payload)
    assert not path.exists()
    if corrupt:
        with pytest.raises(ValueError, match="hash differs"):
            factor_diagnostics_identity(root, date, record, compression="gzip", object_publication=Publisher(), staging_root=tmp_path / "hot")
    else:
        actual, identity = factor_diagnostics_identity(root, date, record, compression="gzip", object_publication=Publisher(), staging_root=tmp_path / "hot")
        assert actual == manifest
        assert identity == dict(date=date, path=str(path), file_sha256=digest, compression="gzip")
    assert not path.exists()


def test_old_acceptance_reads_authoritative_control_records_before_contract_checks(tmp_path):
    from build_open5m_raw_bank_acceptance import build
    root = tmp_path / "unseen/output"
    calls = []
    class Publisher:
        def read_json(self, path):
            calls.append(Path(path).name)
            return {"feature_manifest": "result" if Path(path).name == "result.json" else "config"}
    with pytest.raises(ValueError, match="feature manifest differs"):
        build(root, object_publication=Publisher(), audit_staging_root=tmp_path / "hot")
    assert calls == ["result.json", "effective_config.json"]
    assert not root.exists()


@pytest.mark.parametrize("version", [1, 3])
def test_corrected344_acceptance_resolves_frozen_registry_before_panel_readback(tmp_path, monkeypatch, version):
    import json
    import build_open5m_raw_bank_acceptance as acceptance
    from algobench.formal_corrected344_manifest import DEFAULT_SCOPE, CURRENT_METHOD_SCOPE, load_corrected344_manifest
    from algobench.formal_model328_manifest import source_columns
    from algobench.formal_raw_bank_startup import file_identity
    from algobench import formal_factor_resources
    scope_path = DEFAULT_SCOPE if version == 1 else CURRENT_METHOD_SCOPE
    scope = load_corrected344_manifest(scope_path)
    columns = list(source_columns(scope, "old"))
    day = "2026-03-19"
    feature = dict(**file_identity(scope_path), content_sha256=scope["content_sha256"])
    panel = tmp_path / "panel.parquet"
    panel.write_bytes(b"readback fixture")
    result = dict(feature_manifest=feature, dates=[day], passed=True, business_revision="producer",
        wall_seconds=1., complete_manifest_path="unused", factor_manifests=[dict(date=day)],
        output_files=[dict(path=str(panel), sha256=file_identity(panel)["file_sha256"])])
    config = dict(feature_manifest=feature, selected_dates=dict(dates=[day]),
        registry=dict(formal_column_count=272, diagnostic_column_count=0, formal_columns=columns, diagnostic_columns=[]))
    for name, value in (("result.json", result), ("effective_config.json", config)):
        (tmp_path / name).write_text(json.dumps(value), encoding="utf-8")
    monkeypatch.setattr(formal_factor_resources, "validate_scope_resources", lambda *a: dict(memory_peak_bytes=1))
    class PanelReached(Exception):
        pass
    def read(path):
        assert path == panel
        raise PanelReached
    monkeypatch.setattr(acceptance.pq, "read_table", read)
    with pytest.raises(PanelReached):
        acceptance.build(tmp_path, active_scope_resources={})


def test_raw_run_resume_uses_authoritative_object_identity(tmp_path):
    from run_open5m_raw_bank import bind_run_identity
    identity = dict(runtime_content_sha256="fixed", dates=["2025-11-18"])
    class Publisher:
        def read_json(self, path, *, optional):
            assert optional and Path(path).name == "run_identity.json"
            return identity
    publication = dict(object_publication=Publisher(), staging_root=tmp_path / "hot")
    bind_run_identity(tmp_path / "unseen", identity, resume=True, publication=publication)
    with pytest.raises(ValueError, match="identity differs"):
        bind_run_identity(tmp_path / "unseen", {**identity, "runtime_content_sha256":"other"}, resume=True, publication=publication)


def sample():
    return (dict(passed=True, business_revision="rev", full_factor_bank_benchmark=True,
                 runner_body_300s_pass=True),
        dict(exit_code=0, sentinel_exit_code=0, git_revision="rev", memory_max="100G", lock_name="heavy_task",
             scope={"events_delta":{"oom":0,"oom_kill":0,"max":0}},
             parent_slice={"events_delta":{"oom":0,"oom_kill":0,"max":0}},
             resource_usage=dict(wall_seconds=299., memory_peak_bytes=10*1024**3)))


def test_process_startup_is_included_in_performance_gate():
    result, guard = sample()
    assert guard_acceptance(result, guard)["performance_passed"]
    profiled = guard_acceptance({**result, "profile_instrumented": True}, guard)
    assert profiled["business_correctness_passed"]
    assert not profiled["performance_passed"]
    guard["resource_usage"]["wall_seconds"] = 301.
    status = guard_acceptance(result, guard)
    assert status["business_correctness_passed"] and not status["performance_passed"]


@pytest.mark.parametrize("field,value", [("labels_built",True), ("diagnostic_stock","000001"),
    ("f40_reuse_roots",["source"]), ("reused_dates",["2024-01-02"]), ("runner_body_300s_pass",False)])
def test_only_complete_cold_factor_business_can_pass(field, value):
    result, guard = sample()
    result[field] = value
    assert not guard_acceptance(result, guard)["performance_passed"]


def test_failed_guard_or_missing_peak_cannot_pass_correctness():
    result, guard = sample()
    guard["scope"] = {"events_delta": {"oom_kill":1}}
    assert not guard_acceptance(result, guard)["business_correctness_passed"]
    guard.pop("scope")
    guard["resource_usage"].pop("memory_peak_bytes")
    assert not guard_acceptance(result, guard)["business_correctness_passed"]


def test_nested_evidence_remains_ordered_under_common_denominator():
    import pandas as pd
    scores = {"f03_curg_hybrid_c": .6, "f05_fleet_c": .4, "f06_touchfleet_c": .2,
        "f30_longrun_c": .7, "f31_hcrun_c": .3,
        "f04_fastcancel_1s_c": .1, "f04_fastcancel_3s_c": .5}
    frame = pd.DataFrame({f"{name}__side_{side}__den_all_orders__win_0930_0935": [value]
        for name, value in scores.items() for side in ("buy", "sell")})
    assert all(row["checked_stock_days"] == 1 for row in panel_invariants(frame))
    frame["f31_hcrun_c__side_buy__den_all_orders__win_0930_0935"] = .8
    with pytest.raises(ValueError, match="invariant failed"):
        panel_invariants(frame)


def test_panel_scale_bound_requires_matching_order_audit():
    import pandas as pd
    from test_formal_scale_invariants import example
    from algobench.formal_scale_invariants import fast_cancel_scale_invariant
    scores, observed, context = example()
    audit = fast_cancel_scale_invariant(scores, observed, context)
    values = {"code": ["000001"]}
    for side in ("buy", "sell"):
        suffix = f"__side_{side}__den_all_orders__win_0930_0935"
        for name in ("f03_curg_hybrid_c", "f05_fleet_c", "f06_touchfleet_c", "f30_longrun_c", "f31_hcrun_c"):
            values[name + suffix] = [0.]
        values["f04_fastcancel_1s_c" + suffix] = [audit["by_side"][side]["lower_mean"]]
        values["f04_fastcancel_3s_c" + suffix] = [audit["by_side"][side]["upper_mean"]]
    frame = pd.DataFrame(values)
    with pytest.raises(ValueError, match="invariant failed"):
        panel_invariants(frame)
    telemetry = [dict(code="000001", fast_cancel_scale_invariant=audit)]
    assert all(row["violation_count"] == 0 for row in panel_invariants(frame, telemetry))
    audit["by_side"]["buy"]["lower_mean"] = 0
    with pytest.raises(ValueError, match="order-level audit"):
        panel_invariants(frame, telemetry)
