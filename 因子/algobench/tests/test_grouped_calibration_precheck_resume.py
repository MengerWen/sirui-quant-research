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


def test_execution_checkout_lists_data_access_changes_but_rejects_science_changes(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    def commit(message, files):
        for name, text in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git("add", "-A")
        git("commit", "-m", message)
        return git("rev-parse", "HEAD")

    git("init", "-b", "main")
    git("config", "user.name", "Resume Test")
    git("config", "user.email", "resume@example.invalid")
    runner = "def build_plan():\n    return 'in-list'\n\n\ndef science():\n    return 1\n"
    paged_runner = runner.replace("'in-list'", "'pages'")
    accepted = commit("accepted", {"src/io_layer/io.py": "SQL = 'IN'\n", "src/core.py": "value = 1\n",
                                   "runner_script.py": runner})
    rules = dict(paths=("src", "runner_script.py"), data_access_files=("src/io_layer/io.py",),
                 data_access_functions={"runner_script.py": ("build_plan",)})
    paged = commit("paged access", {"src/io_layer/io.py": "SQL = 'RANGE'\n", "runner_script.py": paged_runner})
    proof = require_execution_checkout(tmp_path, accepted, paged, **rules)
    assert proof["data_access_changes"] == ["src/io_layer/io.py", "runner_script.py"]
    assert proof["scientific_git_objects"]["src"] == git("rev-parse", accepted + ":src")
    changed = commit("science", {"runner_script.py": paged_runner.replace("return 1", "return 2")})
    with pytest.raises(ValueError, match="scientific source changed: runner_script.py"):
        require_execution_checkout(tmp_path, accepted, changed, **rules)
    core = commit("core", {"runner_script.py": runner, "src/core.py": "value = 2\n"})
    with pytest.raises(ValueError, match="scientific source changed: src/core.py"):
        require_execution_checkout(tmp_path, accepted, core, **rules)
    added = commit("new file", {"src/core.py": "value = 1\n", "src/io_layer/extra.py": "x = 1\n"})
    with pytest.raises(ValueError, match="scientific source changed: src/io_layer/extra.py"):
        require_execution_checkout(tmp_path, accepted, added, **rules)


def test_execution_checkout_accepts_the_paged_calibration_against_the_accepted_revision():
    accepted = "01c7e85b812f94605ccfca32a641f56ad6354008"
    try:
        subprocess.check_output(["git", "cat-file", "-e", accepted + "^{commit}"], cwd=ROOT)
    except subprocess.CalledProcessError:
        pytest.skip("accepted revision is not present in this clone")
    from _grouped_calibration_execution import DATA_ACCESS_FILES, DATA_ACCESS_FUNCTIONS, _tree_without
    execution = "71cf13443"
    for name, functions in DATA_ACCESS_FUNCTIONS.items():
        before = subprocess.check_output(["git", "show", accepted + ":" + name], cwd=ROOT, text=True, encoding="utf-8")
        after = subprocess.check_output(["git", "show", execution + ":" + name], cwd=ROOT, text=True, encoding="utf-8")
        assert _tree_without(before, functions) == _tree_without(after, functions)
    changed = subprocess.check_output(["git", "diff", "--name-only", accepted, execution, "--", "lv2_snapshot_workspace/src"],
                                      cwd=ROOT, text=True, encoding="utf-8").split()
    assert set(changed) <= set(DATA_ACCESS_FILES)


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
