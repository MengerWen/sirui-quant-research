from pathlib import Path
import sys
import json
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import build_open5m_cancel_phase_result as result
from test_run_open5m_cancel_phase_panel import make_shard
from run_open5m_cancel_phase_panel import atomic_json, digest, cancel_phase_registry_hash


def fixture_run(root, monkeypatch, wall=59.0):
    shard = root / "panel/days/2026-06-30"
    make_shard(shard)
    scratch = root.parent / "scratch"
    scratch.mkdir(exist_ok=True)
    # Calendar source itself is tested by production inventory validation.
    original = result.validate_dates
    monkeypatch.setattr(result, "validate_dates", lambda dates, benchmark=False, full_history=False: original(dates, benchmark=True) if benchmark else tuple(dates))
    run = dict(status="complete", revision="a"*40, benchmark=True, dates=["2026-06-30"],
               dates_hash=digest(["2026-06-30"]), h1_dates=["2026-06-30"], h1_dates_hash=digest(["2026-06-30"]),
               registry_hash=cancel_phase_registry_hash(), config_hash="b"*64, total_business_wall_seconds=50,
               scratch_root=str(scratch),reused_days=[],workers=14)
    atomic_json(root / "panel/run_manifest.json", run)
    guard = dict(exit_code=0,killed_by_guard=False,scope_empty_after_cleanup=True,
                 resource_usage=dict(wall_seconds=wall), scope=dict(events_delta=dict(oom=0,oom_kill=0)),
                 parent_slice=dict(events_delta=dict(oom=0,oom_kill=0)),watchdog=dict(triggered=False))
    atomic_json(root / "guard_manifest.json", guard)
    return guard


def test_guard_wall_time_is_the_performance_gate(tmp_path, monkeypatch):
    root=tmp_path/"run"
    fixture_run(root,monkeypatch,wall=61)
    observed=result.build_result(root,mode="single_day_benchmark",revision="a"*40)
    assert observed["status"] == "performance_failed" and observed["business_correctness"] == "passed"
    assert observed["h1_executed"] is False


def test_thirty_second_contract_uses_guard_time(tmp_path,monkeypatch):
    root=tmp_path/"run"
    fixture_run(root,monkeypatch,wall=52)
    run=json.loads((root/"panel/run_manifest.json").read_text())
    run["performance_limit_seconds"]=30
    atomic_json(root/"panel/run_manifest.json",run)
    observed=result.build_result(root,mode="single_day_benchmark",revision="a"*40)
    assert observed["status"]=="performance_failed"
    assert observed["performance_limit_seconds"]==30


def test_final_evidence_hashes_cover_completed_files(tmp_path, monkeypatch):
    from finalize_open5m_cancel_phase_run import finalize
    from run_open5m_cancel_phase_panel import file_hash
    root=tmp_path/"run"
    fixture_run(root,monkeypatch)
    (root/"launcher.pid").write_text("999999999")
    (root/"launcher.sh").write_text("#!/bin/bash\n")
    hashes=finalize(root,mode="single_day_benchmark",revision="a"*40)
    for line in hashes.read_text().splitlines():
        expected,relative=line.split("  ",1)
        assert file_hash(root/relative)==expected
    assert not (root/"RUN_SEAL.json").exists()


@pytest.mark.parametrize("fault",["oom","watchdog","scope","revision","orphan"])
def test_fail_closed_evidence(tmp_path,monkeypatch,fault):
    root=tmp_path/"run"
    guard=fixture_run(root,monkeypatch)
    revision="a"*40
    if fault=="oom": guard["scope"]["events_delta"]["oom_kill"]=1
    if fault=="watchdog": guard["watchdog"]["triggered"]=True
    if fault=="scope": guard["scope_empty_after_cleanup"]=False
    if fault=="revision": revision="c"*40
    if fault=="orphan": (tmp_path/"scratch/orphan").write_text("incomplete")
    atomic_json(root/"guard_manifest.json",guard)
    with pytest.raises(ValueError): result.build_result(root,mode="single_day_benchmark",revision=revision)
