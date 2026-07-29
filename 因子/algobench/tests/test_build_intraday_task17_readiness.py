from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "build_intraday_task17_readiness.py"
CALIBRATION_REVISION = "1" * 40
RUNTIME_REVISION = "2" * 40
POLICY_HASH = "3" * 64
CANDIDATE_HASH = "4" * 64
FIXED_REPORT_HASH = "5" * 64
KERNEL_REPORT_HASH = "6" * 64


def _module():
    spec = importlib.util.spec_from_file_location("task17_readiness", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


def _tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(value for value in root.rglob("*") if value.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).hexdigest().encode())
        digest.update(b"\0")
    return digest.hexdigest()


def _fixed_artifacts(*, kernels: bool) -> dict[str, object]:
    report = {
        "schema_version": "fixed_candidate_policy_report_v1",
        "candidate_policy_hash": POLICY_HASH,
        "quantity_gate_fraction": 0.10,
        "ordinary_price_hard_gate": False,
        "acceptance_status": "passed",
        "acceptance_failures": [],
    }
    evidence: dict[str, object] = {
        "status": "passed",
        "fixed_policy_report": report,
        "kernel_scales": {},
    }
    if kernels:
        evidence["kernel_scales"] = {
            "schema_version": (
                "formal_kernel_scales_intraday_fixed_policy_v1"
            ),
            "candidate_policy_hash": POLICY_HASH,
            "stability_status": "passed",
            "acceptance_status": "passed",
            "acceptance_failures": [],
            "scales": {
                name: {"positive_sample_count": 1}
                for name in (
                    "theta_wall_seconds",
                    "theta_events",
                    "theta_qty",
                    "theta_price_ticks",
                    "theta_bbo_ticks",
                    "theta_marketability_ticks",
                )
            },
        }
    return evidence


def _write_result(
    root: Path,
    *,
    task: str,
    revision: str,
    study_hash: str,
    frozen_hash: str | None,
    frozen_identity: dict[str, object] | None = None,
    fixed_artifacts: dict[str, object] | None = None,
) -> str:
    root.mkdir(parents=True)
    result = {
        "task": task,
        "status": "completed",
        "business_status": "completed",
        "acceptance_status": "passed",
        "acceptance_failures": [],
        "business_revision": revision,
        "study_config_sha256": study_hash,
        "frozen_parameters_sha256": frozen_hash,
        "pair_schema": "pair_candidates_v5",
        "candidate_policy": {
            "schema_version": "fixed_candidate_policy_v1",
            "policy_hash": POLICY_HASH,
            "quantity_gate_fraction": 0.10,
            "ordinary_price_hard_gate": False,
            "price_semantics_version": (
                "continuous_price_no_hard_gate_v1"
            ),
        },
        "frozen_parameter_identity": frozen_identity,
        "actual_argv": ["server-task", "--no-resume"],
        "fixed_policy_artifacts": fixed_artifacts or {},
    }
    if task == "evaluation_smoke":
        result["universe_hash"] = "8" * 64
        result["actual_argv"].extend(
            ["--canary-manifest", "/evidence/CANARY_MANIFEST.json"]
        )
    path = root / "INTRADAY_FEASIBILITY_RESULT.json"
    path.write_text(json.dumps(result), encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fixture(tmp_path: Path) -> dict[str, Path]:
    frozen_root = tmp_path / "frozen"
    frozen_root.mkdir()
    portable = {
        "schema_version": "formal_kernel_params_intraday_fixed_policy_v1",
        "pair_schema": "pair_candidates_v5",
        "candidate_policy_schema_version": "fixed_candidate_policy_v1",
        "candidate_policy_hash": POLICY_HASH,
        "price_unit_semantics": "normalized_quote_tick_v1",
        "price_semantics_version": "continuous_price_no_hard_gate_v1",
        "quantity_gate_fraction": 0.10,
        "ordinary_price_hard_gate": False,
        "calibration_business_revision": CALIBRATION_REVISION,
        "quote_tick_evidence": {"quote_metadata_hash": "7" * 64},
        "provenance": {
            "fixed_policy_report_sha256": FIXED_REPORT_HASH,
            "kernel_scale_report_sha256": KERNEL_REPORT_HASH,
            "kernel_candidate_hash": CANDIDATE_HASH,
        },
    }
    frozen = {
        **portable,
        "bundle_content_sha256": _canonical_sha256(portable),
    }
    frozen_path = frozen_root / "parameters.yaml"
    frozen_path.write_text(
        yaml.safe_dump(frozen, sort_keys=False), encoding="utf-8"
    )
    frozen_file_hash = hashlib.sha256(frozen_path.read_bytes()).hexdigest()
    study = {
        "study_id": "formal_logic_intraday_feasibility_2026q2_v4",
        "pair_schema": "pair_candidates_v5",
        "candidate_gate_schema": "fixed_candidate_policy_v1",
        "frozen_parameter_schema": (
            "formal_kernel_params_intraday_fixed_policy_v1"
        ),
        "price_unit_semantics": "normalized_quote_tick_v1",
        "price_semantics_version": "continuous_price_no_hard_gate_v1",
        "evaluation_ids": ["intraday_open3m_vwap0944_0945_v1"],
        "evaluation": {"start": "2026-04-01", "end": "2026-06-30"},
        "automatic_retain_reject": False,
        "frozen_parameter_binding": {
            "schema_version": "intraday_fixed_candidate_policy_binding_v1",
            "status": "frozen",
            "calibration_revision": CALIBRATION_REVISION,
            "quantity_gate_fraction": 0.10,
            "ordinary_price_hard_gate": False,
            "price_semantics_version": (
                "continuous_price_no_hard_gate_v1"
            ),
            "candidate_policy_hash": POLICY_HASH,
            "fixed_policy_report_sha256": FIXED_REPORT_HASH,
            "kernel_scale_report_sha256": KERNEL_REPORT_HASH,
            "candidate_hash": CANDIDATE_HASH,
            "frozen_parameters_sha256": frozen_file_hash,
            "bundle_sha256": frozen["bundle_content_sha256"],
        },
    }
    study_path = tmp_path / "study.yaml"
    study_path.write_text(
        yaml.safe_dump(study, sort_keys=False), encoding="utf-8"
    )
    study_hash = hashlib.sha256(study_path.read_bytes()).hexdigest()
    evaluation_path = tmp_path / "evaluation.yaml"
    evaluation_path.write_text(
        yaml.safe_dump(
            {
                "evaluations": [
                    {"id": "intraday_open3m_vwap0944_0945_v1"}
                ]
            }
        ),
        encoding="utf-8",
    )
    registry = tmp_path / "registry.yaml"
    registry.write_text("schema_version: registry-test\n", encoding="utf-8")
    frozen_hash = _tree_hash(frozen_root)
    frozen_identity = {
        "schema_version": "formal_kernel_params_intraday_fixed_policy_v1",
        "candidate_policy_hash": POLICY_HASH,
        "candidate_hash": CANDIDATE_HASH,
        "bundle_content_sha256": frozen["bundle_content_sha256"],
        "fixed_policy_report_sha256": FIXED_REPORT_HASH,
        "kernel_scale_report_sha256": KERNEL_REPORT_HASH,
        "quote_metadata_hashes": ["7" * 64],
    }
    task14 = tmp_path / "task14"
    task15 = tmp_path / "task15"
    left = tmp_path / "left"
    right = tmp_path / "right"
    smoke = tmp_path / "smoke"
    _write_result(
        task14,
        task="single_day_fixed_policy",
        revision=CALIBRATION_REVISION,
        study_hash=study_hash,
        frozen_hash=None,
        fixed_artifacts=_fixed_artifacts(kernels=False),
    )
    _write_result(
        task15,
        task="five_day_kernel_calibration",
        revision=CALIBRATION_REVISION,
        study_hash=study_hash,
        frozen_hash=None,
        fixed_artifacts=_fixed_artifacts(kernels=True),
    )
    left_hash = _write_result(
        left,
        task="frozen_single_day",
        revision=RUNTIME_REVISION,
        study_hash=study_hash,
        frozen_hash=frozen_hash,
        frozen_identity=frozen_identity,
    )
    right_hash = _write_result(
        right,
        task="frozen_single_day",
        revision=RUNTIME_REVISION,
        study_hash=study_hash,
        frozen_hash=frozen_hash,
        frozen_identity=frozen_identity,
    )
    _write_result(
        smoke,
        task="evaluation_smoke",
        revision=RUNTIME_REVISION,
        study_hash=study_hash,
        frozen_hash=frozen_hash,
        frozen_identity=frozen_identity,
    )
    comparison = tmp_path / "comparison.json"
    comparison.write_text(
        json.dumps(
            {
                "schema_version": (
                    "intraday_frozen_single_day_comparison_v2"
                ),
                "status": "passed",
                "mismatches": [],
                "left_artifacts": {"result_sha256": left_hash},
                "right_artifacts": {"result_sha256": right_hash},
            }
        ),
        encoding="utf-8",
    )
    return {
        "task14_root": task14,
        "task15_root": task15,
        "task16_left_root": left,
        "task16_right_root": right,
        "task16_comparison": comparison,
        "evaluation_smoke_root": smoke,
        "frozen_parameters_root": frozen_root,
        "study_config": study_path,
        "evaluation_config": evaluation_path,
        "registry": registry,
    }


def test_readiness_passes_only_with_exact_fixed_policy_identity(
    tmp_path: Path,
) -> None:
    module = _module()
    payload = module.build_readiness(**_fixture(tmp_path))

    assert payload["status"] == "passed"
    assert payload["ready"] is True
    assert payload["failures"] == []
    assert payload["checks"]["task15_kernel_calibration_evidence"] is True


def test_readiness_fails_when_smoke_policy_identity_differs(
    tmp_path: Path,
) -> None:
    module = _module()
    kwargs = _fixture(tmp_path)
    path = (
        kwargs["evaluation_smoke_root"]
        / "INTRADAY_FEASIBILITY_RESULT.json"
    )
    result = json.loads(path.read_text(encoding="utf-8"))
    result["candidate_policy"]["policy_hash"] = "9" * 64
    path.write_text(json.dumps(result), encoding="utf-8")

    payload = module.build_readiness(**kwargs)

    assert payload["status"] == "failed"
    assert "task16_and_smoke_business_identity" in payload["failures"]
