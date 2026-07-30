from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from intraday_interval_contract import (  # noqa: E402
    BUSINESS_REVISION,
    EVALUATION_ID,
    LABEL_FAMILY_ID,
    SCHEMA_VERSION,
    STUDY_ID,
    WINDOW_ID,
    WINDOW_TOKEN,
    dates_sha256,
    load_interval_contract,
    sha256_file,
)


STUDY = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_feasibility_2026q2_v4.yaml"
)
EVALUATION = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_evaluation_intraday_2026q2_v1.yaml"
)
REGISTRY = (
    REPO_ROOT
    / "PLAN"
    / "factor_preregister_2026q2_intraday_feasibility_v4.yaml"
)


def _write_contract(tmp_path: Path) -> tuple[Path, Path]:
    dates = ["2026-01-05", "2026-01-06"]
    completeness = tmp_path / "completeness.json"
    completeness.write_text(
        json.dumps(
            {
                "schema_version": "intraday-interval-data-completeness-v1",
                "status": "complete",
                "latest_complete_date": dates[-1],
                "accepted_trading_date_count": len(dates),
                "accepted_trading_dates_sha256": dates_sha256(dates),
            }
        ),
        encoding="utf-8",
    )
    contract = tmp_path / "contract.json"
    contract.write_text(
        json.dumps(
            {
                "schema_version": SCHEMA_VERSION,
                "status": "accepted",
                "study_id": STUDY_ID,
                "business_revision": BUSINESS_REVISION,
                "requested_start": "2026-01-01",
                "requested_end": "2026-01-06",
                "actual_start": dates[0],
                "actual_end": dates[-1],
                "trading_date_count": len(dates),
                "trading_dates": dates,
                "trading_dates_sha256": dates_sha256(dates),
                "excluded_calendar_dates": [],
                "evaluation_ids": [EVALUATION_ID],
                "factor_window": {
                    "window_id": WINDOW_ID,
                    "window_token": WINDOW_TOKEN,
                },
                "label_family_id": LABEL_FAMILY_ID,
                "base_study_config": {
                    "path": str(STUDY),
                    "sha256": sha256_file(STUDY),
                },
                "evaluation_config": {
                    "path": str(EVALUATION),
                    "sha256": sha256_file(EVALUATION),
                },
                "registry": {
                    "path": str(REGISTRY),
                    "sha256": sha256_file(REGISTRY),
                },
                "data_completeness": {
                    "path": str(completeness),
                    "sha256": sha256_file(completeness),
                },
                "business_semantics_changed": False,
                "parameter_recalibration": False,
                "factor_selection": False,
                "precalibration_period_interpretation": (
                    "retrospective_fixed_parameter_diagnostic_not_out_of_sample"
                ),
            }
        ),
        encoding="utf-8",
    )
    return contract, completeness


def test_interval_contract_binds_only_dates_and_frozen_artifacts(tmp_path):
    contract, _ = _write_contract(tmp_path)

    payload = load_interval_contract(
        contract,
        study_config=STUDY,
        evaluation_config=EVALUATION,
        registry=REGISTRY,
    )

    assert payload["trading_dates"] == ["2026-01-05", "2026-01-06"]
    assert payload["evaluation_ids"] == [EVALUATION_ID]
    assert payload["business_semantics_changed"] is False
    assert payload["parameter_recalibration"] is False
    assert payload["factor_selection"] is False
    assert payload["sha256"] == sha256_file(contract)


def test_interval_contract_fails_closed_when_completeness_changes(tmp_path):
    contract, completeness = _write_contract(tmp_path)
    completeness.write_text("{}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="data-completeness evidence changed"):
        load_interval_contract(
            contract,
            study_config=STUDY,
            evaluation_config=EVALUATION,
            registry=REGISTRY,
        )


def _load_script(name: str):
    path = SCRIPTS / f"{name}.py"
    spec = importlib.util.spec_from_file_location(
        f"{name}_interval_test",
        path,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_evaluator_split_revision_proves_business_semantic_path_empty():
    module = _load_script("evaluate_formal_factors")
    execution = module._git_revision()

    payload = module._business_semantic_provenance(
        business_revision=BUSINESS_REVISION,
        execution_revision=execution,
        checkout_revision=execution,
    )

    assert payload["semantic_diff_status"] == "empty_for_business_path"
    assert payload["algobench_src_diff_empty"] is True
    assert payload["factor_lab_diff_scope"] == ["plot_formal_result_bundle"]


def test_calibration_handoff_binds_business_and_execution_revisions(
    monkeypatch,
):
    module = _load_script("import_intraday_calibration_handoff")
    execution_revision = "e" * 40
    monkeypatch.setattr(
        module,
        "git_revision",
        lambda: execution_revision,
    )

    assert (
        module.validate_revision_provenance(
            target_revision=BUSINESS_REVISION,
            execution_revision=execution_revision,
        )
        == execution_revision
    )
    with pytest.raises(
        ValueError,
        match="execution revision must match the current checkout",
    ):
        module.validate_revision_provenance(
            target_revision=BUSINESS_REVISION,
            execution_revision="f" * 40,
        )


def test_interval_runner_passes_split_revision_to_calibration_handoff():
    text = (
        SCRIPTS / "run_intraday_interval_extension_server_task.sh"
    ).read_text(encoding="utf-8")

    assert '--target-revision "$6"' in text
    assert '--execution-revision "$8"' in text
    assert '"$BUSINESS_REVISION"' in text
    assert '"$EXECUTION_REVISION"' in text


def _guard_manifest(path: Path, revision: str, argv: list[str]) -> Path:
    manifest = path.with_suffix(".json")
    manifest.write_text(
        json.dumps(
            {
                "name": path.stem,
                "git_revision": revision,
                "argv": argv,
                "exit_code": 0,
                "termination_reason": None,
                "guard_error": None,
                "memory_max": "100G",
                "scope_memory_peak_bytes": 123,
                "watchdog": {"enabled": True, "triggered": False},
                "scope": {"events_delta": {"max": 0, "oom": 0, "oom_kill": 0}},
                "parent_slice": {"events_delta": {"oom_kill": 0}},
            }
        ),
        encoding="utf-8",
    )
    path.write_text(str(manifest), encoding="utf-8")
    return manifest


def test_interval_stage_evidence_requires_true_distinct_commands(tmp_path):
    control = _load_script("formal_study_control")
    revision = control.git_revision()
    run = tmp_path / "run"
    root = tmp_path / "output"
    guards = run / "guards"
    guards.mkdir(parents=True)
    root.mkdir()
    commands = {
        "l1_reference": ["python", "scripts/run_l1_fetch.py"],
        "calibration_handoff": [
            "python",
            "scripts/import_intraday_calibration_handoff.py",
        ],
        "panel_seed_import": [
            "python",
            "scripts/import_intraday_interval_panel_seed.py",
        ],
        "panel_labels": [
            "python",
            "scripts/run_formal_panel.py",
            "--start",
            "2026-01-05",
            "--end",
            "2026-07-30",
            "--interval-contract",
            "contract.json",
            "--build-labels",
            "--evaluation-id",
            EVALUATION_ID,
        ],
        "factor_evaluation": [
            "python",
            "scripts/evaluate_formal_factors.py",
            "--start",
            "2026-01-05",
            "--end",
            "2026-07-30",
            "--business-revision",
            BUSINESS_REVISION,
        ],
        "interval_report": [
            "python",
            "scripts/build_intraday_interval_report.py",
        ],
        "output_validation": [
            "python",
            "scripts/validate_intraday_study_outputs.py",
            "--interval-contract",
            "contract.json",
        ],
        "notebooks": [
            "python",
            "scripts/build_formal_notebooks.py",
            "--execute",
            "--registry",
            "PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml",
            "--evaluation-config",
            "因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml",
        ],
    }
    declarations = {}
    for stage, argv in commands.items():
        pointer = guards / f"{stage}.manifest_path"
        manifest = _guard_manifest(pointer, revision, argv)
        output = run / f"{stage}.output.json"
        output.write_text('{"status":"complete"}\n', encoding="utf-8")
        declarations[stage] = {
            "guard_pointer": str(pointer),
            "guard_pointer_sha256": hashlib.sha256(pointer.read_bytes()).hexdigest(),
            "guard_manifest": str(manifest),
            "guard_manifest_sha256": hashlib.sha256(
                manifest.read_bytes()
            ).hexdigest(),
            "output_manifest": {
                "path": str(output),
                "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
                "bytes": output.stat().st_size,
            },
        }
    evidence = run / "stage-evidence.json"
    evidence.write_text(
        json.dumps(
            {
                "schema_version": "formal-intraday-interval-stage-evidence-v1",
                "status": "complete",
                "business_revision": BUSINESS_REVISION,
                "execution_revision": revision,
                "continuation_root": str(run),
                "output_root": str(root),
                "interval_contract_sha256": "a" * 64,
                "stages": declarations,
            }
        ),
        encoding="utf-8",
    )
    result = control._interval_guard_evidence(
        evidence,
        run_dir=run,
        output_root=root,
        business_revision=BUSINESS_REVISION,
        revision_provenance={"execution_revision": revision},
        interval={
            "sha256": "a" * 64,
            "actual_start": "2026-01-05",
            "actual_end": "2026-07-30",
        },
    )
    assert result["resource_usage"]["guard_execution_count"] == len(commands)

    bad = json.loads(evidence.read_text(encoding="utf-8"))
    bad["stages"]["factor_evaluation"]["guard_pointer"] = bad["stages"][
        "l1_reference"
    ]["guard_pointer"]
    bad["stages"]["factor_evaluation"]["guard_pointer_sha256"] = bad["stages"][
        "l1_reference"
    ]["guard_pointer_sha256"]
    bad["stages"]["factor_evaluation"]["guard_manifest"] = bad["stages"][
        "l1_reference"
    ]["guard_manifest"]
    bad["stages"]["factor_evaluation"]["guard_manifest_sha256"] = bad["stages"][
        "l1_reference"
    ]["guard_manifest_sha256"]
    evidence.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="argv mismatch"):
        control._interval_guard_evidence(
            evidence,
            run_dir=run,
            output_root=root,
            business_revision=BUSINESS_REVISION,
            revision_provenance={"execution_revision": revision},
            interval={
                "sha256": "a" * 64,
                "actual_start": "2026-01-05",
                "actual_end": "2026-07-30",
            },
        )
