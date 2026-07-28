#!/usr/bin/env python3
"""Freeze user-approved open3m gates and observed-pair kernel scales."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Mapping, Sequence

import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_ROOT = Path(__file__).resolve().parent
SRC = REPO_ROOT / "因子" / "algobench" / "src"
for value in (SCRIPT_ROOT, SRC):
    if str(value) not in sys.path:
        sys.path.insert(0, str(value))

import calibrate_kernel_scales  # noqa: E402
from algobench.formal_candidate_gates import CandidateGateConfig  # noqa: E402
from algobench.formal_evaluation_specs import (  # noqa: E402
    load_formal_evaluation_specs,
)


FROZEN_PARAMETER_SCHEMA_VERSION = "formal_kernel_params_intraday_gate_v3"
_REVISION = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def freeze_parameters(
    *,
    gate_report: str | Path,
    quantity_gate_fraction: float,
    limit_price_gate_ticks: int,
    candidate_root: str | Path,
    study_config: str | Path,
    yaml_output: str | Path,
    report_output: str | Path,
    revision: str,
) -> Mapping[str, object]:
    gate_path = Path(gate_report).expanduser().resolve()
    study_path = Path(study_config).expanduser().resolve()
    candidate_path = Path(candidate_root).expanduser().resolve()
    yaml_path = Path(yaml_output).expanduser().resolve()
    markdown_path = Path(report_output).expanduser().resolve()
    if yaml_path == markdown_path:
        raise ValueError("yaml and report outputs must be distinct")
    normalized_revision = str(revision).strip().lower()
    if not _REVISION.fullmatch(normalized_revision):
        raise ValueError("revision must be a full 40-character lowercase git SHA")
    gate = _load_json_mapping(gate_path, "gate report")
    study = _load_yaml_mapping(study_path, "study config")
    _validate_gate_report(gate)
    quantity_gate = float(quantity_gate_fraction)
    price_gate = int(limit_price_gate_ticks)
    if quantity_gate not in tuple(float(value) for value in gate["quantity_grid"]):
        raise ValueError("approved quantity gate is not present in the gate report grid")
    if price_gate not in tuple(int(value) for value in gate["price_grid"]):
        raise ValueError("approved price gate is not present in the gate report grid")
    if quantity_gate != float(gate["recommended_quantity_gate_fraction"]):
        raise ValueError(
            "quantity gate must equal the deterministic gate-report recommendation"
        )
    if price_gate != int(gate["recommended_limit_price_gate_ticks"]):
        raise ValueError(
            "price gate must equal the deterministic gate-report recommendation"
        )
    calibration = study.get("calibration")
    if not isinstance(calibration, Mapping):
        raise ValueError("study config is missing calibration")
    if calibration.get("return_labels_read") is not False:
        raise ValueError("study calibration must attest return_labels_read=false")
    if calibration.get("placebo_enabled") is not False:
        raise ValueError("study calibration must attest placebo_enabled=false")
    expected_study_contract = {
        "study_id": "formal_logic_intraday_feasibility_2026q2_v3",
        "pair_schema": "pair_candidates_v4",
        "candidate_gate_schema": "candidate_gate_calibration_v2",
        "frozen_parameter_schema": FROZEN_PARAMETER_SCHEMA_VERSION,
        "price_unit_semantics": "normalized_quote_tick_v1",
    }
    if any(study.get(key) != value for key, value in expected_study_contract.items()):
        raise ValueError("study config is not the v3 quote-tick calibration contract")
    dates = tuple(
        str(value)
        for value in (
            *tuple(calibration.get("selection_dates", ())),
            *tuple(calibration.get("stability_dates", ())),
        )
    )
    if list(dates[:3]) != list(gate["selection_dates"]) or list(
        dates[3:]
    ) != list(gate["stability_dates"]):
        raise ValueError("gate report and study calibration date split differ")
    scales = calibrate_kernel_scales.calibrate_gated_kernel_scales_from_root(
        candidate_path,
        quantity_gate_fraction=quantity_gate,
        limit_price_gate_ticks=price_gate,
        calibration_dates=dates,
    )
    reported_candidate_hash = str(gate.get("candidate_hash", ""))
    if not _SHA256.fullmatch(reported_candidate_hash):
        raise ValueError("gate report candidate_hash is invalid")
    if scales.candidate_hash != reported_candidate_hash:
        raise ValueError("candidate root hash does not match the approved gate report")
    gate_report_hash = _sha256(gate_path)
    matrix_path = gate_path.with_name("candidate_gate_matrix.parquet")
    if not matrix_path.is_file():
        raise FileNotFoundError(
            "candidate gate matrix must accompany the gate report"
        )
    matrix_hash = _sha256(matrix_path)
    created_utc = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    scale_values = scales.scale_values()
    evaluation_config = _repo_path(study.get("evaluation_config"))
    evaluation_specs = load_formal_evaluation_specs(evaluation_config)
    factor_window_id = str(study.get("factor_window_id", "")).strip()
    if factor_window_id not in evaluation_specs.factor_windows:
        raise ValueError("study factor_window_id is not present in evaluation config")
    factor_window = evaluation_specs.factor_windows[factor_window_id]
    gate_config = CandidateGateConfig(
        pair_horizon_seconds=3.0,
        event_horizon=None,
        quantity_gate_fraction=quantity_gate,
        limit_price_gate_ticks=price_gate,
        response_lookback_seconds=1.0,
    )
    document: dict[str, object] = {
        "schema_version": FROZEN_PARAMETER_SCHEMA_VERSION,
        "study_id": str(study.get("study_id", "")),
        "pair_schema": str(study.get("pair_schema", "")),
        "candidate_gate_schema": str(study.get("candidate_gate_schema", "")),
        "price_unit_semantics": str(study.get("price_unit_semantics", "")),
        "quote_metadata_hashes": list(gate["quote_metadata_hashes"]),
        "quote_tick_source_identities": list(
            gate["quote_tick_source_identities"]
        ),
        "factor_window_id": factor_window.window_id,
        "factor_window_token": factor_window.output_token,
        "factor_window_spec_hash": factor_window.spec_hash,
        "revision": normalized_revision,
        "created_utc": created_utc,
        "approval": {
            "source": "deterministic_gate_report_recommendation",
            "quantity_gate_fraction": quantity_gate,
            "limit_price_gate_ticks": price_gate,
            "automatic_recommendation_accepted_implicitly": False,
        },
        "candidate_gate": {
            "pair_candidate_window_seconds": gate_config.pair_horizon_seconds,
            "pair_candidate_window_events": gate_config.event_horizon,
            "quantity_gate_fraction": gate_config.quantity_gate_fraction,
            "limit_price_gate_ticks": gate_config.limit_price_gate_ticks,
            "response_lookback_seconds": gate_config.response_lookback_seconds,
        },
        "candidate_gate_config_hash": gate_config.config_hash,
        "parameters": scale_values,
        "scale_evidence": {
            name: {
                "positive_median": estimate.positive_median,
                "positive_sample_count": estimate.positive_sample_count,
                "source_column": estimate.source_column,
                "lane_filter": estimate.lane_filter,
                "fallback_default_not_calibrated": (
                    estimate.fallback_default_not_calibrated
                ),
            }
            for name, estimate in scales.scales.items()
        },
        "calibration": {
            "dates": list(dates),
            "selection_dates": list(dates[:3]),
            "stability_dates": list(dates[3:]),
            "return_labels_read": False,
            "placebo_read": False,
            "randomness_used": False,
            "candidate_rows_in_calibration_dates": (
                scales.candidate_rows_in_calibration_dates
            ),
            "accepted_edge_count": scales.accepted_edge_count,
            "ordinary_lane_edge_count": scales.ordinary_lane_edge_count,
            "special_lane_edge_count": scales.special_lane_edge_count,
        },
        "provenance": {
            "gate_report": str(gate_path),
            "gate_report_sha256": gate_report_hash,
            "candidate_gate_matrix": str(matrix_path),
            "candidate_gate_matrix_sha256": matrix_hash,
            "candidate_root": str(candidate_path),
            "candidate_hash": scales.candidate_hash,
            "study_config": str(study_path),
            "study_config_sha256": _sha256(study_path),
        },
    }
    if not str(document["study_id"]).strip():
        raise ValueError("study config is missing study_id")
    markdown = _render_freeze_report(document, scales)
    _atomic_write(
        yaml_path,
        yaml.safe_dump(document, sort_keys=False, allow_unicode=True),
    )
    _atomic_write(markdown_path, markdown)
    return document


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gate-report", required=True)
    parser.add_argument("--quantity-gate-fraction", required=True, type=float)
    parser.add_argument("--limit-price-gate-ticks", required=True, type=int)
    parser.add_argument("--candidate-root", required=True)
    parser.add_argument("--study-config", required=True)
    parser.add_argument("--yaml-output", required=True)
    parser.add_argument("--report-output", required=True)
    parser.add_argument("--revision", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        document = freeze_parameters(
            gate_report=args.gate_report,
            quantity_gate_fraction=args.quantity_gate_fraction,
            limit_price_gate_ticks=args.limit_price_gate_ticks,
            candidate_root=args.candidate_root,
            study_config=args.study_config,
            yaml_output=args.yaml_output,
            report_output=args.report_output,
            revision=args.revision,
        )
    except (OSError, TypeError, ValueError, KeyError, yaml.YAMLError) as exc:
        print(f"parameter freeze failed: {exc}", file=sys.stderr)
        return 1
    print(
        json.dumps(
            {
                "status": "complete",
                "schema_version": document["schema_version"],
                "revision": document["revision"],
                "quantity_gate_fraction": document["approval"][
                    "quantity_gate_fraction"
                ],
                "limit_price_gate_ticks": document["approval"][
                    "limit_price_gate_ticks"
                ],
                "yaml_output": str(Path(args.yaml_output).resolve()),
                "report_output": str(Path(args.report_output).resolve()),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


def _validate_gate_report(gate: Mapping[str, object]) -> None:
    if gate.get("schema_version") != "candidate_gate_calibration_v2":
        raise ValueError("unsupported gate report schema")
    if gate.get("recommendation_status") != "freezable":
        raise ValueError("gate report is not freezable")
    if int(gate.get("grid_cell_count", 0)) != 36:
        raise ValueError("gate report must contain all 36 grid cells")
    if gate.get("return_labels_read") is not False:
        raise ValueError("gate report must attest return_labels_read=false")
    if gate.get("placebo_read") is not False:
        raise ValueError("gate report must attest placebo_read=false")
    if gate.get("randomness_used") is not False:
        raise ValueError("gate report must attest randomness_used=false")
    if len(tuple(gate.get("quantity_grid", ()))) != 6 or len(
        tuple(gate.get("price_grid", ()))
    ) != 6:
        raise ValueError("gate report grid inventory is incomplete")
    if gate.get("source_pair_schema_version") != "pair_candidates_v4":
        raise ValueError("gate report source pair schema mismatch")
    if gate.get("source_pair_fingerprint_version") != (
        "pair_candidate_fingerprint_v4"
    ):
        raise ValueError("gate report source fingerprint mismatch")
    if gate.get("price_unit_semantics") != "normalized_quote_tick_v1":
        raise ValueError("gate report price-unit semantics mismatch")
    hashes = gate.get("quote_metadata_hashes")
    identities = gate.get("quote_tick_source_identities")
    if (
        not isinstance(hashes, list)
        or not hashes
        or any(not isinstance(value, str) or not value for value in hashes)
    ):
        raise ValueError("gate report quote metadata hashes are incomplete")
    if not isinstance(identities, list) or not identities:
        raise ValueError("gate report quote source identities are incomplete")


def _render_freeze_report(
    document: Mapping[str, object],
    scales: calibrate_kernel_scales.GatedKernelScaleResult,
) -> str:
    approval = document["approval"]
    provenance = document["provenance"]
    lines = [
        "# Frozen Intraday Feasibility Parameters",
        "",
        f"- Schema: `{document['schema_version']}`",
        f"- Study: `{document['study_id']}`",
        f"- Revision: `{document['revision']}`",
        f"- Created UTC: `{document['created_utc']}`",
        (
            "- Deterministic gate-report recommendation: "
            f"`Xq={approval['quantity_gate_fraction']}`, "
            f"`Xp={approval['limit_price_gate_ticks']}` ticks"
        ),
        f"- Gate report SHA-256: `{provenance['gate_report_sha256']}`",
        f"- Candidate hash: `{provenance['candidate_hash']}`",
        "- Labels/returns read: **no**",
        "- Placebo/nonrandom artifacts read: **no**",
        "- Randomness or synthetic samples used: **no**",
        "",
        calibrate_kernel_scales.render_scale_report(scales),
    ]
    return "\n".join(lines)


def _load_json_mapping(path: Path, name: str) -> Mapping[str, object]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError(f"{name} root must be a mapping")
    return payload


def _load_yaml_mapping(path: Path, name: str) -> Mapping[str, object]:
    payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError(f"{name} root must be a mapping")
    return payload


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _repo_path(value: object) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("study config is missing evaluation_config")
    path = Path(value)
    resolved = path.resolve() if path.is_absolute() else (REPO_ROOT / path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(resolved)
    return resolved


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


if __name__ == "__main__":
    raise SystemExit(main())
