"""恢复沿用验收过的科学输入，并保留已完成日期的计时证据。"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from _grouped_calibration_execution import require_execution_checkout
from run_grouped_calibration_precheck_l2 import execute_days
from continue_grouped_calibration_precheck import Controller, GATES


def saved_day(root, day):
    folder = root / "l2/completed_dates"
    folder.mkdir(parents=True, exist_ok=True)
    receipt = dict(status="complete", date=day, revision="a" * 40, config_hash="config",
                   candidate_retention_policy="none", archive_retained=False)
    for name in ("summary", "date_median"):
        artifact = root / (day + name + ".parquet")
        artifact.write_bytes((day + name).encode())
        receipt[name + "_path"] = str(artifact)
        receipt[name + "_sha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest()
    path = folder / ("date=" + day + ".json")
    path.write_text(json.dumps(receipt), encoding="utf-8")
    return {"date": day, "business_call_wall_seconds": 123.0,
            "receipt_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


@pytest.fixture
def completed(tmp_path):
    (tmp_path / "performance").mkdir()
    row = saved_day(tmp_path, "2024-01-02")
    value = {"revision": "a" * 40, "runtime": {"parser_threads": 8}, "days": [row]}
    (tmp_path / "performance/l2_stage.json").write_text(json.dumps(value), encoding="utf-8")
    return tmp_path, row


def test_resume_preserves_completed_timing_and_calls_only_missing_dates(completed):
    root, row = completed
    calls = []

    def call(day):
        calls.append(day)
        saved_day(root, day)
        (root / "l2/progress.json").write_text(json.dumps({
            "end_to_end_wall_seconds": 5, "stage_wall_seconds": {},
            "stage_cpu_seconds": {}, "workload": {}}), encoding="utf-8")

    result = execute_days(["2024-01-02", "2024-01-03"], call, root, "a" * 40,
                          {"parser_threads": 8}, resume=True, config_hash="config")
    assert calls == ["2024-01-03"]
    assert result["days"][0] == row
    assert json.loads((root / "progress.json").read_text())["completed_date_count"] == 2


@pytest.mark.parametrize("corruption", ["receipt", "artifact", "configuration", "duplicate_timing"])
def test_resume_rejects_invalid_saved_evidence_before_computing(completed, corruption):
    root, row = completed
    if corruption == "receipt":
        path = root / "l2/completed_dates/date=2024-01-02.json"
        path.write_bytes(path.read_bytes() + b" ")
    elif corruption == "artifact":
        (root / "2024-01-02summary.parquet").write_bytes(b"changed")
    elif corruption == "configuration":
        path = root / "l2/completed_dates/date=2024-01-02.json"
        value = json.loads(path.read_text())
        value["config_hash"] = "different"
        path.write_text(json.dumps(value), encoding="utf-8")
    else:
        path = root / "performance/l2_stage.json"
        value = json.loads(path.read_text())
        value["days"].append(row)
        path.write_text(json.dumps(value), encoding="utf-8")
    with pytest.raises(ValueError):
        execute_days(["2024-01-02", "2024-01-03"], lambda day: pytest.fail("calculation started"),
                     root, "a" * 40, {"parser_threads": 8}, resume=True, config_hash="config")


def test_execution_checkout_accepts_only_identical_scientific_sources(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-b", "main")
    git("config", "user.name", "Resume Test")
    git("config", "user.email", "resume@example.invalid")
    (tmp_path / "science.py").write_text("value = 1\n", encoding="utf-8")
    git("add", "science.py")
    git("commit", "-m", "scientific source")
    accepted = git("rev-parse", "HEAD")
    (tmp_path / "execution.py").write_text("resume = True\n", encoding="utf-8")
    git("add", "execution.py")
    git("commit", "-m", "execution wrapper")
    execution = git("rev-parse", "HEAD")
    proof = require_execution_checkout(tmp_path, accepted, execution, paths=("science.py",))
    assert proof["scientific_revision"] == accepted and proof["checkout_revision"] == execution
    with pytest.raises(ValueError, match="revision"):
        require_execution_checkout(tmp_path, accepted, paths=("science.py",))
    (tmp_path / "science.py").write_text("value = 2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="clean"):
        require_execution_checkout(tmp_path, accepted, execution, paths=("science.py",))
    git("add", "science.py")
    git("commit", "-m", "changed scientific source")
    with pytest.raises(ValueError, match="scientific source changed"):
        require_execution_checkout(tmp_path, accepted, git("rev-parse", "HEAD"), paths=("science.py",))


def test_serial_controller_does_not_fetch_after_l2_guard_failure():
    controller = Controller.__new__(Controller)
    controller.args = SimpleNamespace(revision="a" * 40, state=ROOT / ".artifacts/test-state.json",
                                      l2_pid=1, l2_guard="resumed-guard.json")
    controller.checkout_revision = "b" * 40
    controller.remote_prefix = ""
    controller.read_json = lambda name: ({"revision": "a" * 40, "selected_dates": list(range(601)),
                                          "runtime": {"PYTHONPYCACHEPREFIX": "/tmp/test"}}
                                         if name == "run_manifest.json" else
                                         {"revision": "a" * 40, "timing_decision": "researcher_authorized",
                                          **{name: True for name in GATES}})
    controller.python = lambda code: "{}"
    controller.record = lambda *args, **kwargs: None

    def failed_guard(*args):
        raise ValueError("L2 guard failed")

    controller.wait_guard = failed_guard
    controller.fetch_rq = lambda dates: pytest.fail("Ricequant started before L2 acceptance")
    with pytest.raises(ValueError, match="L2 guard failed"):
        controller.run()
