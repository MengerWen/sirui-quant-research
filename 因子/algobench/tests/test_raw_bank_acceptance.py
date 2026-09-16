from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from build_open5m_raw_bank_acceptance import (
    guard_acceptance, panel_invariants, retained_panel_invariant_telemetry,
)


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


def test_acceptance_reads_compact_retention_without_full_telemetry(tmp_path):
    import hashlib
    import json
    from build_open5m_raw_bank_acceptance import factor_diagnostics_identity

    date = "2024-01-02"
    receipt = {
        "schema_version": "raw-bank-verified-daily-retention-v2",
        "date": date,
        "day_commit": {
            "schema_version": "raw-bank-compact-day-commit-v1",
            "source_manifest_schema_version": "formal-panel-runner-v3",
            "date": date, "factor_window_token": "win_0930_0935",
        },
    }
    path = tmp_path / "retention.json"
    path.write_text(json.dumps(receipt), encoding="utf-8")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    record = {"date": date, "retention_reference": {"path": str(path), "sha256": sha}}
    manifest, identity = factor_diagnostics_identity(tmp_path, date, record, compression="gzip")
    assert manifest == receipt["day_commit"]
    assert identity["artifact"] == "compact_retention_receipt"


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


@pytest.mark.parametrize("limit,peak,headroom", [
    ("110000000000", 109_000_000_000, 1_000_000_000),
    ("123480309760", 122_406_567_936, 1_073_741_824),
])
def test_exact_production_guard_limit_is_accepted_and_enforced(limit, peak, headroom):
    result, guard = sample()
    guard["memory_max"] = limit
    guard["resource_usage"]["memory_peak_bytes"] = peak
    status = guard_acceptance(result, guard)
    assert status["business_correctness_passed"]
    assert status["memory_limit_bytes"] == int(limit)
    assert status["memory_headroom_bytes"] == headroom
    guard["resource_usage"]["memory_peak_bytes"] = int(limit) + 1
    assert not guard_acceptance(result, guard)["business_correctness_passed"]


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


def test_compact_panel_scale_audit_rehydrates_retained_telemetry(tmp_path):
    import hashlib
    import pandas as pd

    retained = tmp_path / "retained" / "content"
    retained.mkdir(parents=True)
    path = retained / "quality_v1__panel_invariant_audit.parquet"
    rows = []
    for side in ("buy", "sell"):
        rows.append({
            "date": "2026-04-22", "code": "000001", "side": side,
            "raw_order_inequality_passed": True,
            "lower_mean": .6, "upper_mean": .5,
            "lower_only_contribution": .1,
        })
    pd.DataFrame(rows).to_parquet(path, index=False)
    name = str(path.relative_to(tmp_path)).replace("\\", "/")
    receipt = {"root": str(tmp_path), "retained_files": {
        name: hashlib.sha256(path.read_bytes()).hexdigest(),
    }}
    telemetry = retained_panel_invariant_telemetry(
        receipt, date="2026-04-22", expected_codes=["000001", "000002"])
    values = {"code": ["000001"]}
    scores = {"f03_curg_hybrid_c": 0., "f05_fleet_c": 0., "f06_touchfleet_c": 0.,
              "f30_longrun_c": 0., "f31_hcrun_c": 0.,
              "f04_fastcancel_1s_c": .6, "f04_fastcancel_3s_c": .5}
    for side in ("buy", "sell"):
        suffix = f"__side_{side}__den_all_orders__win_0930_0935"
        values.update({name + suffix: [value] for name, value in scores.items()})
    assert all(row["violation_count"] == 0
               for row in panel_invariants(pd.DataFrame(values), telemetry))
