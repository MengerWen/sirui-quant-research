#!/usr/bin/env python3
"""Build the fail-closed Task 17 readiness decision from immutable evidence."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Mapping, Sequence
import uuid

import yaml


SCHEMA_VERSION = "intraday_task17_readiness_v2"
EXPECTED_EVALUATION_ID = "intraday_open3m_vwap0944_0945_v1"
EXPECTED_EVALUATION_DATES = ("2026-04-01", "2026-06-30")
EXPECTED_STUDY_ID = "formal_logic_intraday_feasibility_2026q2_v4"
EXPECTED_PAIR_SCHEMA = "pair_candidates_v5"
EXPECTED_POLICY_SCHEMA = "fixed_candidate_policy_v1"
EXPECTED_FROZEN_SCHEMA = "formal_kernel_params_intraday_fixed_policy_v1"
EXPECTED_PRICE_UNIT_SEMANTICS = "normalized_quote_tick_v1"
EXPECTED_PRICE_SEMANTICS = "continuous_price_no_hard_gate_v1"
EXPECTED_BINDING_SCHEMA = "intraday_fixed_candidate_policy_binding_v1"
EXPECTED_COMPARISON_SCHEMA = "intraday_frozen_single_day_comparison_v2"
SHA256 = re.compile(r"^[0-9a-f]{64}$")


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


def _collect_named_sha256(value: object, names: set[str]) -> list[str]:
    values: set[str] = set()
    if isinstance(value, Mapping):
        for raw_name, child in value.items():
            name = str(raw_name)
            if (
                name in names
                and isinstance(child, str)
                and SHA256.fullmatch(child)
            ):
                values.add(child)
            values.update(_collect_named_sha256(child, names))
    elif isinstance(value, (list, tuple)):
        for child in value:
            values.update(_collect_named_sha256(child, names))
    return sorted(values)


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
        and result.get("acceptance_failures") == []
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


def _fixed_policy_contract(result: Mapping[str, Any]) -> bool:
    policy = result.get("candidate_policy")
    argv = result.get("actual_argv")
    return (
        result.get("pair_schema") == EXPECTED_PAIR_SCHEMA
        and isinstance(policy, Mapping)
        and policy.get("schema_version") == EXPECTED_POLICY_SCHEMA
        and isinstance(policy.get("policy_hash"), str)
        and SHA256.fullmatch(str(policy.get("policy_hash"))) is not None
        and policy.get("quantity_gate_fraction") == 0.10
        and policy.get("ordinary_price_hard_gate") is False
        and policy.get("price_semantics_version") == EXPECTED_PRICE_SEMANTICS
        and isinstance(argv, list)
        and "--no-resume" in argv
        and "--resume" not in argv
    )


def _fixed_artifact_contract(
    result: Mapping[str, Any],
    *,
    require_kernels: bool,
) -> bool:
    evidence = result.get("fixed_policy_artifacts")
    if not isinstance(evidence, Mapping) or evidence.get("status") != "passed":
        return False
    report = evidence.get("fixed_policy_report")
    if (
        not isinstance(report, Mapping)
        or report.get("schema_version") != "fixed_candidate_policy_report_v1"
        or report.get("acceptance_status") != "passed"
        or report.get("acceptance_failures") != []
        or report.get("ordinary_price_hard_gate") is not False
        or report.get("quantity_gate_fraction") != 0.10
    ):
        return False
    if not require_kernels:
        return True
    kernels = evidence.get("kernel_scales")
    return (
        isinstance(kernels, Mapping)
        and kernels.get("schema_version")
        == "formal_kernel_scales_intraday_fixed_policy_v1"
        and kernels.get("acceptance_status") == "passed"
        and kernels.get("acceptance_failures") == []
        and kernels.get("stability_status") == "passed"
        and kernels.get("candidate_policy_hash")
        == report.get("candidate_policy_hash")
        and isinstance(kernels.get("scales"), Mapping)
        and len(kernels["scales"]) == 6
        and all(
            isinstance(value, Mapping)
            and int(value.get("positive_sample_count", 0)) > 0
            for value in kernels["scales"].values()
        )
    )


def _runtime_identity(result: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "business_revision": result.get("business_revision"),
        "study_config_sha256": result.get("study_config_sha256"),
        "frozen_parameters_sha256": result.get("frozen_parameters_sha256"),
        "pair_schema": result.get("pair_schema"),
        "candidate_policy": result.get("candidate_policy"),
        "frozen_parameter_identity": result.get("frozen_parameter_identity"),
    }


def build_readiness(
    *,
    task14_root: str | Path,
    task15_root: str | Path,
    task16_left_root: str | Path,
    task16_right_root: str | Path,
    task16_comparison: str | Path,
    evaluation_smoke_root: str | Path,
    frozen_parameters_root: str | Path,
    study_config: str | Path,
    evaluation_config: str | Path,
    registry: str | Path,
) -> dict[str, Any]:
    roots = {
        "task14": Path(task14_root).expanduser().resolve(),
        "task15": Path(task15_root).expanduser().resolve(),
        "task16_left": Path(task16_left_root).expanduser().resolve(),
        "task16_right": Path(task16_right_root).expanduser().resolve(),
        "evaluation_smoke": Path(evaluation_smoke_root).expanduser().resolve(),
    }
    results = {
        "task14": _result(
            roots["task14"], expected_task="single_day_fixed_policy"
        ),
        "task15": _result(
            roots["task15"], expected_task="five_day_kernel_calibration"
        ),
        "task16_left": _result(
            roots["task16_left"], expected_task="frozen_single_day"
        ),
        "task16_right": _result(
            roots["task16_right"], expected_task="frozen_single_day"
        ),
        "evaluation_smoke": _result(
            roots["evaluation_smoke"], expected_task="evaluation_smoke"
        ),
    }
    frozen_root = Path(frozen_parameters_root).expanduser().resolve()
    study_path = Path(study_config).expanduser().resolve()
    evaluation_path = Path(evaluation_config).expanduser().resolve()
    registry_path = Path(registry).expanduser().resolve()
    comparison_path = Path(task16_comparison).expanduser().resolve()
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
    frozen_file_hash = _sha256(frozen_path)
    frozen_quote_hashes = _collect_named_sha256(
        frozen.get("quote_tick_evidence"),
        {"quote_metadata_hash"},
    )
    study_hash = _sha256(study_path)
    binding = study.get("frozen_parameter_binding")
    provenance = frozen.get("provenance")
    calibration_revision = frozen.get("calibration_business_revision")
    calibration_results = (results["task14"], results["task15"])
    runtime_results = (
        results["task16_left"],
        results["task16_right"],
        results["evaluation_smoke"],
    )
    calibration_revisions = {
        value.get("business_revision") for value in calibration_results
    }
    runtime_revisions = {
        value.get("business_revision") for value in runtime_results
    }
    runtime_identities = {
        json.dumps(
            _runtime_identity(value),
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        for value in runtime_results
    }
    expected_result_hashes = (
        _sha256(
            roots["task16_left"] / "INTRADAY_FEASIBILITY_RESULT.json"
        ),
        _sha256(
            roots["task16_right"] / "INTRADAY_FEASIBILITY_RESULT.json"
        ),
    )
    comparison_artifacts = (
        comparison.get("left_artifacts"),
        comparison.get("right_artifacts"),
    )
    smoke = results["evaluation_smoke"]
    checks = {
        "task14_passed": _passed_result(results["task14"]),
        "task14_fixed_policy_evidence": (
            _fixed_policy_contract(results["task14"])
            and _fixed_artifact_contract(
                results["task14"], require_kernels=False
            )
        ),
        "task15_passed": _passed_result(results["task15"]),
        "task15_kernel_calibration_evidence": (
            _fixed_policy_contract(results["task15"])
            and _fixed_artifact_contract(
                results["task15"], require_kernels=True
            )
        ),
        "task16_left_passed": _passed_result(results["task16_left"]),
        "task16_right_passed": _passed_result(results["task16_right"]),
        "task16_comparison_passed": (
            comparison.get("schema_version") == EXPECTED_COMPARISON_SCHEMA
            and comparison.get("status") == "passed"
            and comparison.get("mismatches") == []
        ),
        "evaluation_smoke_passed": _passed_result(smoke),
        "all_formal_runs_fixed_policy": all(
            _fixed_policy_contract(value) for value in results.values()
        ),
        "calibration_revision_identity": (
            calibration_revisions == {calibration_revision}
        ),
        "runtime_revision_identity": (
            len(runtime_revisions) == 1
            and next(iter(runtime_revisions), None) not in {None, ""}
        ),
        "runtime_study_hash_identity": all(
            value.get("study_config_sha256") == study_hash
            for value in runtime_results
        ),
        "runtime_frozen_hash_identity": all(
            value.get("frozen_parameters_sha256") == frozen_tree_hash
            for value in runtime_results
        ),
        "runtime_frozen_evidence_identity": all(
            isinstance(value.get("frozen_parameter_identity"), Mapping)
            and value["frozen_parameter_identity"].get("schema_version")
            == EXPECTED_FROZEN_SCHEMA
            and value["frozen_parameter_identity"].get(
                "candidate_policy_hash"
            )
            == frozen.get("candidate_policy_hash")
            and value["frozen_parameter_identity"].get(
                "bundle_content_sha256"
            )
            == frozen.get("bundle_content_sha256")
            and value["frozen_parameter_identity"].get("candidate_hash")
            == (
                provenance.get("kernel_candidate_hash")
                if isinstance(provenance, Mapping)
                else None
            )
            and value["frozen_parameter_identity"].get(
                "fixed_policy_report_sha256"
            )
            == (
                provenance.get("fixed_policy_report_sha256")
                if isinstance(provenance, Mapping)
                else None
            )
            and value["frozen_parameter_identity"].get(
                "kernel_scale_report_sha256"
            )
            == (
                provenance.get("kernel_scale_report_sha256")
                if isinstance(provenance, Mapping)
                else None
            )
            and value["frozen_parameter_identity"].get(
                "quote_metadata_hashes"
            )
            == frozen_quote_hashes
            for value in runtime_results
        ),
        "task16_and_smoke_business_identity": len(runtime_identities) == 1,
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
            study.get("study_id") == EXPECTED_STUDY_ID
            and study.get("pair_schema") == EXPECTED_PAIR_SCHEMA
            and study.get("candidate_gate_schema") == EXPECTED_POLICY_SCHEMA
            and study.get("frozen_parameter_schema")
            == EXPECTED_FROZEN_SCHEMA
            and study.get("price_unit_semantics")
            == EXPECTED_PRICE_UNIT_SEMANTICS
            and study.get("price_semantics_version")
            == EXPECTED_PRICE_SEMANTICS
        ),
        "frozen_bundle_contract": (
            frozen.get("schema_version") == EXPECTED_FROZEN_SCHEMA
            and frozen.get("pair_schema") == EXPECTED_PAIR_SCHEMA
            and frozen.get("candidate_policy_schema_version")
            == EXPECTED_POLICY_SCHEMA
            and frozen.get("price_unit_semantics")
            == EXPECTED_PRICE_UNIT_SEMANTICS
            and frozen.get("price_semantics_version")
            == EXPECTED_PRICE_SEMANTICS
            and frozen.get("quantity_gate_fraction") == 0.10
            and frozen.get("ordinary_price_hard_gate") is False
            and isinstance(frozen.get("candidate_policy_hash"), str)
            and SHA256.fullmatch(str(frozen.get("candidate_policy_hash")))
            is not None
        ),
        "frozen_binding_complete": (
            isinstance(binding, Mapping)
            and isinstance(provenance, Mapping)
            and binding.get("schema_version") == EXPECTED_BINDING_SCHEMA
            and binding.get("status") == "frozen"
            and binding.get("calibration_revision") == calibration_revision
            and binding.get("quantity_gate_fraction") == 0.10
            and binding.get("ordinary_price_hard_gate") is False
            and binding.get("price_semantics_version")
            == EXPECTED_PRICE_SEMANTICS
            and binding.get("candidate_policy_hash")
            == frozen.get("candidate_policy_hash")
            and binding.get("fixed_policy_report_sha256")
            == provenance.get("fixed_policy_report_sha256")
            and binding.get("kernel_scale_report_sha256")
            == provenance.get("kernel_scale_report_sha256")
            and binding.get("candidate_hash")
            == provenance.get("kernel_candidate_hash")
            and binding.get("frozen_parameters_sha256") == frozen_file_hash
            and binding.get("bundle_sha256")
            == frozen.get("bundle_content_sha256")
        ),
        "evaluation_canary_bound": (
            isinstance(smoke.get("universe_hash"), str)
            and SHA256.fullmatch(str(smoke.get("universe_hash"))) is not None
            and "--canary-manifest" in smoke.get("actual_argv", [])
        ),
        "evaluation_date_contract": (
            isinstance(study.get("evaluation"), Mapping)
            and (
                study["evaluation"].get("start"),
                study["evaluation"].get("end"),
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
            roots["evaluation_smoke"]
            / "algobench"
            / "evaluations"
            / f"evaluation={EXPECTED_EVALUATION_ID}"
        ).exists(),
    }
    failures = sorted(name for name, passed in checks.items() if not passed)
    runtime_revision = (
        next(iter(runtime_revisions)) if len(runtime_revisions) == 1 else None
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "passed" if not failures else "failed",
        "ready": not failures,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "failures": failures,
        "checks": checks,
        "calibration_business_revision": calibration_revision,
        "business_revision": runtime_revision,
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
            "frozen_parameter_file_sha256": frozen_file_hash,
            "frozen_bundle_sha256": frozen.get("bundle_content_sha256"),
            "task14_result_sha256": _sha256(
                roots["task14"] / "INTRADAY_FEASIBILITY_RESULT.json"
            ),
            "task15_result_sha256": _sha256(
                roots["task15"] / "INTRADAY_FEASIBILITY_RESULT.json"
            ),
            "task16_comparison_sha256": _sha256(comparison_path),
            "task16_left_result_sha256": expected_result_hashes[0],
            "task16_right_result_sha256": expected_result_hashes[1],
            "evaluation_smoke_result_sha256": _sha256(
                roots["evaluation_smoke"]
                / "INTRADAY_FEASIBILITY_RESULT.json"
            ),
            "evaluation_canary_manifest_sha256": smoke.get("universe_hash"),
        },
        "artifacts": {
            **{f"{name}_root": str(root) for name, root in roots.items()},
            "task16_comparison": str(comparison_path),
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
    return "\n".join(
        [
            "# Task 17 Readiness",
            "",
            f"- Status: **{payload['status']}**",
            f"- Ready: **{str(payload['ready']).lower()}**",
            (
                "- Calibration revision: "
                f"`{payload.get('calibration_business_revision')}`"
            ),
            f"- Runtime revision: `{payload.get('business_revision')}`",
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
                for name, passed in sorted(payload["checks"].items())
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
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task14-root", type=Path, required=True)
    parser.add_argument("--task15-root", type=Path, required=True)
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
        task14_root=args.task14_root,
        task15_root=args.task15_root,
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
