"""只续跑分析需要已验证的实现和完整输入，不能重复启动取数。"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from _grouped_calibration_execution import require_analysis_checkout
from continue_grouped_calibration_precheck import Controller, GATES


@pytest.fixture
def benchmark_repo(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    def commit(message, files):
        for name, value in files.items():
            (tmp_path / name).write_text(value, encoding="utf-8")
        git("add", "-A")
        git("commit", "-m", message)
        return git("rev-parse", "HEAD")

    git("init", "-b", "main")
    git("config", "user.name", "Analysis Test")
    git("config", "user.email", "analysis@example.invalid")
    sources = {"analysis.py": "analysis = 1\n", "core.py": "core = 1\n", "config.yaml": "science: 1\n"}
    accepted = commit("accepted", sources)
    tested = commit("optimized", {"analysis.py": "analysis = 2\n", "checkpoints.py": "schema = 1\n"})
    receipt = dict(status="passed", scientific_revision=accepted, reference_revision=accepted,
                   checkout_revision=tested, dates=["2024-12-30", "2025-04-02"], atol=1e-8,
                   tables=[{"table": str(i)} for i in range(21)], fit_solver="highs",
                   mechanism_solver="highs-ipm", config_sha256=hashlib.sha256(sources["config.yaml"].encode()).hexdigest(),
                   reference_source_sha256={key: hashlib.sha256(sources[name].encode()).hexdigest()
                                            for key, name in [("analysis", "analysis.py"), ("core", "core.py")]})
    rules = dict(implementation=("analysis.py", "core.py", "checkpoints.py"), frozen=("config.yaml",))
    return tmp_path, git, commit, accepted, tested, receipt, rules


def test_analysis_identity_accepts_benchmarked_source_after_controller_only_commit(benchmark_repo):
    root, git, commit, accepted, tested, receipt, rules = benchmark_repo
    current = commit("controller", {"controller.py": "resume = True\n"})
    proof = require_analysis_checkout(root, accepted, current, receipt, **rules)
    assert proof["checkout_revision"] == current
    assert proof["benchmark_checkout_revision"] == tested
    assert proof["mechanism_solver"] == "highs-ipm"


@pytest.mark.parametrize("change", ["implementation", "configuration", "reference_hash", "failed", "tables", "tolerance"])
def test_analysis_identity_rejects_unverified_execution(benchmark_repo, change):
    root, git, commit, accepted, tested, receipt, rules = benchmark_repo
    if change == "implementation":
        commit("changed implementation", {"analysis.py": "analysis = 3\n"})
    elif change == "configuration":
        commit("changed config", {"config.yaml": "science: 2\n"})
    elif change == "reference_hash":
        receipt["reference_source_sha256"]["core"] = "changed"
    elif change == "failed":
        receipt["status"] = "failed"
    elif change == "tables":
        receipt["tables"].pop()
    else:
        receipt["atol"] = 1e-3
    with pytest.raises(ValueError):
        require_analysis_checkout(root, accepted, git("rev-parse", "HEAD"), receipt, **rules)


def successful_guard(revision):
    return dict(exit_code=0, sentinel_exit_code=0, git_revision=revision, memory_max="100G",
                scope={"events_delta": {}}, parent_slice={"events_delta": {}},
                resource_usage={"wall_seconds": 1})


@pytest.fixture
def analysis_controller(tmp_path):
    controller = Controller.__new__(Controller)
    controller.run_root = "/home/wangly/hdd-store/outputs/sirui/published/grouped-calibration-precheck/test"
    controller.checkout_revision = "optimized"
    controller.args = SimpleNamespace(state=tmp_path / "state.json", revision="scientific", start_phase="analysis",
                                      analysis_benchmark="performance/benchmark/RESULT.json",
                                      benchmark_guard="performance/benchmark-guard.json", l2_guard="performance/l2-guard.json",
                                      analysis_stage="analysis-optimized", resume_checkpoints=True)
    controller.state = {}
    dates = [str(i) for i in range(601)]
    guards = {"performance/normal-guard.json": successful_guard("scientific"),
              "performance/extreme-guard.json": successful_guard("scientific"),
              "performance/l2-guard.json": successful_guard("input"),
              "performance/panel-full-guard.json": successful_guard("input"),
              "performance/benchmark-guard.json": successful_guard("benchmark")}
    guards["performance/benchmark-guard.json"]["argv"] = ["scripts/benchmark_grouped_calibration_analysis.py",
                                                            controller.run_root + "/performance/benchmark",
                                                            "--run-root", controller.run_root, "--revision", "scientific",
                                                            "--fit-solver", "highs", "--mechanism-solver", "highs-ipm"]
    receipts = {**guards,
                "run_manifest.json": dict(revision="scientific", checkout_revision="input", selected_dates=dates,
                                          config_sha256="config", stages=[{"stage": "panel-full"}]),
                "performance/benchmark/RESULT.json": dict(checkout_revision="benchmark", config_sha256="config",
                                                          fit_solver="highs", mechanism_solver="highs-ipm"),
                "performance/timing_gate.json": dict(revision="scientific", timing_decision="researcher_authorized",
                                                     **{name: True for name in GATES}),
                "performance/full-l2-acceptance.json": dict(dates=dates, stock_days=1000, mapping=dict.fromkeys(dates, "prior"),
                                                           l2_config_hash="l2"),
                "panel/manifest.json": dict(date_count=601, stock_days=1000, validations={"unique_keys": True}),
                "inputs/rq/rq_fetch_manifest.json": dict(status="complete", date_count=601, model="v2trd", market="cn",
                                                        industry_mapping="sws_2021", seconds=10, initialization_seconds=1,
                                                        dates=[dict(date=d, t1="prior", queries=[
                                                            dict(api=api, date_verified=True, request_date="prior", returned_dates=["prior"])
                                                            for api in ("get_factor_exposure", "get_descriptor_exposure",
                                                                        "get_specific_risk", "get_stock_beta")]) for d in dates]),
                "RESULT.json": dict(status="awaiting_acceptance", revision="scientific", completed_dates=dates,
                                    date_count=601, expected_date_count=601, stock_days=1000, config_sha256="config",
                                    tables=list(range(21)), checks=dict.fromkeys(
                                        ("l2_complete", "timing_gate", "counts_conserved", "rq_dates_verified",
                                         "unique_keys", "forbidden_fields_absent", "required_dates"), True))}
    controller.read_json = lambda path: deepcopy(receipts[path])
    writes, launches = {}, []
    controller.write_json = lambda path, value: writes.update({path: deepcopy(value)})
    controller.record = lambda stage, **value: controller.state.update(stage=stage, **value)
    controller.python = lambda code: json.dumps(dict(fit_solver="highs", mechanism_solver="highs-ipm"))
    controller.fetch_rq = lambda *args: pytest.fail("RQ was started")
    controller.validate_l2 = lambda *args: pytest.fail("L2 was repeated")
    controller.wait_guard = lambda *args: pytest.fail("L2 launcher was polled")

    def launch(stage, command):
        launches.append((stage, command))
        assert "build_grouped_calibration_precheck_panel" not in command
        return successful_guard("optimized")

    controller.launch_guard = launch
    return controller, receipts, writes, launches


def test_analysis_only_reuses_inputs_and_resumes_checkpoints(analysis_controller):
    controller, receipts, writes, launches = analysis_controller
    controller.run()
    assert len(launches) == 1 and launches[0][0] == "analysis-optimized"
    assert "--resume-checkpoints" in launches[0][1]
    assert writes["RESULT.json"]["status"] == "complete"
    assert writes["run_manifest.json"]["input_checkout_revision"] == "input"
    assert writes["run_manifest.json"]["stages"] == [{"stage": "panel-full"}]
    assert controller.state["stage"] == "computation_complete"


@pytest.mark.parametrize("change", ["panel_count", "dates", "historical_guard", "benchmark_guard"])
def test_analysis_only_stops_before_launch_on_inconsistent_inputs(analysis_controller, change):
    controller, receipts, writes, launches = analysis_controller
    if change == "panel_count":
        receipts["panel/manifest.json"]["stock_days"] = 99
    elif change == "dates":
        receipts["performance/full-l2-acceptance.json"]["dates"].pop()
    elif change == "historical_guard":
        receipts["performance/l2-guard.json"]["git_revision"] = "wrong"
    else:
        receipts["performance/benchmark-guard.json"]["exit_code"] = 1
    with pytest.raises(ValueError):
        controller.run()
    assert launches == [] and "RESULT.json" not in writes
