#!/usr/bin/env python3
"""Build the fail-closed Task 17 readiness decision from immutable evidence."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence
import uuid

import yaml


SCHEMA_VERSION = "intraday_task17_readiness_v1"
EXPECTED_EVALUATION_ID = "intraday_open3m_vwap0944_0945_v1"
EXPECTED_EVALUATION_DATES = ("2026-04-01", "2026-06-30")
EXPECTED_PAIR_SCHEMA = "pair_candidates_v4"
EXPECTED_GATE_SCHEMA = "candidate_gate_calibration_v2"
EXPECTED_FROZEN_SCHEMA = "formal_kernel_params_intraday_gate_v3"
EXPECTED_PRICE_SEMANTICS = "normalized_quote_tick_v1"


def _json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"JSON object required: {path}")
    return payload


def _yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(path)
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"YAML mapping required: {path}")
    return payload


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree_sha256(root: Path) -> str:
    if root.is_file():
        return _sha256(root)
    if not root.is_dir():
        raise FileNotFoundError(root)
    digest = hashlib.sha256()
    for path in sorted(value for value in root.rglob("*") if value.is_file()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(_sha256(path).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def _result(root: Path, *, expected_task: str) -> dict[str, Any]:
    path = root / "INTRADAY_FEASIBILITY_RESULT.json"
    result = _json(path)
    if result.get("task") != expected_task:
        raise ValueError(f"unexpected task result at {path}")
    return result


def _passed_result(result: Mapping[str, Any]) -> bool:
    return (
        result.get("status") == "completed"
        and result.get("business_status") == "completed"
        and result.get("acceptance_status") == "passed"
        and not result.get("acceptance_failures")
    )


def _evaluation_ids(document: Mapping[str, Any]) -> list[str]:
    rows = document.get("evaluations", ())
    if not isinstance(rows, list):
        return []
    return [
        str(value.get("id", value.get("evaluation_id", "")))
        for value in rows
        if isinstance(value, Mapping)
    ]


def _result_identity(result: Mapping[str, Any]) -> dict[str, Any]:
    frozen_gate = result.get("candidate_gate")
    return {
        "business_revision": result.get("business_revision"),
        "study_config_sha256": result.get("study_config_sha256"),
        "frozen_parameters_sha256": result.get(
            "frozen_parameters_sha256"
        ),
        "pair_schema": result.get("pair_schema"),
        "frozen_parameter_identity": result.get(
            "frozen_parameter_identity"
        ),
        "candidate_gate": (
            dict(frozen_gate) if isinstance(frozen_gate, Mapping) else None
        ),
    }


def build_readiness(
    *,
    task16_left_root: str | Path,
    task16_right_root: str | Path,
    task16_comparison: str | Path,
    evaluation_smoke_root: str | Path,
    frozen_parameters_root: str | Path,
    study_config: str | Path,
    evaluation_config: str | Path,
    registry: str | Path,
) -> dict[str, Any]:
    left_root = Path(task16_left_root).expanduser().resolve()
    right_root = Path(task16_right_root).expanduser().resolve()
    smoke_root = Path(evaluation_smoke_root).expanduser().resolve()
    frozen_root = Path(frozen_parameters_root).expanduser().resolve()
    study_path = Path(study_config).expanduser().resolve()
    evaluation_path = Path(evaluation_config).expanduser().resolve()
    registry_path = Path(registry).expanduser().resolve()
    comparison_path = Path(task16_comparison).expanduser().resolve()
    left = _result(left_root, expected_task="frozen_single_day")
    right = _result(right_root, expected_task="frozen_single_day")
    smoke = _result(smoke_root, expected_task="evaluation_smoke")
    comparison = _json(comparison_path)
    study = _yaml(study_path)
    evaluation = _yaml(evaluation_path)
    frozen_candidates = (
        frozen_root if frozen_root.is_file() else frozen_root / "parameters.yaml",
        frozen_root
        / "calibration"
        / "open3m_v1"
        / "parameters"
        / "params_frozen.yaml",
    )
    frozen_path = next(
        (path for path in frozen_candidates if path.is_file()),
        frozen_candidates[0],
    )
    frozen = _yaml(frozen_path)
    frozen_tree_hash = _tree_sha256(frozen_root)
    result_revisions = {
        str(value.get("business_revision", "")) for value in (left, right, smoke)
    }
    study_hash = _sha256(study_path)
    result_study_hashes = {
        str(value.get("study_config_sha256", "")) for value in (left, right, smoke)
    }
    result_frozen_hashes = {
        str(value.get("frozen_parameters_sha256", ""))
        for value in (left, right, smoke)
    }
    result_identities = [
        _result_identity(value) for value in (left, right, smoke)
    ]
    identity_hashes = {
        hashlib.sha256(
            json.dumps(
                value,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        for value in result_identities
    }
    binding = study.get("frozen_parameter_binding")
    evaluation_phase = study.get("evaluation")
    frozen_provenance = frozen.get("provenance")
    frozen_candidate_hash = (
        frozen_provenance.get("candidate_hash")
        if isinstance(frozen_provenance, Mapping)
        else None
    )
    result_frozen_identity = result_identities[0].get(
        "frozen_parameter_identity"
    )
    comparison_artifacts = (
        comparison.get("left_artifacts"),
        comparison.get("right_artifacts"),
    )
    expected_result_hashes = (
        _sha256(left_root / "INTRADAY_FEASIBILITY_RESULT.json"),
        _sha256(right_root / "INTRADAY_FEASIBILITY_RESULT.json"),
    )
    checks = {
        "task16_left_passed": _passed_result(left),
        "task16_right_passed": _passed_result(right),
        "task16_comparison_passed": comparison.get("status") == "passed",
        "evaluation_smoke_passed": _passed_result(smoke),
        "revision_identity": len(result_revisions) == 1
        and next(iter(result_revisions), "") != "",
        "study_hash_identity": result_study_hashes == {study_hash},
        "frozen_hash_identity": result_frozen_hashes == {frozen_tree_hash},
        "task16_and_smoke_business_identity": len(identity_hashes) == 1,
        "comparison_input_identity": all(
            isinstance(artifact, Mapping)
            and artifact.get("result_sha256") == expected
            for artifact, expected in zip(
                comparison_artifacts,
                expected_result_hashes,
                strict=True,
            )
        ),
        "study_version_contract": (
            study.get("study_id")
            == "formal_logic_intraday_feasibility_2026q2_v3"
            and study.get("pair_schema") == EXPECTED_PAIR_SCHEMA
            and study.get("candidate_gate_schema") == EXPECTED_GATE_SCHEMA
            and study.get("frozen_parameter_schema") == EXPECTED_FROZEN_SCHEMA
            and study.get("price_unit_semantics")
            == EXPECTED_PRICE_SEMANTICS
        ),
        "frozen_binding_complete": (
            isinstance(binding, Mapping)
            and binding.get("schema_version")
            == "intraday_candidate_gate_binding_v2"
            and binding.get("status") == "frozen"
        ),
        "frozen_bundle_contract": (
            frozen.get("schema_version") == EXPECTED_FROZEN_SCHEMA
            and frozen.get("pair_schema") == EXPECTED_PAIR_SCHEMA
            and frozen.get("candidate_gate_schema") == EXPECTED_GATE_SCHEMA
            and frozen.get("price_unit_semantics")
            == EXPECTED_PRICE_SEMANTICS
        ),
        "frozen_evidence_contract": (
            isinstance(frozen_provenance, Mapping)
            and isinstance(result_frozen_identity, Mapping)
            and frozen_candidate_hash
            == result_frozen_identity.get("candidate_hash")
            and bool(frozen_provenance.get("gate_report_sha256"))
            and bool(
                frozen_provenance.get("candidate_gate_matrix_sha256")
            )
            and frozen.get("quote_metadata_hashes")
            == result_frozen_identity.get("quote_metadata_hashes")
        ),
        "evaluation_date_contract": (
            isinstance(evaluation_phase, Mapping)
            and (
                evaluation_phase.get("start"),
                evaluation_phase.get("end"),
            )
            == EXPECTED_EVALUATION_DATES
        ),
        "evaluation_id_contract": (
            study.get("evaluation_ids") == [EXPECTED_EVALUATION_ID]
            and _evaluation_ids(evaluation) == [EXPECTED_EVALUATION_ID]
        ),
        "automatic_retain_reject_disabled": (
            study.get("automatic_retain_reject") is False
        ),
        "formal_evaluation_not_started": not (
            smoke_root / "evaluations" / f"evaluation={EXPECTED_EVALUATION_ID}"
        ).exists(),
    }
    failures = sorted(name for name, passed in checks.items() if not passed)
    revision = next(iter(result_revisions)) if len(result_revisions) == 1 else None
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "passed" if not failures else "failed",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "failures": failures,
        "checks": checks,
        "business_revision": revision,
        "evaluation": {
            "evaluation_id": EXPECTED_EVALUATION_ID,
            "start": EXPECTED_EVALUATION_DATES[0],
            "end": EXPECTED_EVALUATION_DATES[1],
            "automatic_retain_reject": False,
        },
        "hashes": {
            "study_config_sha256": study_hash,
            "evaluation_config_sha256": _sha256(evaluation_path),
            "registry_sha256": _sha256(registry_path),
            "frozen_parameters_sha256": frozen_tree_hash,
            "frozen_parameter_file_sha256": _sha256(frozen_path),
            "task16_comparison_sha256": _sha256(comparison_path),
            "task16_left_result_sha256": _sha256(
                left_root / "INTRADAY_FEASIBILITY_RESULT.json"
            ),
            "task16_right_result_sha256": _sha256(
                right_root / "INTRADAY_FEASIBILITY_RESULT.json"
            ),
            "evaluation_smoke_result_sha256": _sha256(
                smoke_root / "INTRADAY_FEASIBILITY_RESULT.json"
            ),
        },
        "artifacts": {
            "task16_left_root": str(left_root),
            "task16_right_root": str(right_root),
            "task16_comparison": str(comparison_path),
            "evaluation_smoke_root": str(smoke_root),
            "frozen_parameters_root": str(frozen_root),
            "frozen_parameter_file": str(frozen_path),
            "study_config": str(study_path),
            "evaluation_config": str(evaluation_path),
            "registry": str(registry_path),
        },
    }


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _report(payload: Mapping[str, Any]) -> str:
    checks = payload["checks"]
    lines = [
        "# Task 17 Readiness",
        "",
        f"- Status: **{payload['status']}**",
        f"- Business revision: `{payload.get('business_revision')}`",
        (
            "- Evaluation: "
            f"`{payload['evaluation']['start']}` through "
            f"`{payload['evaluation']['end']}`"
        ),
        "- Automatic retain/reject: **disabled**",
        "",
        "## Checks",
        "",
        *[
            f"- {'PASS' if passed else 'FAIL'} — `{name}`"
            for name, passed in sorted(checks.items())
        ],
        "",
        "## Hashes",
        "",
        *[
            f"- `{name}`: `{value}`"
            for name, value in sorted(payload["hashes"].items())
        ],
        "",
    ]
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task16-left-root", type=Path, required=True)
    parser.add_argument("--task16-right-root", type=Path, required=True)
    parser.add_argument("--task16-comparison", type=Path, required=True)
    parser.add_argument("--evaluation-smoke-root", type=Path, required=True)
    parser.add_argument("--frozen-parameters-root", type=Path, required=True)
    parser.add_argument("--study-config", type=Path, required=True)
    parser.add_argument("--evaluation-config", type=Path, required=True)
    parser.add_argument("--registry", type=Path, required=True)
    parser.add_argument("--json-output", type=Path, required=True)
    parser.add_argument("--report-output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = build_readiness(
        task16_left_root=args.task16_left_root,
        task16_right_root=args.task16_right_root,
        task16_comparison=args.task16_comparison,
        evaluation_smoke_root=args.evaluation_smoke_root,
        frozen_parameters_root=args.frozen_parameters_root,
        study_config=args.study_config,
        evaluation_config=args.evaluation_config,
        registry=args.registry,
    )
    _atomic_text(
        args.json_output.expanduser().resolve(),
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n",
    )
    _atomic_text(args.report_output.expanduser().resolve(), _report(payload))
    print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
    return 0 if payload["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
