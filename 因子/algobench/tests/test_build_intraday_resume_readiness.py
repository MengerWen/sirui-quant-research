from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "build_intraday_resume_readiness.py"
BUSINESS_REVISION = "a429f9f99b2e5a1475ea39d9529f64003461b423"
EXECUTION_REVISION = "b" * 40
TASK17_SHA256 = (
    "a6f05eee55a5677b6433dcdc9b4deaa9114b420b23fbbe036e890f59daa28369"
)


def _module():
    spec = importlib.util.spec_from_file_location(
        "build_intraday_resume_readiness",
        SCRIPT,
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_json(path: Path, payload: object) -> None:
    path.write_text(
        json.dumps(payload, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )


def _fixture(tmp_path: Path) -> dict[str, object]:
    source = {
        "schema_version": "intraday_resume_source_evidence_v1",
        "status": "passed",
        "business_revision": BUSINESS_REVISION,
        "expected_dates": [f"day-{value:02d}" for value in range(60)],
        "reused_dates": [f"day-{value:02d}" for value in range(41)],
        "missing_dates": [f"day-{value:02d}" for value in range(41, 60)],
        "reused_date_count": 41,
        "missing_date_count": 19,
        "source_hot_empty": True,
        "evaluation_not_started": True,
        "validation_not_started": True,
        "root_cause": {
            "verification": (
                "externally_observed_not_independently_verified_in_source_logs"
            ),
            "approved_exception": True,
            "claim_as_source_native_evidence": False,
        },
        "failures": [],
    }
    checks = {f"check_{value:02d}": True for value in range(24)}
    task17 = {
        "schema_version": "intraday_task17_readiness_v2",
        "status": "passed",
        "ready": True,
        "business_revision": BUSINESS_REVISION,
        "checks": checks,
        "failures": [],
        "hashes": {
            "study_config_sha256": (
                "57e3eabd369649294d3142da967ca36d4567f2ef9c75afffb4c714c960a3b25a"
            ),
            "evaluation_config_sha256": (
                "798caf81143977c0cd1d0f6ba598213087e0cc31cefe289801e7ae6f7dd6b4d3"
            ),
            "registry_sha256": (
                "78ed9ce5b6aaac9a5ed05d61ee36cbf083379c3f821e29666592dec137a56756"
            ),
            "frozen_parameters_sha256": (
                "53fd75bad569d4bd0513d27a32d8e1516742ad8edf04b04b0999a6348851df5a"
            ),
            "frozen_bundle_sha256": (
                "2c15e7f233753a4ba3fe4cc3b147bb1cf30412a02ba048db59b0de0e217c4010"
            ),
        },
        "evaluation": {
            "automatic_retain_reject": False,
            "start": "2026-04-01",
            "end": "2026-06-30",
            "evaluation_id": "intraday_open3m_vwap0944_0945_v1",
        },
    }
    doris = {
        "schema_version": "doris_recovery_evidence_v1",
        "status": "passed",
        "probe_contract": "doris_4_bootstrap_code_plus_direct_fe_sql_v1",
        "rounds": [
            {
                "round": value,
                "status": "passed",
                "bootstrap_endpoint_count": 2,
                "direct_sql_endpoint_count": 2,
                "alive_joined_frontend_count": 2,
                "master_count": 1,
                "table_date_check_count": 9,
            }
            for value in range(1, 4)
        ],
        "failures": [],
    }
    paths = {
        "source": tmp_path / "source.json",
        "task17": tmp_path / "task17.json",
        "doris": tmp_path / "doris.json",
    }
    _write_json(paths["source"], source)
    _write_json(paths["task17"], task17)
    _write_json(paths["doris"], doris)
    repo_state = {
        "branch": "main",
        "head": EXECUTION_REVISION,
        "origin_main": EXECUTION_REVISION,
        "clean": True,
        "semantic_diff_paths": [],
        "heavy_processes": [],
    }
    resume_tests = {
        "status": "passed",
        "returncode": 0,
        "summary": "59 passed",
        "test_files": [
            "test_formal_panel_runner.py",
            "test_intraday_label_pipeline.py",
            "test_run_formal_panel.py",
        ],
    }
    return {
        "paths": paths,
        "repo_state": repo_state,
        "resume_tests": resume_tests,
    }


def _build(module, fixture: dict[str, object]):
    paths = fixture["paths"]
    return module.build_resume_readiness(
        business_revision=BUSINESS_REVISION,
        execution_revision=EXECUTION_REVISION,
        source_evidence_path=paths["source"],
        task17_readiness_path=paths["task17"],
        doris_recovery_evidence_path=paths["doris"],
        repo_root=REPO_ROOT,
        repo_state=fixture["repo_state"],
        resume_test_evidence=fixture["resume_tests"],
        expected_task17_sha256=None,
    )


def test_resume_readiness_accepts_all_evidence(tmp_path: Path) -> None:
    module = _module()
    fixture = _fixture(tmp_path)

    readiness = _build(module, fixture)

    assert readiness["schema_version"] == "intraday_resume_readiness_v1"
    assert readiness["status"] == "passed"
    assert readiness["ready"] is True
    assert readiness["business_revision"] == BUSINESS_REVISION
    assert readiness["execution_revision"] == EXECUTION_REVISION
    assert readiness["reused_date_count"] == 41
    assert readiness["missing_date_count"] == 19
    assert readiness["semantic_diff_empty"] is True
    assert readiness["semantic_diff"] == {"status": "passed", "paths": []}
    assert readiness["task17"]["check_count"] == 24
    assert readiness["doris_recovery"]["round_count"] == 3
    assert readiness["failures"] == []


@pytest.mark.parametrize(
    ("target", "mutation", "expected_failure"),
    [
        (
            "task17",
            lambda value: value["checks"].update({"check_00": False}),
            "task17_readiness_contract_failed",
        ),
        (
            "source",
            lambda value: value.update({"missing_date_count": 18}),
            "source_evidence_contract_failed",
        ),
        (
            "doris",
            lambda value: value["rounds"].pop(),
            "doris_recovery_contract_failed",
        ),
    ],
)
def test_resume_readiness_fails_closed_on_artifact_mutation(
    tmp_path: Path,
    target: str,
    mutation,
    expected_failure: str,
) -> None:
    module = _module()
    fixture = _fixture(tmp_path)
    path = fixture["paths"][target]
    payload = json.loads(path.read_text(encoding="utf-8"))
    mutation(payload)
    _write_json(path, payload)

    readiness = _build(module, fixture)

    assert readiness["status"] == "failed"
    assert readiness["ready"] is False
    assert expected_failure in readiness["failures"]


def test_resume_readiness_rejects_repo_diff_heavy_task_and_tests(
    tmp_path: Path,
) -> None:
    module = _module()
    fixture = _fixture(tmp_path)
    fixture["repo_state"]["semantic_diff_paths"] = [
        "scripts/run_formal_panel.py"
    ]
    fixture["repo_state"]["heavy_processes"] = ["run_guarded.py"]
    fixture["resume_tests"]["status"] = "failed"
    fixture["resume_tests"]["returncode"] = 1

    readiness = _build(module, fixture)

    assert "semantic_diff_not_empty" in readiness["failures"]
    assert "heavy_task_running" in readiness["failures"]
    assert "resume_tests_failed" in readiness["failures"]


def test_resume_readiness_enforces_exact_task17_sha(tmp_path: Path) -> None:
    module = _module()
    fixture = _fixture(tmp_path)
    paths = fixture["paths"]

    readiness = module.build_resume_readiness(
        business_revision=BUSINESS_REVISION,
        execution_revision=EXECUTION_REVISION,
        source_evidence_path=paths["source"],
        task17_readiness_path=paths["task17"],
        doris_recovery_evidence_path=paths["doris"],
        repo_root=REPO_ROOT,
        repo_state=fixture["repo_state"],
        resume_test_evidence=fixture["resume_tests"],
        expected_task17_sha256=TASK17_SHA256,
    )

    assert "task17_readiness_sha256_mismatch" in readiness["failures"]


def test_resume_readiness_report_renders_exception_scope(
    tmp_path: Path,
) -> None:
    module = _module()
    readiness = _build(module, _fixture(tmp_path))

    report = module.render_report(readiness)

    assert "Resume Readiness: PASSED" in report
    assert "41" in report
    assert "19" in report
    assert "externally observed" in report
    assert "not independently verified" in report


def test_repo_probe_attests_exact_intraday_label_compatibility_patch(
    monkeypatch,
) -> None:
    module = _module()
    real_run = module.subprocess.run

    def portable_run(command, *args, **kwargs):
        if command[0] == "pgrep":
            return module.subprocess.CompletedProcess(command, 1, "", "")
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", portable_run)
    execution_revision = "e" * 40
    compatibility_path = (
        "因子/algobench/src/algobench/intraday_labels.py"
    )

    def fake_git(repo_root, *args, **kwargs):
        del repo_root, kwargs
        if args[0] == "diff":
            stdout = "\n".join(
                (
                    "因子/algobench/src/algobench/"
                    "formal_quote_tick_daily_validation.py",
                    "因子/algobench/src/algobench/"
                    "formal_quote_tick_evidence.py",
                    compatibility_path,
                )
            )
        elif args == (
            "rev-parse",
            f"{BUSINESS_REVISION}:{compatibility_path}",
        ):
            stdout = "dac19d66cc85096d40682261b6ccb23b8db99099"
        elif args == (
            "rev-parse",
            f"{execution_revision}:{compatibility_path}",
        ):
            stdout = "31a46d2c182af788207d0f7595e9a4d17d905756"
        elif args == ("branch", "--show-current"):
            stdout = "main"
        elif args in (
            ("rev-parse", "HEAD"),
            ("rev-parse", "origin/main"),
        ):
            stdout = execution_revision
        elif args == ("status", "--porcelain"):
            stdout = ""
        else:
            raise AssertionError(args)
        return module.subprocess.CompletedProcess(args, 0, stdout, "")

    monkeypatch.setattr(module, "_git", fake_git)

    state = module._probe_repo(
        REPO_ROOT,
        BUSINESS_REVISION,
        execution_revision,
    )

    assert (
        compatibility_path
        not in state["semantic_diff_paths"]
    )
    assert state["input_compatibility_patch"] == {
        "path": "因子/algobench/src/algobench/intraday_labels.py",
        "status": "passed",
        "business_blob": "dac19d66cc85096d40682261b6ccb23b8db99099",
        "execution_blob": "31a46d2c182af788207d0f7595e9a4d17d905756",
    }
