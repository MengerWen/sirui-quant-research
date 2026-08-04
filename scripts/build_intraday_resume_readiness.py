#!/usr/bin/env python3
"""Aggregate fail-closed readiness evidence for the intraday continuation."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Mapping, Sequence
import uuid


SCHEMA_VERSION = "intraday_resume_readiness_v1"
BUSINESS_SHA = "a429f9f99b2e5a1475ea39d9529f64003461b423"
TASK17_SHA256 = (
    "a6f05eee55a5677b6433dcdc9b4deaa9114b420b23fbbe036e890f59daa28369"
)
EXPECTED_HASHES = {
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
}
SEMANTIC_PATHS = (
    "因子/algobench/src",
    "因子/clusterlob/src",
    "因子/factor_lab/src",
    "因子/lowlat/src",
    "lv2_snapshot_workspace/src",
    "因子/algobench/configs/formal_logic_intraday_feasibility_2026q2_v4.yaml",
    "因子/algobench/configs/formal_evaluation_intraday_2026q2_v1.yaml",
    "PLAN/factor_preregister_2026q2_intraday_feasibility_v4.yaml",
    "scripts/run_formal_panel.py",
    "scripts/evaluate_formal_factors.py",
    "scripts/validate_intraday_study_outputs.py",
    "scripts/record_intraday_evaluation_stage.py",
)
RESUME_TEST_FILES = (
    "因子/algobench/tests/test_formal_panel_runner.py",
    "因子/algobench/tests/test_intraday_label_pipeline.py",
    "因子/algobench/tests/test_run_formal_panel.py",
)
SHA40 = re.compile(r"^[0-9a-f]{40}$")
INTRADAY_LABEL_COMPATIBILITY_PATH = (
    "因子/algobench/src/algobench/intraday_labels.py"
)
INTRADAY_LABEL_COMPATIBILITY_BLOBS = {
    "business": "dac19d66cc85096d40682261b6ccb23b8db99099",
    "execution": "31a46d2c182af788207d0f7595e9a4d17d905756",
}


def _json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _atomic_json(path: Path, payload: Mapping[str, Any]) -> None:
    _atomic_text(
        path,
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
    )


def _git(
    repo_root: Path,
    *args: str,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo_root,
        check=check,
        capture_output=True,
        text=True,
    )


def _probe_repo(
    repo_root: Path,
    business_revision: str,
    execution_revision: str,
) -> dict[str, Any]:
    semantic = _git(
        repo_root,
        "diff",
        "--name-only",
        business_revision,
        execution_revision,
        "--",
        *SEMANTIC_PATHS,
    ).stdout.splitlines()
    compatibility_patch = {
        "path": INTRADAY_LABEL_COMPATIBILITY_PATH,
        "status": "not_applied",
        "business_blob": None,
        "execution_blob": None,
    }
    if INTRADAY_LABEL_COMPATIBILITY_PATH in semantic:
        business_blob = _git(
            repo_root,
            "rev-parse",
            f"{business_revision}:{INTRADAY_LABEL_COMPATIBILITY_PATH}",
        ).stdout.strip()
        execution_blob = _git(
            repo_root,
            "rev-parse",
            f"{execution_revision}:{INTRADAY_LABEL_COMPATIBILITY_PATH}",
        ).stdout.strip()
        compatibility_patch = {
            "path": INTRADAY_LABEL_COMPATIBILITY_PATH,
            "status": (
                "passed"
                if business_blob
                == INTRADAY_LABEL_COMPATIBILITY_BLOBS["business"]
                and execution_blob
                == INTRADAY_LABEL_COMPATIBILITY_BLOBS["execution"]
                else "failed"
            ),
            "business_blob": business_blob,
            "execution_blob": execution_blob,
        }
        if compatibility_patch["status"] == "passed":
            semantic = [
                path
                for path in semantic
                if path != INTRADAY_LABEL_COMPATIBILITY_PATH
            ]
    process = subprocess.run(
        [
            "pgrep",
            "-af",
            (
                "run_formal_panel|run_guarded|intraday_feasibility_resume|"
                "evaluate_formal_factors|validate_intraday_study_outputs"
            ),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    return {
        "branch": _git(repo_root, "branch", "--show-current").stdout.strip(),
        "head": _git(repo_root, "rev-parse", "HEAD").stdout.strip(),
        "origin_main": _git(
            repo_root, "rev-parse", "origin/main"
        ).stdout.strip(),
        "clean": not bool(
            _git(repo_root, "status", "--porcelain").stdout.strip()
        ),
        "semantic_diff_paths": sorted(filter(None, semantic)),
        "input_compatibility_patch": compatibility_patch,
        "heavy_processes": [
            line
            for line in process.stdout.splitlines()
            if line.strip() and "pgrep -af" not in line
        ],
    }


def _run_resume_tests(repo_root: Path) -> dict[str, Any]:
    command = [sys.executable, "-m", "pytest", *RESUME_TEST_FILES, "-q"]
    completed = subprocess.run(
        command,
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
    )
    output = "\n".join(
        part.strip()
        for part in (completed.stdout, completed.stderr)
        if part.strip()
    )
    return {
        "status": "passed" if completed.returncode == 0 else "failed",
        "returncode": completed.returncode,
        "summary": "\n".join(output.splitlines()[-10:]),
        "test_files": list(RESUME_TEST_FILES),
    }


def _doris_contract(rounds: object) -> bool:
    return (
        isinstance(rounds, list)
        and len(rounds) == 3
        and [row.get("round") for row in rounds if isinstance(row, Mapping)]
        == [1, 2, 3]
        and all(
            isinstance(row, Mapping)
            and row.get("status") == "passed"
            and row.get("bootstrap_endpoint_count") == 2
            and row.get("direct_sql_endpoint_count") == 2
            and row.get("alive_joined_frontend_count") == 2
            and row.get("master_count") == 1
            and row.get("table_date_check_count") == 9
            for row in rounds
        )
    )


def build_resume_readiness(
    *,
    business_revision: str,
    execution_revision: str,
    source_evidence_path: Path,
    task17_readiness_path: Path,
    doris_recovery_evidence_path: Path,
    repo_root: Path,
    repo_state: Mapping[str, Any] | None = None,
    resume_test_evidence: Mapping[str, Any] | None = None,
    expected_task17_sha256: str | None = TASK17_SHA256,
) -> dict[str, Any]:
    failures: list[str] = []
    repo_root = Path(repo_root).resolve()
    source_path = Path(source_evidence_path).resolve()
    task17_path = Path(task17_readiness_path).resolve()
    doris_path = Path(doris_recovery_evidence_path).resolve()
    if business_revision != BUSINESS_SHA:
        failures.append("business_revision_mismatch")
    if not SHA40.fullmatch(execution_revision):
        failures.append("execution_revision_invalid")
    try:
        source = _json(source_path)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        source = {}
        failures.append("source_evidence_unreadable")
    try:
        task17 = _json(task17_path)
        task17_sha = _sha256(task17_path)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        task17 = {}
        task17_sha = None
        failures.append("task17_readiness_unreadable")
    try:
        doris = _json(doris_path)
        doris_sha = _sha256(doris_path)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        doris = {}
        doris_sha = None
        failures.append("doris_recovery_evidence_unreadable")

    root_cause = source.get("root_cause")
    if (
        source.get("schema_version")
        != "intraday_resume_source_evidence_v1"
        or source.get("status") != "passed"
        or source.get("business_revision") != business_revision
        or source.get("reused_date_count") != 41
        or source.get("missing_date_count") != 19
        or len(source.get("expected_dates", [])) != 60
        or len(source.get("reused_dates", [])) != 41
        or len(source.get("missing_dates", [])) != 19
        or source.get("source_hot_empty") is not True
        or source.get("evaluation_not_started") is not True
        or source.get("validation_not_started") is not True
        or source.get("failures") != []
        or not isinstance(root_cause, Mapping)
        or root_cause.get("verification")
        != "externally_observed_not_independently_verified_in_source_logs"
        or root_cause.get("approved_exception") is not True
        or root_cause.get("claim_as_source_native_evidence") is not False
    ):
        failures.append("source_evidence_contract_failed")

    checks = task17.get("checks")
    hashes = task17.get("hashes")
    evaluation = task17.get("evaluation")
    if (
        task17.get("schema_version") != "intraday_task17_readiness_v2"
        or task17.get("status") != "passed"
        or task17.get("ready") is not True
        or task17.get("business_revision") != business_revision
        or not isinstance(checks, Mapping)
        or len(checks) != 24
        or not all(value is True for value in checks.values())
        or task17.get("failures") != []
        or not isinstance(hashes, Mapping)
        or any(hashes.get(key) != value for key, value in EXPECTED_HASHES.items())
        or not isinstance(evaluation, Mapping)
        or evaluation.get("automatic_retain_reject") is not False
        or evaluation.get("start") != "2026-04-01"
        or evaluation.get("end") != "2026-06-30"
        or evaluation.get("evaluation_id")
        != "intraday_open3m_vwap0944_0945_v1"
    ):
        failures.append("task17_readiness_contract_failed")
    if (
        expected_task17_sha256 is not None
        and task17_sha != expected_task17_sha256
    ):
        failures.append("task17_readiness_sha256_mismatch")

    rounds = doris.get("rounds")
    if (
        doris.get("schema_version") != "doris_recovery_evidence_v1"
        or doris.get("status") != "passed"
        or doris.get("probe_contract")
        != "doris_4_bootstrap_code_plus_direct_fe_sql_v1"
        or doris.get("failures") != []
        or not _doris_contract(rounds)
    ):
        failures.append("doris_recovery_contract_failed")

    try:
        observed_repo = (
            dict(repo_state)
            if repo_state is not None
            else _probe_repo(
                repo_root, business_revision, execution_revision
            )
        )
    except (OSError, subprocess.SubprocessError):
        observed_repo = {}
        failures.append("server_repo_probe_failed")
    semantic_paths = list(observed_repo.get("semantic_diff_paths", []))
    if (
        observed_repo.get("branch") != "main"
        or observed_repo.get("head") != execution_revision
        or observed_repo.get("origin_main") != execution_revision
        or observed_repo.get("clean") is not True
    ):
        failures.append("server_checkout_contract_failed")
    if semantic_paths:
        failures.append("semantic_diff_not_empty")
    heavy = list(observed_repo.get("heavy_processes", []))
    if heavy:
        failures.append("heavy_task_running")

    tests = (
        dict(resume_test_evidence)
        if resume_test_evidence is not None
        else _run_resume_tests(repo_root)
    )
    if tests.get("status") != "passed" or tests.get("returncode") != 0:
        failures.append("resume_tests_failed")

    failures = sorted(set(failures))
    return {
        "schema_version": SCHEMA_VERSION,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "passed" if not failures else "failed",
        "ready": not failures,
        "business_revision": business_revision,
        "execution_revision": execution_revision,
        "reused_date_count": int(source.get("reused_date_count", 0)),
        "missing_date_count": int(source.get("missing_date_count", 0)),
        "semantic_diff_empty": not semantic_paths,
        "semantic_diff": {
            "status": "passed" if not semantic_paths else "failed",
            "paths": semantic_paths,
        },
        "input_compatibility_patch": observed_repo.get(
            "input_compatibility_patch",
            {
                "path": INTRADAY_LABEL_COMPATIBILITY_PATH,
                "status": "not_observed",
                "business_blob": None,
                "execution_blob": None,
            },
        ),
        "source_evidence": {
            "path": str(source_path),
            "sha256": _sha256(source_path) if source_path.is_file() else None,
            "status": source.get("status"),
            "root_cause": root_cause,
        },
        "task17": {
            "path": str(task17_path),
            "sha256": task17_sha,
            "expected_sha256": expected_task17_sha256,
            "status": task17.get("status"),
            "check_count": len(checks) if isinstance(checks, Mapping) else 0,
            "hashes": hashes,
        },
        "doris_recovery": {
            "path": str(doris_path),
            "sha256": doris_sha,
            "status": doris.get("status"),
            "probe_contract": doris.get("probe_contract"),
            "round_count": len(rounds) if isinstance(rounds, list) else 0,
            "rounds": rounds,
        },
        "resume_tests": tests,
        "server": {
            "branch": observed_repo.get("branch"),
            "head": observed_repo.get("head"),
            "origin_main": observed_repo.get("origin_main"),
            "clean": observed_repo.get("clean"),
            "heavy_processes": heavy,
        },
        "config_hashes": hashes,
        "failures": failures,
    }


def render_report(payload: Mapping[str, Any]) -> str:
    passed = payload.get("ready") is True
    source = payload.get("source_evidence", {})
    root_cause = (
        source.get("root_cause") if isinstance(source, Mapping) else {}
    )
    failures = payload.get("failures", [])
    lines = [
        f"# Resume Readiness: {'PASSED' if passed else 'FAILED'}",
        "",
        f"- Business revision: `{payload.get('business_revision')}`",
        f"- Execution revision: `{payload.get('execution_revision')}`",
        f"- Reused dates: {payload.get('reused_date_count')}",
        f"- Missing dates to process: {payload.get('missing_date_count')}",
        f"- Semantic diff empty: {payload.get('semantic_diff_empty')}",
        (
            "- Doris recovery rounds: "
            f"{payload.get('doris_recovery', {}).get('round_count')}"
        ),
        "",
        "## Root-cause evidence scope",
        "",
        (
            "The historical Doris cause is externally observed and not "
            "independently verified in the original source logs. "
            f"Approved exception: {root_cause.get('approved_exception')}."
        ),
        "",
        "## Failures",
        "",
    ]
    lines.extend(
        [f"- {failure}" for failure in failures]
        if failures
        else ["- None"]
    )
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--business-revision", required=True)
    parser.add_argument("--execution-revision", required=True)
    parser.add_argument("--source-evidence", type=Path, required=True)
    parser.add_argument("--task17-readiness", type=Path, required=True)
    parser.add_argument(
        "--doris-recovery-evidence", type=Path, required=True
    )
    parser.add_argument("--json-output", type=Path, required=True)
    parser.add_argument("--report-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo_root = Path(__file__).resolve().parents[1]
    payload = build_resume_readiness(
        business_revision=args.business_revision,
        execution_revision=args.execution_revision,
        source_evidence_path=args.source_evidence,
        task17_readiness_path=args.task17_readiness,
        doris_recovery_evidence_path=args.doris_recovery_evidence,
        repo_root=repo_root,
    )
    _atomic_json(args.json_output.resolve(), payload)
    _atomic_text(args.report_output.resolve(), render_report(payload))
    print(
        json.dumps(
            {
                "status": payload["status"],
                "ready": payload["ready"],
                "failure_count": len(payload["failures"]),
            },
            sort_keys=True,
        )
    )
    return 0 if payload["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
