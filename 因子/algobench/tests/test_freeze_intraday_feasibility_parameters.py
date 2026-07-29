from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pytest
import yaml

from algobench.formal_fixed_candidate_policy import FIXED_CANDIDATE_POLICY
from algobench.formal_engine import load_frozen_gate_bundle
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from test_calibrate_kernel_scales import _fixed_policy_candidates


REPO_ROOT = Path(__file__).resolve().parents[3]
FREEZE_SCRIPT = (
    REPO_ROOT / "scripts" / "freeze_intraday_feasibility_parameters.py"
)
CALIBRATE_SCRIPT = REPO_ROOT / "scripts" / "calibrate_kernel_scales.py"
STUDY = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_feasibility_2026q2_v4.yaml"
)
REVISION = "a" * 40
SELECTION = ("2026-03-23", "2026-03-24", "2026-03-25")
STABILITY = ("2026-03-26", "2026-03-27")


def _load_script(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


calibration = _load_script("fixed_freeze_calibration", CALIBRATE_SCRIPT)
freeze = _load_script("fixed_freeze", FREEZE_SCRIPT)


def _fixture(tmp_path: Path):
    frame = _fixed_policy_candidates()
    frame["candidate_policy_hash"] = FIXED_CANDIDATE_POLICY.policy_hash
    candidate_root = tmp_path / "candidates"
    candidate_root.mkdir()
    frame.to_parquet(candidate_root / "components.parquet", index=False)
    scales = calibration.calibrate_fixed_policy_kernel_scales(
        [frame],
        selection_dates=SELECTION,
        stability_dates=STABILITY,
    ).as_serializable()
    scale_report = tmp_path / "kernel_scales.json"
    scale_report.write_text(
        json.dumps(scales, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    policy = {
        "schema_version": "fixed_candidate_policy_report_v1",
        "candidate_policy_schema_version": "fixed_candidate_policy_v1",
        "candidate_policy_hash": FIXED_CANDIDATE_POLICY.policy_hash,
        "quantity_gate_fraction": 0.10,
        "ordinary_price_hard_gate": False,
        "price_semantics_version": "continuous_price_no_hard_gate_v1",
        "policy_provenance": "user_approved_fixed_policy",
        "pair_schema_version": "pair_candidates_v5",
        "funnel": {"ordinary_price_distance_rejected_count": 0},
        "candidate_fingerprint": {"sha256": "c" * 64},
        "quote_tick_evidence": {"sha256": "d" * 64},
        "return_labels_read": False,
        "placebo_read": False,
        "randomness_used": False,
        "acceptance_status": "passed",
        "acceptance_failures": [],
    }
    policy_report = tmp_path / "fixed_candidate_policy_report.json"
    policy_report.write_text(
        json.dumps(policy, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    return candidate_root, policy_report, scale_report


def test_freeze_cli_has_no_operator_gate_overrides():
    destinations = {action.dest for action in freeze.build_parser()._actions}

    assert "fixed_policy_report" in destinations
    assert "kernel_scale_report" in destinations
    assert "quantity_gate_fraction" not in destinations
    assert "limit_price_gate_ticks" not in destinations


def test_freeze_writes_fixed_policy_bundle_and_content_hash(tmp_path):
    candidate_root, policy_report, scale_report = _fixture(tmp_path)
    yaml_output = tmp_path / "parameters.yaml"
    report_output = tmp_path / "parameters_report.md"

    document = freeze.freeze_parameters(
        fixed_policy_report=policy_report,
        kernel_scale_report=scale_report,
        candidate_root=candidate_root,
        study_config=STUDY,
        yaml_output=yaml_output,
        report_output=report_output,
        revision=REVISION,
    )

    persisted = yaml.safe_load(yaml_output.read_text(encoding="utf-8"))
    assert persisted == document
    assert persisted["schema_version"] == (
        "formal_kernel_params_intraday_fixed_policy_v1"
    )
    assert persisted["pair_schema"] == "pair_candidates_v5"
    assert persisted["quantity_gate_fraction"] == 0.10
    assert persisted["ordinary_price_hard_gate"] is False
    assert persisted["candidate_policy_hash"] == (
        FIXED_CANDIDATE_POLICY.policy_hash
    )
    assert persisted["calibration"]["dates"] == [*SELECTION, *STABILITY]
    assert persisted["calibration"]["return_labels_read"] is False
    assert persisted["scale_evidence"]["theta_price_ticks"][
        "positive_median"
    ] == 20.0
    assert len(persisted["bundle_content_sha256"]) == 64
    assert persisted["provenance"]["fixed_policy_report_sha256"] == (
        hashlib.sha256(policy_report.read_bytes()).hexdigest()
    )
    assert "ordinary price hard gate: **disabled**" in report_output.read_text(
        encoding="utf-8"
    ).lower()
    specs = load_formal_evaluation_specs(
        REPO_ROOT
        / "因子"
        / "algobench"
        / "configs"
        / "formal_evaluation_intraday_2026q2_v1.yaml"
    )
    bundle = load_frozen_gate_bundle(
        yaml_output,
        window_spec=specs.factor_windows["open3m_v1"],
    )
    assert bundle.bundle_sha256 == persisted["bundle_content_sha256"]
    assert bundle.gate.quantity_gate_fraction == 0.10
    assert bundle.gate.limit_price_gate_ticks is None


def test_freeze_rejects_old_gate_report(tmp_path):
    candidate_root, policy_report, scale_report = _fixture(tmp_path)
    payload = json.loads(policy_report.read_text(encoding="utf-8"))
    payload["schema_version"] = "candidate_gate_calibration_v2"
    policy_report.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match="fixed policy report"):
        freeze.freeze_parameters(
            fixed_policy_report=policy_report,
            kernel_scale_report=scale_report,
            candidate_root=candidate_root,
            study_config=STUDY,
            yaml_output=tmp_path / "parameters.yaml",
            report_output=tmp_path / "parameters.md",
            revision=REVISION,
        )


def test_bundle_hash_changes_with_quote_provenance(tmp_path):
    candidate_root, policy_report, scale_report = _fixture(tmp_path)
    first = freeze.freeze_parameters(
        fixed_policy_report=policy_report,
        kernel_scale_report=scale_report,
        candidate_root=candidate_root,
        study_config=STUDY,
        yaml_output=tmp_path / "first.yaml",
        report_output=tmp_path / "first.md",
        revision=REVISION,
    )
    payload = json.loads(policy_report.read_text(encoding="utf-8"))
    payload["quote_tick_evidence"]["sha256"] = "e" * 64
    policy_report.write_text(json.dumps(payload), encoding="utf-8")
    second = freeze.freeze_parameters(
        fixed_policy_report=policy_report,
        kernel_scale_report=scale_report,
        candidate_root=candidate_root,
        study_config=STUDY,
        yaml_output=tmp_path / "second.yaml",
        report_output=tmp_path / "second.md",
        revision=REVISION,
    )

    assert first["bundle_content_sha256"] != second["bundle_content_sha256"]


def test_freeze_rejects_short_revision(tmp_path):
    candidate_root, policy_report, scale_report = _fixture(tmp_path)

    with pytest.raises(ValueError, match="40-character"):
        freeze.freeze_parameters(
            fixed_policy_report=policy_report,
            kernel_scale_report=scale_report,
            candidate_root=candidate_root,
            study_config=STUDY,
            yaml_output=tmp_path / "parameters.yaml",
            report_output=tmp_path / "parameters.md",
            revision="HEAD",
        )
