from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "build_intraday_task17_readiness.py"
REVISION = "1" * 40


def _module():
    spec = importlib.util.spec_from_file_location("task17_readiness", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(value for value in root.rglob("*") if value.is_file()):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).hexdigest().encode())
        digest.update(b"\0")
    return digest.hexdigest()


def _write_result(
    root: Path,
    *,
    task: str,
    study_hash: str,
    frozen_hash: str,
) -> str:
    root.mkdir(parents=True)
    result = {
        "task": task,
        "status": "completed",
        "business_status": "completed",
        "acceptance_status": "passed",
        "acceptance_failures": [],
        "business_revision": REVISION,
        "study_config_sha256": study_hash,
        "frozen_parameters_sha256": frozen_hash,
        "pair_schema": "pair_candidates_v4",
        "candidate_hash": "2" * 64,
        "replacement_ids_hash": "3" * 64,
        "frozen_parameter_identity": {
            "candidate_hash": "2" * 64,
            "quote_metadata_hashes": ["6" * 64],
            "gate_report_sha256": "7" * 64,
            "candidate_gate_matrix_sha256": "8" * 64,
        },
        "candidate_gate": {
            "quantity_gate_fraction": 0.2,
            "limit_price_gate_ticks": 1,
            "config_hash": "4" * 64,
            "frozen_bundle_hash": "5" * 64,
        },
        "quote_tick_contract": {
            "status": "passed",
            "quote_metadata_hashes": ["6" * 64],
        },
    }
    path = root / "INTRADAY_FEASIBILITY_RESULT.json"
    path.write_text(json.dumps(result), encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fixture(tmp_path: Path) -> dict[str, Path]:
    study = {
        "study_id": "formal_logic_intraday_feasibility_2026q2_v3",
        "pair_schema": "pair_candidates_v4",
        "candidate_gate_schema": "candidate_gate_calibration_v2",
        "frozen_parameter_schema": "formal_kernel_params_intraday_gate_v3",
        "price_unit_semantics": "normalized_quote_tick_v1",
        "evaluation_ids": ["intraday_open3m_vwap0944_0945_v1"],
        "evaluation": {"start": "2026-04-01", "end": "2026-06-30"},
        "automatic_retain_reject": False,
        "frozen_parameter_binding": {
            "schema_version": "intraday_candidate_gate_binding_v2",
            "status": "frozen",
        },
    }
    study_path = tmp_path / "study.yaml"
    study_path.write_text(yaml.safe_dump(study), encoding="utf-8")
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
    frozen_root = tmp_path / "frozen"
    frozen_root.mkdir()
    frozen = {
        "schema_version": "formal_kernel_params_intraday_gate_v3",
        "pair_schema": "pair_candidates_v4",
        "candidate_gate_schema": "candidate_gate_calibration_v2",
        "price_unit_semantics": "normalized_quote_tick_v1",
        "quote_metadata_hashes": ["6" * 64],
        "provenance": {
            "candidate_hash": "2" * 64,
            "gate_report_sha256": "7" * 64,
            "candidate_gate_matrix_sha256": "8" * 64,
        },
    }
    (frozen_root / "parameters.yaml").write_text(
        yaml.safe_dump(frozen),
        encoding="utf-8",
    )
    frozen_hash = _tree_hash(frozen_root)
    left = tmp_path / "left"
    right = tmp_path / "right"
    smoke = tmp_path / "smoke"
    left_hash = _write_result(
        left,
        task="frozen_single_day",
        study_hash=study_hash,
        frozen_hash=frozen_hash,
    )
    right_hash = _write_result(
        right,
        task="frozen_single_day",
        study_hash=study_hash,
        frozen_hash=frozen_hash,
    )
    _write_result(
        smoke,
        task="evaluation_smoke",
        study_hash=study_hash,
        frozen_hash=frozen_hash,
    )
    comparison = tmp_path / "comparison.json"
    comparison.write_text(
        json.dumps(
            {
                "status": "passed",
                "mismatches": [],
                "left_artifacts": {"result_sha256": left_hash},
                "right_artifacts": {"result_sha256": right_hash},
            }
        ),
        encoding="utf-8",
    )
    return {
        "task16_left_root": left,
        "task16_right_root": right,
        "task16_comparison": comparison,
        "evaluation_smoke_root": smoke,
        "frozen_parameters_root": frozen_root,
        "study_config": study_path,
        "evaluation_config": evaluation_path,
        "registry": registry,
    }


def test_readiness_passes_only_with_exact_frozen_identity(
    tmp_path: Path,
) -> None:
    module = _module()
    payload = module.build_readiness(**_fixture(tmp_path))

    assert payload["status"] == "passed"
    assert payload["failures"] == []
    assert payload["checks"]["evaluation_id_contract"] is True


def test_readiness_fails_when_smoke_frozen_identity_differs(
    tmp_path: Path,
) -> None:
    module = _module()
    kwargs = _fixture(tmp_path)
    path = (
        kwargs["evaluation_smoke_root"]
        / "INTRADAY_FEASIBILITY_RESULT.json"
    )
    result = json.loads(path.read_text(encoding="utf-8"))
    result["frozen_parameter_identity"]["candidate_hash"] = "9" * 64
    path.write_text(json.dumps(result), encoding="utf-8")

    payload = module.build_readiness(**kwargs)

    assert payload["status"] == "failed"
    assert "task16_and_smoke_business_identity" in payload["failures"]
