from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "intraday_open5m_single_day_performance_v1.yaml"
)


def _load_script(name: str):
    path = REPO_ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"{name}_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _runner_payload(tmp_path: Path) -> dict[str, object]:
    stage_ids = (
        "data_completeness",
        "quote_tick_audit",
        "panel_readiness",
        "runtime_binding_validation",
        "panel_labels",
        "factor_evaluation",
        "output_validation",
        "interval_report_hash",
    )
    walls = (20.0, 30.0, 25.0, 15.0, 90.0, 40.0, 35.0, 25.0)
    return {
        "schema_version": "open5m-single-day-runner-v1",
        "status": "complete",
        "benchmark_date": "2026-04-01",
        "output_root": str((tmp_path / "fresh-output").resolve()),
        "fresh_output_root": True,
        "notebook_stages": [],
        "immutable_tree_scan_count": 0,
        "total_wall_seconds": sum(walls),
        "peak_rss_bytes": 40 * 1024**3,
        "stages": [
            {
                "stage_id": stage_id,
                "status": "success",
                "wall_seconds": wall,
                "peak_rss_bytes": 40 * 1024**3,
            }
            for stage_id, wall in zip(stage_ids, walls)
        ],
        "canonical_artifacts": {"evaluation_manifest": "a" * 64},
    }


def _write_json(tmp_path: Path, name: str, payload: dict[str, object]) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_performance_contract_freezes_non_notebook_end_to_end_gates():
    module = _load_script("build_open5m_performance_result")
    contract = module.load_performance_contract(CONFIG)

    assert contract.benchmark_date == "2026-04-01"
    assert contract.evaluation_id == "intraday_open5m_vwap0944_0945_v1"
    assert contract.window_token == "win_0930_0935"
    assert contract.total_wall_seconds == 600.0
    assert contract.panel_labels_wall_seconds == 300.0
    assert contract.audit_readiness_wall_seconds == 180.0
    assert contract.evaluation_validation_report_wall_seconds == 180.0
    assert contract.peak_rss_bytes == 70 * 1024**3
    assert "notebook" not in " ".join(contract.required_stage_ids).casefold()


def test_passing_result_requires_correctness_time_memory_and_one_query_per_table(
    tmp_path: Path,
):
    module = _load_script("build_open5m_performance_result")
    runner = _write_json(tmp_path, "runner.json", _runner_payload(tmp_path))
    panel = _write_json(
        tmp_path,
        "panel.json",
        {
            "date": "2026-04-01",
            "factor_window_id": "open5m_v1",
            "factor_window_token": "win_0930_0935",
            "l2_query_count": 3,
            "l2_queries_per_table": {"order": 1, "trade": 1, "cancel": 1},
        },
    )
    validation = _write_json(
        tmp_path,
        "validation.json",
        {"status": "complete", "evaluation_ids": ["intraday_open5m_vwap0944_0945_v1"]},
    )
    report = _write_json(tmp_path, "report.json", {"status": "complete"})

    result = module.build_performance_result(
        contract_path=CONFIG,
        runner_result=runner,
        panel_telemetry=panel,
        validation_result=validation,
        interval_report=report,
    )

    assert result["status"] == "pass"
    assert all(result["gates"].values())

    failed_payload = _runner_payload(tmp_path)
    failed_payload["total_wall_seconds"] = 601.0
    failed_runner = _write_json(tmp_path, "runner-failed.json", failed_payload)
    failed = module.build_performance_result(
        contract_path=CONFIG,
        runner_result=failed_runner,
        panel_telemetry=panel,
        validation_result=validation,
        interval_report=report,
    )
    assert failed["status"] == "fail"
    assert failed["gates"]["total_wall"] is False


def test_runner_plan_rejects_notebook_resume_and_existing_output(tmp_path: Path):
    module = _load_script("run_open5m_single_day_benchmark")
    stages = [
        {"stage_id": stage_id, "argv": ["python", "safe.py"]}
        for stage_id in module.REQUIRED_STAGE_IDS
    ]
    plan = {
        "schema_version": "open5m-single-day-command-plan-v1",
        "benchmark_date": "2026-04-01",
        "stages": stages,
        "canonical_artifacts": {},
        "immutable_tree_scan_count": 0,
    }
    output_root = tmp_path / "output"
    module.validate_command_plan(plan, output_root=output_root)

    plan["stages"][0]["argv"].append("--resume")
    with pytest.raises(ValueError, match="resume"):
        module.validate_command_plan(plan, output_root=output_root)
    plan["stages"][0]["argv"][-1] = "notebook.py"
    with pytest.raises(ValueError, match="Notebook"):
        module.validate_command_plan(plan, output_root=output_root)

    plan["stages"][0]["argv"][-1] = "safe.py"
    output_root.mkdir()
    with pytest.raises(FileExistsError, match="fresh"):
        module.validate_command_plan(plan, output_root=output_root)


def test_command_plan_uses_shell_free_non_notebook_cold_single_day_stages(
    tmp_path: Path,
):
    builder = _load_script("build_open5m_benchmark_command_plan")
    runner = _load_script("run_open5m_single_day_benchmark")
    inputs = {}
    for name in ("run.yaml", "study.yaml", "evaluation.yaml", "registry.yaml"):
        path = tmp_path / name
        path.write_text("status: fixture\n", encoding="utf-8")
        inputs[name] = path
    runtime = tmp_path / "runtime"
    baseline = (
        runtime
        / "hist_baselines"
        / "hist_baseline_v1"
        / "win_0930_0935"
        / "frozen"
    )
    baseline.mkdir(parents=True)
    (runtime / "RUNTIME_BUNDLE.json").write_text("{}\n", encoding="utf-8")
    (baseline / "MANIFEST.json").write_text("{}\n", encoding="utf-8")

    plan = builder.build_plan(
        run_config=inputs["run.yaml"],
        runtime_bundle_root=runtime,
        study_config=inputs["study.yaml"],
        evaluation_config=inputs["evaluation.yaml"],
        registry=inputs["registry.yaml"],
        revision="a" * 40,
        derived_scratch_root=tmp_path / "fresh-scratch",
    )

    runner.validate_command_plan(
        plan,
        output_root=tmp_path / "fresh-output",
    )
    assert tuple(stage["stage_id"] for stage in plan["stages"]) == (
        "data_completeness",
        "quote_tick_audit",
        "panel_readiness",
        "runtime_binding_validation",
        "panel_labels",
        "factor_evaluation",
        "output_validation",
        "interval_report_hash",
    )
    argv = [value for stage in plan["stages"] for value in stage["argv"]]
    lowered = [value.casefold() for value in argv]
    assert "--resume" not in lowered
    assert not any("notebook" in value for value in lowered)
    panel = next(
        stage for stage in plan["stages"] if stage["stage_id"] == "panel_labels"
    )
    materialized_index = panel["argv"].index("--materialized-day-limit")
    assert panel["argv"][materialized_index + 1] == "2"
    compute_index = panel["argv"].index("--compute-workers")
    assert panel["argv"][compute_index + 1] == "16"
    queue_index = panel["argv"].index("--compute-queue-depth")
    assert panel["argv"][queue_index + 1] == "32"
    parser_index = panel["argv"].index("--parser-threads")
    assert panel["argv"][parser_index + 1] == "4"
    evaluation = next(
        stage for stage in plan["stages"] if stage["stage_id"] == "factor_evaluation"
    )
    write_workers_index = evaluation["argv"].index("--write-workers")
    assert evaluation["argv"][write_workers_index + 1] == "16"
    assert "--fresh-output" in evaluation["argv"]
    report = next(
        stage
        for stage in plan["stages"]
        if stage["stage_id"] == "interval_report_hash"
    )
    read_workers_index = report["argv"].index("--read-workers")
    assert report["argv"][read_workers_index + 1] == "16"
