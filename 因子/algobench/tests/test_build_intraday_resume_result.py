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
CONTINUATION_ID = "open3m_evaluation_full_resume_20260730T010203Z_bbbbbbbb"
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


def _fixture(tmp_path: Path) -> dict[str, object]:
    source_output = tmp_path / SOURCE_RUN_ID
    algobench = source_output / "algobench"
    evaluation = (
        algobench
        / "evaluations"
        / "evaluation=intraday_open3m_vwap0944_0945_v1"
    )
    continuation = tmp_path / CONTINUATION_ID
    hot = tmp_path / "hot"
    for path in (evaluation, continuation / "logs", hot):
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
    validation = {
        "schema_version": "formal-intraday-validation-v1",
        "status": "complete",
        "revision": BUSINESS_REVISION,
        "inventory": {"final_evaluation_bundle_count": 165},
        "panel": {"dates": list(DATES), "date_count": 60},
        "automatic_retain_reject": False,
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
    paths["formal_log"].write_text(
        "formal-multiwindow dates=60 windows=1 "
        "processed=19 skipped=41 failed=0\n",
        encoding="utf-8",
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
            }
        )
    notebook_manifest_path = (
        notebook_root / "NOTEBOOK_EXECUTION_MANIFEST.json"
    )
    notebook_manifest = {
        "schema_version": "formal-notebook-execution-v1",
        "status": "complete",
        "revision": BUSINESS_REVISION,
        "output_root": str(algobench.resolve()),
        "notebook_target_root": str(notebook_root.resolve()),
        "expected": 165,
        "generated": 165,
        "executed": 165,
        "failed": 0,
        "evaluation_ids": ["intraday_open3m_vwap0944_0945_v1"],
        "evaluation_manifest_hashes": {
            "intraday_open3m_vwap0944_0945_v1": evaluation_sha
        },
        "notebooks": notebook_entries,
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
            "output_root": str(algobench.resolve()),
        },
    )
    _write_json(
        algobench / "FORMAL_STUDY_RESULT.json",
        {
            "status": "complete",
            "revision": BUSINESS_REVISION,
            "output_root": str(algobench.resolve()),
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
        },
    )
    with tarfile.open(paths["notebook_archive"], "w:gz") as archive:
        archive.add(notebook_root, arcname="notebooks")
    return paths


def _build(module, paths: dict[str, object]):
    return module.build_resume_result(
        source_evidence_path=paths["source_evidence"],
        post_panel_evidence_path=paths["post_evidence"],
        readiness_path=paths["readiness"],
        stage_ledger_path=paths["stage_ledger"],
        guard_pointer_path=paths["guard_pointer"],
        formal_log_path=paths["formal_log"],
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
    paths = _fixture(tmp_path)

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
    paths = _fixture(tmp_path)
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
    paths = _fixture(tmp_path)
    paths["formal_log"].write_text(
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

    assert "panel_resume_summary_mismatch" in result["acceptance_failures"]
    assert "evaluation_failed_factors" in result["acceptance_failures"]
    assert "automatic_retain_reject_enabled" in result["acceptance_failures"]
    assert "hot_root_not_file_empty" in result["acceptance_failures"]


def test_resume_result_rejects_forbidden_interday_path(tmp_path: Path) -> None:
    module = _module()
    paths = _fixture(tmp_path)
    forbidden = paths["source_output"] / "algobench" / "panel_win09301030"
    forbidden.mkdir()

    result = _build(module, paths)

    assert "forbidden_artifacts_present" in result["acceptance_failures"]
