from __future__ import annotations

import importlib.util
import hashlib
import json
from pathlib import Path
import tarfile

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "build_intraday_resume_result.py"
BUSINESS_REVISION = "a429f9f99b2e5a1475ea39d9529f64003461b423"
EXECUTION_REVISION = "b" * 40
SOURCE_RUN_ID = "open3m_evaluation_full_20260729T205508Z_a429f9f9"
CONTINUATION_ID = (
    "open3m_evaluation_full_resume_20260730T010203Z_"
    "a429f9f9_bbbbbbbb"
)
PANEL_ID = (
    "open3m_evaluation_full_resume_20260730T000001Z_"
    "a429f9f9_cccccccc"
)
FACTOR_ID = (
    "open3m_evaluation_full_resume_20260730T000002Z_"
    "a429f9f9_dddddddd"
)
DATES = tuple(f"2026-04-{value:02d}" for value in range(1, 31)) + tuple(
    f"2026-05-{value:02d}" for value in range(1, 31)
)
REUSED = DATES[:41]
PROCESSED = DATES[41:]


def _module():
    spec = importlib.util.spec_from_file_location(
        "build_intraday_resume_result",
        SCRIPT,
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _artifact(day: str, suffix: str) -> dict[str, object]:
    return {
        "date": day,
        "kind": suffix,
        "path": f"/source/{day}.{suffix}",
        "bytes": 10,
        "mtime_ns": 123,
        "sha256": (day + suffix).encode().hex().ljust(64, "0")[:64],
    }


def _fixture(tmp_path: Path, module) -> dict[str, object]:
    source_output = tmp_path / SOURCE_RUN_ID
    algobench = source_output / "algobench"
    evaluation = (
        algobench
        / "evaluations"
        / "evaluation=intraday_open3m_vwap0944_0945_v1"
    )
    continuations = source_output / "continuations"
    continuation = continuations / CONTINUATION_ID
    panel_root = continuations / PANEL_ID
    factor_root = continuations / FACTOR_ID
    hot = tmp_path / "hot"
    for path in (
        evaluation,
        continuation / "logs",
        hot,
        panel_root / "logs",
        panel_root / "guards",
        factor_root / "logs",
        factor_root / "evidence" / "prior_continuation",
    ):
        path.mkdir(parents=True)

    reused_artifacts = [
        _artifact(day, suffix)
        for day in REUSED
        for suffix in (
            "panel",
            "telemetry",
            "availability",
            "availability_manifest",
            "label",
            "label_manifest",
        )
    ]
    source_evidence = {
        "schema_version": "intraday_resume_source_evidence_v1",
        "status": "passed",
        "business_revision": BUSINESS_REVISION,
        "source_output": str(source_output),
        "expected_dates": list(DATES),
        "reused_dates": list(REUSED),
        "missing_dates": list(PROCESSED),
        "reused_date_count": 41,
        "missing_date_count": 19,
        "reused_artifacts": reused_artifacts,
        "root_cause": {
            "verification": (
                "externally_observed_not_independently_verified_in_source_logs"
            ),
            "approved_exception": True,
            "claim_as_source_native_evidence": False,
        },
        "failures": [],
    }
    post_evidence = {
        "schema_version": "intraday_resume_post_panel_evidence_v1",
        "status": "passed",
        "business_revision": BUSINESS_REVISION,
        "expected_dates": list(DATES),
        "reused_dates": list(REUSED),
        "processed_dates": list(PROCESSED),
        "missing_dates": [],
        "complete_dates": list(DATES),
        "reused_date_count": 41,
        "processed_date_count": 19,
        "complete_date_count": 60,
        "missing_date_count": 0,
        "reused_artifacts": reused_artifacts,
        "reused_artifacts_unchanged": True,
        "failures": [],
    }
    readiness = {
        "schema_version": "intraday_resume_readiness_v1",
        "status": "passed",
        "ready": True,
        "business_revision": BUSINESS_REVISION,
        "execution_revision": EXECUTION_REVISION,
        "reused_date_count": 41,
        "missing_date_count": 19,
        "semantic_diff_empty": True,
        "semantic_diff": {"status": "passed", "paths": []},
        "failures": [],
    }
    stage_ledger = {
        "schema_version": "intraday_evaluation_stages_v1",
        "status": "completed",
        "stage_order": [
            "panel_labels",
            "factor_evaluation",
            "output_validation",
        ],
        "stages": {
            stage: {
                "status": "completed",
                "exit_code": 0,
                "failures": [],
            }
            for stage in (
                "panel_labels",
                "factor_evaluation",
                "output_validation",
            )
        },
    }
    guard = {
        "name": "evaluation_full_resume",
        "git_revision": EXECUTION_REVISION,
        "argv": ["python", "-c", "pass"],
        "exit_code": 0,
        "sentinel_exit_code": 0,
        "killed_by_guard": False,
        "guard_error": None,
        "termination_reason": None,
        "memory_max": "100G",
        "scope_memory_peak_bytes": 50_000_000_000,
        "resource_usage": {
            "memory_peak_bytes": 50_000_000_000,
            "swap_peak_bytes": 0,
            "cpu_throttled_seconds": 0.0,
        },
        "scope": {
            "events_delta": {
                "low": 0,
                "high": 0,
                "max": 0,
                "oom": 0,
                "oom_kill": 0,
            }
        },
        "parent_slice": {
            "events_delta": {
                "low": 0,
                "high": 0,
                "max": 0,
                "oom": 0,
                "oom_kill": 0,
            }
        },
        "watchdog": {
            "enabled": True,
            "timeout_seconds": 7200.0,
            "triggered": False,
            "termination_reason": None,
        },
    }
    manifest = {
        "schema_version": "formal-factor-evaluation-v2",
        "business_revision": BUSINESS_REVISION,
        "revision": BUSINESS_REVISION,
        "date_range": {"observed_days": list(DATES)},
        "date_count": 60,
        "evaluation_id": "intraday_open3m_vwap0944_0945_v1",
        "expected_factors": 165,
        "evaluated_factors": 160,
        "no_valid_value_factors": 5,
        "failed_factors": 0,
        "study_scope_inventory": {"final_evaluation_bundle_count": 165},
        "result_bundles": {
            f"factor_{value:03d}": {"availability_state": "evaluated"}
            for value in range(165)
        },
        "research_result_thresholds_applied": False,
    }
    control_script = tmp_path / "execution" / "formal_study_control.py"
    control_script.parent.mkdir(parents=True)
    control_script.write_text("control fixture\n", encoding="utf-8")
    business_validator = (
        tmp_path
        / "business"
        / "scripts"
        / "validate_intraday_study_outputs.py"
    )
    business_validator.parent.mkdir(parents=True)
    business_validator.write_text("validator fixture\n", encoding="utf-8")
    validator_sha = hashlib.sha256(
        business_validator.read_bytes()
    ).hexdigest()
    compatibility_patch_sha = "a" * 64
    revision_provenance = {
        "schema_version": "formal-control-provenance-v1",
        "business_revision": BUSINESS_REVISION,
        "execution_revision": EXECUTION_REVISION,
        "control_revision": EXECUTION_REVISION,
        "control_script": {
            "path": str(control_script.resolve()),
            "sha256": hashlib.sha256(
                control_script.read_bytes()
            ).hexdigest(),
        },
        "compatibility": {
            "schema_version": "formal-control-provenance-v1",
            "patch_sha256": compatibility_patch_sha,
        },
    }
    validation = {
        "schema_version": "formal-intraday-validation-v1",
        "status": "complete",
        "revision": BUSINESS_REVISION,
        "inventory": {"final_evaluation_bundle_count": 165},
        "panel": {"dates": list(DATES), "date_count": 60},
        "automatic_retain_reject": False,
        "control_compatibility": {
            "schema_version": (
                "intraday-v4-validation-control-compatibility-v2"
            ),
            "status": "applied",
            "legacy_validator_excluded_base_factors": [
                "f08",
                "f09",
                "f48",
                "f49",
                "f50",
                "f53",
            ],
            "v4_registry_excluded_base_factors": [
                "ctrl05",
                "f08",
                "f09",
                "f39",
                "f48",
                "f49",
                "f50",
                "f53",
            ],
            "approved_added_base_factors": ["ctrl05", "f39"],
            "business_semantics_changed": False,
            "source_patch": {
                "schema_version": "intraday-v4-validator-source-patch-v1",
                "status": "applied",
                "original_source_sha256": validator_sha,
                "patched_source_sha256": "b" * 64,
                "patch_sha256": compatibility_patch_sha,
                "patch_bytes": 123,
                "transformations": [
                    {
                        "kind": "exact_path_token_correction",
                        "from": "panel_win09300933",
                        "to": "panel_win0930_0933",
                        "occurrences": 1,
                        "business_semantics_changed": False,
                    }
                ],
            },
            "continuation_root": str(continuation.resolve()),
            "business_validator": {
                "path": str(business_validator.resolve()),
                "sha256": validator_sha,
                "business_revision": BUSINESS_REVISION,
            },
            "revision_provenance": revision_provenance,
        },
    }
    study = tmp_path / "study.yaml"
    study.write_text(
        yaml.safe_dump({"study": {"automatic_retain_reject": False}}),
        encoding="utf-8",
    )

    paths = {
        "source_evidence": continuation / "SOURCE_EVIDENCE.json",
        "post_evidence": continuation / "POST_PANEL_EVIDENCE.json",
        "readiness": continuation / "INTRADAY_RESUME_READINESS.json",
        "stage_ledger": continuation / "EVALUATION_STAGES.json",
        "guard": continuation / "guard.json",
        "guard_pointer": continuation / "formal.manifest_path",
        "formal_log": continuation / "logs" / "formal.log",
        "study_config": study,
        "source_output": source_output,
        "continuation_root": continuation,
        "hot_root": hot,
        "notebook_archive": tmp_path / "formal_notebooks.tar.gz",
        "canonical_panel": continuation / "CANONICAL_PANEL_EVIDENCE.json",
        "panel_root": panel_root,
        "factor_root": factor_root,
    }
    for name, payload in (
        ("source_evidence", source_evidence),
        ("post_evidence", post_evidence),
        ("readiness", readiness),
        ("stage_ledger", stage_ledger),
        ("guard", guard),
    ):
        _write_json(paths[name], payload)
    paths["guard_pointer"].write_text(str(paths["guard"]) + "\n")
    (paths["panel_root"] / "logs" / "formal.log").write_text(
        "formal-multiwindow dates=60 windows=1 "
        "processed=19 skipped=41 failed=0\n",
        encoding="utf-8",
    )
    panel_pointer = panel_root / "guards" / "formal.manifest_path"
    panel_manifest = panel_root / "guards" / "panel-guard.json"
    panel_guard = {
        **guard,
        "name": "evaluation_full_resume",
        "git_revision": "c" * 40,
        "exit_code": 1,
        "argv": [
            "bash",
            "scripts/run_intraday_feasibility_resume_server_task.sh",
            "--task",
            "evaluation_full_resume",
            "--business-revision",
            BUSINESS_REVISION,
            "--execution-revision",
            "c" * 40,
            "--source-output-root",
            str(source_output.resolve()),
            "--continuation-id",
            PANEL_ID,
            "--continuation-root",
            str(panel_root.resolve()),
            "--resume",
        ],
    }
    _write_json(panel_manifest, panel_guard)
    panel_pointer.write_text(str(panel_manifest.resolve()) + "\n")
    (panel_root / "logs" / "formal.log").write_text(
        "formal-multiwindow dates=60 windows=1 "
        "processed=19 skipped=41 failed=0\n",
        encoding="utf-8",
    )
    panel_ledger = {
        "schema_version": "intraday_evaluation_stages_v1",
        "status": "running",
        "stages": {
            "panel_labels": {
                "status": "completed",
                "exit_code": 0,
                "failures": [],
                "guard_pointer": str(panel_pointer.resolve()),
                "input_identity": {
                    "business_revision": BUSINESS_REVISION
                },
                "output_manifest_sha256": "1" * 64,
            }
        },
    }
    _write_json(
        panel_root / "EVALUATION_CONTINUATION_STAGES.json",
        panel_ledger,
    )
    panel_result = {
        "continuation_id": PANEL_ID,
        "continuation_root": str(panel_root.resolve()),
        "source_output": str(source_output.resolve()),
        "business_revision": BUSINESS_REVISION,
        "execution_revision": "c" * 40,
    }
    _write_json(
        panel_root / "INTRADAY_FEASIBILITY_RESUME_RESULT.json",
        panel_result,
    )
    factor_ledger = {
        "schema_version": "intraday_evaluation_stages_v1",
        "status": "running",
        "stages": {
            "panel_labels": {
                "status": "completed",
                "exit_code": 0,
            },
            "factor_evaluation": {
                "status": "completed",
                "exit_code": 0,
            },
        },
    }
    _write_json(
        factor_root / "EVALUATION_CONTINUATION_STAGES.json",
        factor_ledger,
    )
    factor_result = {
        "continuation_id": FACTOR_ID,
        "continuation_root": str(factor_root.resolve()),
        "source_output": str(source_output.resolve()),
        "business_revision": BUSINESS_REVISION,
        "execution_revision": "d" * 40,
    }
    factor_result_path = (
        factor_root / "INTRADAY_FEASIBILITY_RESUME_RESULT.json"
    )
    _write_json(factor_result_path, factor_result)
    (
        factor_root
        / "evidence"
        / "prior_continuation"
        / "INTRADAY_FEASIBILITY_RESUME_RESULT.json"
    ).write_bytes(
        (
            panel_root
            / "INTRADAY_FEASIBILITY_RESUME_RESULT.json"
        ).read_bytes()
    )
    _write_json(evaluation / "manifest.json", manifest)
    _write_json(source_output / "INTRADAY_VALIDATION.json", validation)
    evaluation_sha = hashlib.sha256(
        (evaluation / "manifest.json").read_bytes()
    ).hexdigest()
    notebook_root = continuation / "notebooks"
    notebook_root.mkdir()
    notebook_entries = []
    for value in range(165):
        relative = f"layer/factor_{value:03d}.ipynb"
        notebook_path = notebook_root / relative
        _write_json(notebook_path, {"cells": [], "metadata": {}})
        notebook_entries.append(
            {
                "record_id": f"factor_{value:03d}",
                "relative_path": relative,
                "sha256": hashlib.sha256(
                    notebook_path.read_bytes()
                ).hexdigest(),
                "bytes": notebook_path.stat().st_size,
            }
        )
    notebook_manifest_path = (
        notebook_root / "NOTEBOOK_EXECUTION_MANIFEST.json"
    )
    notebook_manifest = {
        "schema_version": "formal-notebook-execution-v1",
        "status": "complete",
        "revision": BUSINESS_REVISION,
        "revision_provenance": revision_provenance,
        "output_root": str(algobench.resolve()),
        "notebook_target_root": str(notebook_root.resolve()),
        "notebook_local_cache_root": str((tmp_path / "cache").resolve()),
        "expected": 165,
        "generated": 165,
        "executed": 165,
        "failed": 0,
        "evaluation_ids": ["intraday_open3m_vwap0944_0945_v1"],
        "evaluation_manifest_hashes": {
            "intraday_open3m_vwap0944_0945_v1": evaluation_sha
        },
        "notebooks": notebook_entries,
        "publication": {
            "source_fstype": "ext4",
            "target_fstype": "fuse.s3fs",
            "wall_seconds": 1.0,
        },
    }
    _write_json(notebook_manifest_path, notebook_manifest)
    notebook_manifest_sha = hashlib.sha256(
        notebook_manifest_path.read_bytes()
    ).hexdigest()
    _write_json(
        algobench / "FORMAL_STUDY_RESULT_PRE_NOTEBOOK.json",
        {
            "status": "pending_notebooks",
            "revision": BUSINESS_REVISION,
            "revision_provenance": notebook_manifest[
                "revision_provenance"
            ],
            "output_root": str(algobench.resolve()),
        },
    )
    with tarfile.open(paths["notebook_archive"], "w:gz") as archive:
        archive.add(notebook_root, arcname="notebooks")
    archive_sha = hashlib.sha256(
        paths["notebook_archive"].read_bytes()
    ).hexdigest()
    _write_json(
        algobench / "FORMAL_STUDY_RESULT.json",
        {
            "status": "complete",
            "revision": BUSINESS_REVISION,
            "revision_provenance": notebook_manifest[
                "revision_provenance"
            ],
            "output_root": str(algobench.resolve()),
            "resource_usage": {
                "resource_values_are_unique_guard_executions": True
            },
            "outputs": {
                "notebook_archive": {
                    "target_archive": str(
                        paths["notebook_archive"].resolve()
                    ),
                    "bytes": paths["notebook_archive"].stat().st_size,
                    "sha256": archive_sha,
                }
            },
            "validations": {
                "evaluation_bindings": [
                    "intraday_open3m_vwap0944_0945_v1"
                ],
                "notebooks": {
                    "executed": 165,
                    "failed": 0,
                    "manifest_path": str(notebook_manifest_path.resolve()),
                    "manifest_sha256": notebook_manifest_sha,
                },
            },
            "execution_observability": {
                "schema_version": "formal-resume-stage-evidence-v1",
                "inherited_stage_evidence": [
                    {"stage": "panel_labels"},
                    {"stage": "factor_evaluation"},
                ],
                "current_stage_evidence": [
                    {
                        "stage": (
                            "calibration_handoff_and_"
                            "historical_observations"
                        )
                    },
                    {"stage": "output_validation"},
                    {"stage": "notebooks"},
                ],
                "guard_executions": [{}, {}, {}, {}],
            },
        },
    )
    canonical = module.build_canonical_panel_evidence(
        source_output=source_output,
        owner_continuation_root=continuation,
        business_revision=BUSINESS_REVISION,
        execution_revision=EXECUTION_REVISION,
        prior_continuation_root=factor_root,
        panel_continuation_root=panel_root,
    )
    module._atomic_json(paths["canonical_panel"], canonical)
    return paths


def _build(module, paths: dict[str, object]):
    return module.build_resume_result(
        source_evidence_path=paths["source_evidence"],
        post_panel_evidence_path=paths["post_evidence"],
        readiness_path=paths["readiness"],
        stage_ledger_path=paths["stage_ledger"],
        guard_pointer_path=paths["guard_pointer"],
        canonical_panel_evidence_path=paths["canonical_panel"],
        source_output=paths["source_output"],
        continuation_root=paths["continuation_root"],
        hot_root=paths["hot_root"],
        study_config=paths["study_config"],
        notebook_archive=paths["notebook_archive"],
        business_revision=BUSINESS_REVISION,
        execution_revision=EXECUTION_REVISION,
        continuation_id=CONTINUATION_ID,
        business_exit_code=0,
    )


def test_resume_result_accepts_exact_complete_continuation(
    tmp_path: Path,
) -> None:
    module = _module()
    paths = _fixture(tmp_path, module)

    result = _build(module, paths)

    assert result["schema_version"] == "intraday_feasibility_resume_result_v1"
    assert result["status"] == "completed"
    assert result["acceptance_status"] == "passed"
    assert result["acceptance_failures"] == []
    assert result["source_run_id"] == SOURCE_RUN_ID
    assert result["continuation_id"] == CONTINUATION_ID
    assert result["resume"] == {
        "reused_date_count": 41,
        "processed_date_count": 19,
        "failed_date_count": 0,
    }
    assert result["evaluation"]["bundle_count"] == 165
    assert result["notebooks"]["executed"] == 165
    assert result["notebooks"]["failed"] == 0
    assert result["notebooks"]["archive_sha256"]


@pytest.mark.parametrize("artifact", ["control_script", "business_validator"])
def test_resume_result_rejects_validation_provenance_script_tampering(
    tmp_path: Path,
    artifact: str,
) -> None:
    module = _module()
    paths = _fixture(tmp_path, module)
    validation = json.loads(
        (
            paths["source_output"] / "INTRADAY_VALIDATION.json"
        ).read_text(encoding="utf-8")
    )
    compatibility = validation["control_compatibility"]
    if artifact == "control_script":
        target = Path(
            compatibility["revision_provenance"]["control_script"]["path"]
        )
    else:
        target = Path(compatibility["business_validator"]["path"])
    target.write_text("tampered\n", encoding="utf-8")

    result = _build(module, paths)

    assert result["status"] == "failed"
    assert (
        "intraday_validation_contract_failed"
        in result["acceptance_failures"]
    )


@pytest.mark.parametrize(
    ("target", "mutation", "expected_failure"),
    [
        (
            "readiness",
            lambda value: value.update({"semantic_diff_empty": False}),
            "semantic_diff_not_empty",
        ),
        (
            "guard",
            lambda value: value["scope"]["events_delta"].update(
                {"oom_kill": 1}
            ),
            "guard_resource_violation",
        ),
        (
            "stage_ledger",
            lambda value: value["stages"]["factor_evaluation"].update(
                {"exit_code": 1}
            ),
            "stage_ledger_not_completed",
        ),
        (
            "post_evidence",
            lambda value: value.update(
                {"reused_artifacts_unchanged": False}
            ),
            "reused_artifacts_changed",
        ),
    ],
)
def test_resume_result_fails_closed_on_evidence_mutation(
    tmp_path: Path,
    target: str,
    mutation,
    expected_failure: str,
) -> None:
    module = _module()
    paths = _fixture(tmp_path, module)
    payload = json.loads(paths[target].read_text(encoding="utf-8"))
    mutation(payload)
    _write_json(paths[target], payload)

    result = _build(module, paths)

    assert result["status"] == "failed"
    assert result["acceptance_status"] == "failed"
    assert expected_failure in result["acceptance_failures"]


def test_resume_result_rejects_summary_bundle_hot_and_automatic_decisions(
    tmp_path: Path,
) -> None:
    module = _module()
    paths = _fixture(tmp_path, module)
    (paths["panel_root"] / "logs" / "formal.log").write_text(
        "formal-multiwindow dates=60 windows=1 "
        "processed=18 skipped=41 failed=1\n",
        encoding="utf-8",
    )
    manifest_path = next(
        (paths["source_output"] / "algobench" / "evaluations").glob(
            "evaluation=*/manifest.json"
        )
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["failed_factors"] = 1
    manifest["research_result_thresholds_applied"] = True
    _write_json(manifest_path, manifest)
    (paths["hot_root"] / "leak.bin").write_bytes(b"x")

    result = _build(module, paths)

    assert (
        "canonical_panel_evidence_invalid"
        in result["acceptance_failures"]
    )
    assert "evaluation_failed_factors" in result["acceptance_failures"]
    assert "automatic_retain_reject_enabled" in result["acceptance_failures"]
    assert "hot_root_not_file_empty" in result["acceptance_failures"]


def test_resume_result_rejects_forbidden_interday_path(tmp_path: Path) -> None:
    module = _module()
    paths = _fixture(tmp_path, module)
    forbidden = paths["source_output"] / "algobench" / "panel_win09301030"
    forbidden.mkdir()

    result = _build(module, paths)

    assert "forbidden_artifacts_present" in result["acceptance_failures"]


def _seal_owner_for_inheritance(
    paths: dict[str, object],
    *,
    continuation_root: Path,
    execution_revision: str,
) -> None:
    source_output = paths["source_output"]
    _write_json(
        continuation_root / "INTRADAY_FEASIBILITY_RESUME_RESULT.json",
        {
            "continuation_id": continuation_root.name,
            "continuation_root": str(continuation_root.resolve()),
            "source_output": str(source_output.resolve()),
            "business_revision": BUSINESS_REVISION,
            "execution_revision": execution_revision,
        },
    )
    original = paths["stage_ledger"]
    (
        continuation_root / "EVALUATION_CONTINUATION_STAGES.json"
    ).write_bytes(original.read_bytes())


def test_canonical_panel_evidence_supports_two_and_three_hops(
    tmp_path: Path,
) -> None:
    module = _module()
    paths = _fixture(tmp_path, module)
    first = module.validate_canonical_panel_evidence(
        paths["canonical_panel"],
        source_output=paths["source_output"],
        expected_owner_root=paths["continuation_root"],
    )
    assert [value["role"] for value in first["inheritance_chain"]] == [
        "panel_execution",
        "recovery",
    ]
    _seal_owner_for_inheritance(
        paths,
        continuation_root=paths["continuation_root"],
        execution_revision=EXECUTION_REVISION,
    )
    root_b = (
        paths["source_output"]
        / "continuations"
        / (
            "open3m_evaluation_full_resume_20260730T010204Z_"
            "a429f9f9_eeeeeeee"
        )
    )
    root_b.mkdir()
    evidence_b = module.build_canonical_panel_evidence(
        source_output=paths["source_output"],
        owner_continuation_root=root_b,
        business_revision=BUSINESS_REVISION,
        execution_revision="e" * 40,
        prior_continuation_root=paths["continuation_root"],
    )
    module._atomic_json(root_b / "CANONICAL_PANEL_EVIDENCE.json", evidence_b)
    _write_json(
        root_b / "INTRADAY_FEASIBILITY_RESUME_RESULT.json",
        {
            "continuation_id": root_b.name,
            "continuation_root": str(root_b.resolve()),
            "source_output": str(paths["source_output"].resolve()),
            "business_revision": BUSINESS_REVISION,
            "execution_revision": "e" * 40,
        },
    )
    (
        root_b / "EVALUATION_CONTINUATION_STAGES.json"
    ).write_bytes(paths["stage_ledger"].read_bytes())
    root_c = (
        paths["source_output"]
        / "continuations"
        / (
            "open3m_evaluation_full_resume_20260730T010205Z_"
            "a429f9f9_ffffffff"
        )
    )
    root_c.mkdir()
    evidence_c = module.build_canonical_panel_evidence(
        source_output=paths["source_output"],
        owner_continuation_root=root_c,
        business_revision=BUSINESS_REVISION,
        execution_revision="f" * 40,
        prior_continuation_root=root_b,
    )
    assert len(evidence_c["inheritance_chain"]) == 4
    assert evidence_c["panel"]["summary"].endswith(
        "processed=19 skipped=41 failed=0"
    )


def test_direct_prior_log_is_not_accepted_without_canonical_evidence(
    tmp_path: Path,
) -> None:
    module = _module()
    paths = _fixture(tmp_path, module)
    paths["formal_log"].write_text(
        "formal-multiwindow dates=60 windows=1 "
        "processed=19 skipped=41 failed=0\n",
        encoding="utf-8",
    )
    paths["canonical_panel"].unlink()

    result = _build(module, paths)

    assert "canonical_panel_evidence_invalid" in result["acceptance_failures"]


def test_canonical_panel_log_and_guard_tampering_fail_closed(
    tmp_path: Path,
) -> None:
    module = _module()
    paths = _fixture(tmp_path, module)
    panel_log = paths["panel_root"] / "logs" / "formal.log"
    panel_log.write_text(panel_log.read_text() + "tampered\n", encoding="utf-8")
    with pytest.raises(ValueError, match="hash or byte size changed"):
        module.validate_canonical_panel_evidence(
            paths["canonical_panel"],
            source_output=paths["source_output"],
        )

    paths = _fixture(tmp_path / "guard", module)
    pointer = paths["panel_root"] / "guards" / "formal.manifest_path"
    manifest = Path(pointer.read_text(encoding="utf-8").strip())
    manifest.write_text(
        manifest.read_text(encoding="utf-8") + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="guard provenance changed"):
        module.validate_canonical_panel_evidence(
            paths["canonical_panel"],
            source_output=paths["source_output"],
        )


@pytest.mark.parametrize("mutation", ("cycle", "broken", "multiple_summary"))
def test_canonical_panel_chain_and_summary_mutations_fail_closed(
    tmp_path: Path,
    mutation: str,
) -> None:
    module = _module()
    paths = _fixture(tmp_path, module)
    if mutation == "multiple_summary":
        panel_log = paths["panel_root"] / "logs" / "formal.log"
        panel_log.write_text(
            panel_log.read_text(encoding="utf-8")
            + "formal-multiwindow dates=60 windows=1 "
            "processed=19 skipped=41 failed=0\n",
            encoding="utf-8",
        )
    else:
        payload = json.loads(
            paths["canonical_panel"].read_text(encoding="utf-8")
        )
        if mutation == "cycle":
            payload["inheritance_chain"][1][
                "prior_continuation_root"
            ] = payload["inheritance_chain"][1]["continuation_root"]
        else:
            payload["inheritance_chain"][1][
                "prior_continuation_root"
            ] = str(paths["source_output"] / "continuations" / "missing")
        _write_json(paths["canonical_panel"], payload)

    with pytest.raises(ValueError):
        module.validate_canonical_panel_evidence(
            paths["canonical_panel"],
            source_output=paths["source_output"],
        )
