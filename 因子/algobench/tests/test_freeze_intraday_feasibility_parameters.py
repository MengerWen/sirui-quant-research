from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pytest
import yaml

from algobench.formal_candidate_gate_calibration import (
    calibrate_candidate_gate_batches,
)
from test_calibrate_kernel_scales import gated_candidates


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "freeze_intraday_feasibility_parameters.py"
STUDY = (
    REPO_ROOT
    / "因子"
    / "algobench"
    / "configs"
    / "formal_logic_intraday_feasibility_2026q2_v3.yaml"
)
REVISION = "a" * 40


def _load_script():
    spec = importlib.util.spec_from_file_location(
        "freeze_intraday_feasibility_parameters_test", SCRIPT
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


freeze = _load_script()


def _fixture(tmp_path):
    frame = gated_candidates()
    candidate_root = tmp_path / "candidates"
    candidate_root.mkdir()
    frame.to_parquet(candidate_root / "components.parquet", index=False)
    gate_result = calibrate_candidate_gate_batches([frame])
    assert gate_result.summary["recommendation_status"] == "freezable"
    summary = {
        **dict(gate_result.summary),
        "quote_metadata_hashes": ["a" * 64],
        "quote_tick_source_identities": [
            {
                "price_unit_semantics": "normalized_quote_tick_v1",
                "quote_metadata_schema_version": "quote_tick_metadata_v1",
                "quote_metadata_hash": "a" * 64,
                "quote_rule_sha256": "b" * 64,
                "raw_units_per_tick": "100",
                "pair_candidate_fingerprint_version": (
                    "pair_candidate_fingerprint_v4"
                ),
                "source_pair_schema_version": "pair_candidates_v4",
                "source_pair_fingerprint_version": (
                    "pair_candidate_fingerprint_v4"
                ),
            }
        ],
    }
    gate_report = tmp_path / "candidate_gate_summary.json"
    gate_report.write_text(
        json.dumps(summary, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    gate_result.matrix.to_parquet(
        tmp_path / "candidate_gate_matrix.parquet",
        index=False,
    )
    return frame, candidate_root, gate_result, gate_report


def test_freeze_requires_explicit_gate_values_on_cli():
    parser = freeze.build_parser()
    destinations = {action.dest for action in parser._actions}

    assert "quantity_gate_fraction" in destinations
    assert "limit_price_gate_ticks" in destinations
    assert "auto_recommend" not in destinations
    with pytest.raises(SystemExit):
        parser.parse_args(
            [
                "--gate-report",
                "report.json",
                "--candidate-root",
                "candidates",
                "--study-config",
                "study.yaml",
                "--yaml-output",
                "frozen.yaml",
                "--report-output",
                "frozen.md",
                "--revision",
                REVISION,
            ]
        )


def test_freeze_writes_gate_hash_candidate_hash_revision_dates_and_no_label(
    tmp_path,
):
    _, candidate_root, gate_result, gate_report = _fixture(tmp_path)
    yaml_output = tmp_path / "params_frozen.yaml"
    report_output = tmp_path / "PARAMETER_FREEZE.md"
    quantity = gate_result.summary["recommended_quantity_gate_fraction"]
    price = gate_result.summary["recommended_limit_price_gate_ticks"]

    document = freeze.freeze_parameters(
        gate_report=gate_report,
        quantity_gate_fraction=quantity,
        limit_price_gate_ticks=price,
        candidate_root=candidate_root,
        study_config=STUDY,
        yaml_output=yaml_output,
        report_output=report_output,
        revision=REVISION,
    )

    persisted = yaml.safe_load(yaml_output.read_text(encoding="utf-8"))
    assert document == persisted
    assert persisted["schema_version"] == "formal_kernel_params_intraday_gate_v3"
    assert persisted["revision"] == REVISION
    assert persisted["approval"] == {
        "source": "deterministic_gate_report_recommendation",
        "quantity_gate_fraction": quantity,
        "limit_price_gate_ticks": price,
        "automatic_recommendation_accepted_implicitly": False,
    }
    assert persisted["provenance"]["gate_report_sha256"] == hashlib.sha256(
        gate_report.read_bytes()
    ).hexdigest()
    assert persisted["provenance"]["candidate_hash"] == gate_result.summary[
        "candidate_hash"
    ]
    assert persisted["calibration"]["dates"] == [
        "2026-03-23",
        "2026-03-24",
        "2026-03-25",
        "2026-03-26",
        "2026-03-27",
    ]
    assert persisted["calibration"]["return_labels_read"] is False
    assert persisted["calibration"]["randomness_used"] is False
    assert persisted["scale_evidence"]["theta_qty"]["source_column"] == (
        "log1p(qty_gate_distance_fraction)"
    )
    assert persisted["scale_evidence"]["theta_price_ticks"]["lane_filter"] == (
        "ordinary_limit_only"
    )
    assert "deterministic gate" in report_output.read_text(encoding="utf-8").lower()


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda report: report.update(recommendation_status="not_freezable"), "not freezable"),
        (lambda report: report.update(quantity_grid=[0.05]), "grid inventory"),
    ],
)
def test_freeze_rejects_unfreezable_or_incomplete_report(
    tmp_path, mutation, message
):
    _, candidate_root, gate_result, gate_report = _fixture(tmp_path)
    payload = json.loads(gate_report.read_text(encoding="utf-8"))
    mutation(payload)
    gate_report.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        freeze.freeze_parameters(
            gate_report=gate_report,
            quantity_gate_fraction=gate_result.summary[
                "recommended_quantity_gate_fraction"
            ],
            limit_price_gate_ticks=gate_result.summary[
                "recommended_limit_price_gate_ticks"
            ],
            candidate_root=candidate_root,
            study_config=STUDY,
            yaml_output=tmp_path / "frozen.yaml",
            report_output=tmp_path / "frozen.md",
            revision=REVISION,
        )


def test_freeze_rejects_gate_value_outside_report_grid(tmp_path):
    _, candidate_root, _, gate_report = _fixture(tmp_path)

    with pytest.raises(ValueError, match="not present"):
        freeze.freeze_parameters(
            gate_report=gate_report,
            quantity_gate_fraction=0.123456,
            limit_price_gate_ticks=2,
            candidate_root=candidate_root,
            study_config=STUDY,
            yaml_output=tmp_path / "frozen.yaml",
            report_output=tmp_path / "frozen.md",
            revision=REVISION,
        )


def test_freeze_rejects_candidate_root_that_differs_from_gate_report(tmp_path):
    _, candidate_root, gate_result, gate_report = _fixture(tmp_path)
    path = candidate_root / "components.parquet"
    frame = gated_candidates()
    frame.loc[0, "replacement_order_id"] += 1
    frame.to_parquet(path, index=False)

    with pytest.raises(ValueError, match="hash"):
        freeze.freeze_parameters(
            gate_report=gate_report,
            quantity_gate_fraction=gate_result.summary[
                "recommended_quantity_gate_fraction"
            ],
            limit_price_gate_ticks=gate_result.summary[
                "recommended_limit_price_gate_ticks"
            ],
            candidate_root=candidate_root,
            study_config=STUDY,
            yaml_output=tmp_path / "frozen.yaml",
            report_output=tmp_path / "frozen.md",
            revision=REVISION,
        )


def test_freeze_rejects_short_or_symbolic_revision(tmp_path):
    _, candidate_root, gate_result, gate_report = _fixture(tmp_path)

    with pytest.raises(ValueError, match="40-character"):
        freeze.freeze_parameters(
            gate_report=gate_report,
            quantity_gate_fraction=gate_result.summary[
                "recommended_quantity_gate_fraction"
            ],
            limit_price_gate_ticks=gate_result.summary[
                "recommended_limit_price_gate_ticks"
            ],
            candidate_root=candidate_root,
            study_config=STUDY,
            yaml_output=tmp_path / "frozen.yaml",
            report_output=tmp_path / "frozen.md",
            revision="HEAD",
        )
