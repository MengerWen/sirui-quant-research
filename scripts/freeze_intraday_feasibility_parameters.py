#!/usr/bin/env python3
"""Freeze the fixed candidate policy and its five-day continuous kernels."""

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
from algobench.formal_fixed_candidate_policy import (  # noqa: E402
    FIXED_CANDIDATE_POLICY,
    FIXED_CANDIDATE_POLICY_SCHEMA_VERSION,
    PRICE_SEMANTICS_VERSION,
)


FROZEN_PARAMETER_SCHEMA_VERSION = (
    "formal_kernel_params_intraday_fixed_policy_v1"
)
RUNTIME_BINDING_SCHEMA_VERSION = "intraday_fixed_candidate_policy_binding_v1"
FIXED_POLICY_REPORT_SCHEMA_VERSION = "fixed_candidate_policy_report_v1"
_REVISION = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def freeze_parameters(
    *,
    fixed_policy_report: str | Path,
    kernel_scale_report: str | Path,
    candidate_root: str | Path,
    study_config: str | Path,
    yaml_output: str | Path,
    report_output: str | Path,
    revision: str,
) -> Mapping[str, object]:
    policy_path = Path(fixed_policy_report).expanduser().resolve()
    scale_path = Path(kernel_scale_report).expanduser().resolve()
    candidate_path = Path(candidate_root).expanduser().resolve()
    study_path = Path(study_config).expanduser().resolve()
    yaml_path = Path(yaml_output).expanduser().resolve()
    markdown_path = Path(report_output).expanduser().resolve()
    if yaml_path == markdown_path:
        raise ValueError("yaml and report outputs must be distinct")
    normalized_revision = str(revision).strip().lower()
    if not _REVISION.fullmatch(normalized_revision):
        raise ValueError("revision must be a full 40-character lowercase git SHA")
    policy = _load_json_mapping(policy_path, "fixed policy report")
    scales = _load_json_mapping(scale_path, "kernel scale report")
    study = _load_yaml_mapping(study_path, "study config")
    _validate_fixed_policy_report(policy)
    _validate_kernel_scale_report(scales)
    _validate_study(study)
    if scales["candidate_policy_hash"] != policy["candidate_policy_hash"]:
        raise ValueError("policy and kernel reports have different policy hashes")
    policy_candidate_hash = str(
        policy.get("candidate_fingerprint", {}).get("sha256", "")
    )
    kernel_candidate_hash = str(scales.get("candidate_hash", ""))
    if not _SHA256.fullmatch(kernel_candidate_hash):
        raise ValueError("kernel report candidate hash is invalid")

    calibration = study["calibration"]
    assert isinstance(calibration, Mapping)
    selection_dates = tuple(str(value) for value in calibration["selection_dates"])
    stability_dates = tuple(str(value) for value in calibration["stability_dates"])
    recomputed = calibrate_kernel_scales.calibrate_fixed_policy_kernel_scales_from_root(
        candidate_path,
        selection_dates=selection_dates,
        stability_dates=stability_dates,
        theta_stability_ratio_min=float(calibration["theta_stability_ratio_min"]),
        theta_stability_ratio_max=float(calibration["theta_stability_ratio_max"]),
    )
    recomputed_payload = recomputed.as_serializable()
    if _canonical_sha256(recomputed_payload) != _canonical_sha256(scales):
        raise ValueError("candidate root does not reproduce the kernel scale report")
    if recomputed.candidate_hash != kernel_candidate_hash:
        raise ValueError("candidate root hash does not match the kernel report")

    evaluation_config = _repo_path(study.get("evaluation_config"))
    evaluation_specs = load_formal_evaluation_specs(evaluation_config)
    factor_window_id = str(study.get("factor_window_id", "")).strip()
    if factor_window_id not in evaluation_specs.factor_windows:
        raise ValueError("study factor_window_id is not present in evaluation config")
    factor_window = evaluation_specs.factor_windows[factor_window_id]
    semantics_path = _repo_path(study.get("parameter_semantics"))
    registry_path = _repo_path(study.get("registry"))
    gate_config = CandidateGateConfig(
        pair_horizon_seconds=float(
            study["candidate_pairing"]["pair_candidate_window_seconds"]
        ),
        event_horizon=study["candidate_pairing"][
            "pair_candidate_window_events"
        ],
        quantity_gate_fraction=FIXED_CANDIDATE_POLICY.quantity_gate_fraction,
        limit_price_gate_ticks=None,
        response_lookback_seconds=float(study["response"][
            "response_lookback_seconds"
        ]),
    )
    scale_values = {
        name: float(evidence["value"])
        for name, evidence in scales["scales"].items()
    }
    created_utc = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    document: dict[str, object] = {
        "schema_version": FROZEN_PARAMETER_SCHEMA_VERSION,
        "runtime_binding_schema_version": RUNTIME_BINDING_SCHEMA_VERSION,
        "study_id": study["study_id"],
        "pair_schema": "pair_candidates_v5",
        "candidate_policy_schema_version": FIXED_CANDIDATE_POLICY_SCHEMA_VERSION,
        "candidate_policy_hash": FIXED_CANDIDATE_POLICY.policy_hash,
        "price_unit_semantics": "normalized_quote_tick_v1",
        "price_semantics_version": PRICE_SEMANTICS_VERSION,
        "quantity_gate_fraction": 0.10,
        "quantity_gate_provenance": "user_approved_fixed_policy",
        "ordinary_price_hard_gate": False,
        "factor_window_id": factor_window.window_id,
        "factor_window_token": factor_window.output_token,
        "factor_window_spec_hash": factor_window.spec_hash,
        "calibration_business_revision": normalized_revision,
        "revision": normalized_revision,
        "created_utc": created_utc,
        "candidate_policy": {
            "schema_version": FIXED_CANDIDATE_POLICY_SCHEMA_VERSION,
            "policy_hash": FIXED_CANDIDATE_POLICY.policy_hash,
            "quantity_gate_fraction": 0.10,
            "quantity_gate_provenance": "user_approved_fixed_policy",
            "ordinary_price_hard_gate": False,
            "price_semantics_version": PRICE_SEMANTICS_VERSION,
            "pair_candidate_window_seconds": gate_config.pair_horizon_seconds,
            "pair_candidate_window_events": gate_config.event_horizon,
            "response_lookback_seconds": gate_config.response_lookback_seconds,
        },
        "candidate_gate_config_hash": gate_config.config_hash,
        "parameters": scale_values,
        "scale_evidence": dict(scales["scales"]),
        "calibration": {
            "dates": [*selection_dates, *stability_dates],
            "selection_dates": list(selection_dates),
            "stability_dates": list(stability_dates),
            "theta_stability_ratio_min": scales["theta_stability_ratio_min"],
            "theta_stability_ratio_max": scales["theta_stability_ratio_max"],
            "stability_ratios": dict(scales["stability_ratios"]),
            "stability_status": scales["stability_status"],
            "candidate_rows_in_calibration_dates": scales[
                "candidate_rows_in_calibration_dates"
            ],
            "accepted_edge_count": scales["accepted_edge_count"],
            "ordinary_lane_edge_count": scales["ordinary_lane_edge_count"],
            "special_lane_edge_count": scales["special_lane_edge_count"],
            "return_labels_read": False,
            "placebo_read": False,
            "randomness_used": False,
        },
        "quote_tick_evidence": dict(policy["quote_tick_evidence"]),
        "provenance": {
            "candidate_root": str(candidate_path),
            "fixed_policy_report_sha256": _sha256(policy_path),
            "kernel_scale_report_sha256": _sha256(scale_path),
            "policy_candidate_fingerprint_sha256": policy_candidate_hash,
            "kernel_candidate_hash": kernel_candidate_hash,
            "study_config_sha256": _sha256(study_path),
            "parameter_semantics_sha256": _sha256(semantics_path),
            "registry_sha256": _sha256(registry_path),
            "evaluation_config_sha256": _sha256(evaluation_config),
        },
    }
    document["bundle_content_sha256"] = _canonical_sha256(
        {
            key: value
            for key, value in document.items()
            if key not in {"created_utc", "bundle_content_sha256"}
        }
    )
    markdown = _render_freeze_report(document)
    _atomic_write(
        yaml_path,
        yaml.safe_dump(document, sort_keys=False, allow_unicode=True),
    )
    _atomic_write(markdown_path, markdown)
    return document


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixed-policy-report", required=True)
    parser.add_argument("--kernel-scale-report", required=True)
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
            fixed_policy_report=args.fixed_policy_report,
            kernel_scale_report=args.kernel_scale_report,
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
                "quantity_gate_fraction": document["quantity_gate_fraction"],
                "ordinary_price_hard_gate": document[
                    "ordinary_price_hard_gate"
                ],
                "bundle_content_sha256": document["bundle_content_sha256"],
                "yaml_output": str(Path(args.yaml_output).resolve()),
                "report_output": str(Path(args.report_output).resolve()),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


def _validate_fixed_policy_report(report: Mapping[str, object]) -> None:
    expected = {
        "schema_version": FIXED_POLICY_REPORT_SCHEMA_VERSION,
        "candidate_policy_schema_version": FIXED_CANDIDATE_POLICY_SCHEMA_VERSION,
        "candidate_policy_hash": FIXED_CANDIDATE_POLICY.policy_hash,
        "quantity_gate_fraction": 0.10,
        "ordinary_price_hard_gate": False,
        "price_semantics_version": PRICE_SEMANTICS_VERSION,
        "policy_provenance": "user_approved_fixed_policy",
        "pair_schema_version": "pair_candidates_v5",
        "acceptance_status": "passed",
        "return_labels_read": False,
        "placebo_read": False,
        "randomness_used": False,
    }
    if any(report.get(key) != value for key, value in expected.items()):
        raise ValueError("unsupported or failed fixed policy report")
    if report.get("acceptance_failures") != []:
        raise ValueError("fixed policy report has acceptance failures")
    if not isinstance(report.get("quote_tick_evidence"), Mapping):
        raise ValueError("fixed policy report quote tick evidence is missing")
    funnel = report.get("funnel")
    if (
        not isinstance(funnel, Mapping)
        or int(funnel.get("ordinary_price_distance_rejected_count", -1)) != 0
    ):
        raise ValueError("fixed policy report contains price hard-gate rejections")


def _validate_kernel_scale_report(report: Mapping[str, object]) -> None:
    expected = {
        "schema_version": (
            calibrate_kernel_scales.FIXED_POLICY_KERNEL_SCALE_SCHEMA_VERSION
        ),
        "candidate_policy_schema_version": FIXED_CANDIDATE_POLICY_SCHEMA_VERSION,
        "candidate_policy_hash": FIXED_CANDIDATE_POLICY.policy_hash,
        "quantity_gate_fraction": 0.10,
        "ordinary_price_hard_gate": False,
        "price_semantics_version": PRICE_SEMANTICS_VERSION,
        "stability_status": "passed",
        "acceptance_status": "passed",
    }
    if any(report.get(key) != value for key, value in expected.items()):
        raise ValueError("unsupported or failed fixed-policy kernel report")
    if report.get("acceptance_failures") != []:
        raise ValueError("kernel report has acceptance failures")
    scales = report.get("scales")
    if not isinstance(scales, Mapping) or set(scales) != set(
        calibrate_kernel_scales.REGISTERED_SCALE_DEFAULTS
    ):
        raise ValueError("kernel report scale inventory is incomplete")
    for name, evidence in scales.items():
        if (
            not isinstance(evidence, Mapping)
            or int(evidence.get("positive_sample_count", 0)) <= 0
            or evidence.get("fallback_default_not_calibrated") is not False
        ):
            raise ValueError(f"kernel report scale is not observed: {name}")


def _validate_study(study: Mapping[str, object]) -> None:
    expected = {
        "pair_schema": "pair_candidates_v5",
        "candidate_gate_schema": FIXED_CANDIDATE_POLICY_SCHEMA_VERSION,
        "frozen_parameter_schema": FROZEN_PARAMETER_SCHEMA_VERSION,
        "price_unit_semantics": "normalized_quote_tick_v1",
        "price_semantics_version": PRICE_SEMANTICS_VERSION,
    }
    if (
        study.get("study_id")
        not in {
            "formal_logic_intraday_feasibility_2026q2_v4",
            "formal_logic_intraday_open5m_2025_2026h1_v1",
        }
        or any(study.get(key) != value for key, value in expected.items())
    ):
        raise ValueError("study config is not an approved fixed-policy contract")
    candidate_policy = study.get("candidate_policy")
    calibration = study.get("calibration")
    binding = study.get("frozen_parameter_binding")
    if not all(
        isinstance(value, Mapping)
        for value in (candidate_policy, calibration, binding)
    ):
        raise ValueError("study fixed-policy contract is incomplete")
    assert isinstance(candidate_policy, Mapping)
    assert isinstance(calibration, Mapping)
    assert isinstance(binding, Mapping)
    quantity = candidate_policy.get("quantity")
    ordinary = candidate_policy.get("ordinary_price")
    if (
        not isinstance(quantity, Mapping)
        or float(quantity.get("max_fraction", -1)) != 0.10
        or not isinstance(ordinary, Mapping)
        or ordinary.get("hard_distance_gate") is not False
        or calibration.get("candidate_policy_search") is not False
        or calibration.get("kernel_scale_calibration") is not True
        or binding.get("schema_version") != RUNTIME_BINDING_SCHEMA_VERSION
    ):
        raise ValueError("study fixed-policy semantics mismatch")
    if calibration.get("return_labels_read") is not False:
        raise ValueError("study calibration must attest return_labels_read=false")
    if calibration.get("placebo_enabled") is not False:
        raise ValueError("study calibration must attest placebo_enabled=false")


def _render_freeze_report(document: Mapping[str, object]) -> str:
    provenance = document["provenance"]
    assert isinstance(provenance, Mapping)
    return "\n".join(
        (
            "# Frozen Intraday Fixed-Policy Parameters",
            "",
            f"- Schema: `{document['schema_version']}`",
            f"- Study: `{document['study_id']}`",
            f"- Calibration revision: `{document['calibration_business_revision']}`",
            f"- Bundle content SHA-256: `{document['bundle_content_sha256']}`",
            "- User-approved quantity hard gate: `0.10`",
            "- Ordinary price hard gate: **disabled**",
            f"- Price semantics: `{document['price_semantics_version']}`",
            f"- Fixed-policy report SHA-256: `{provenance['fixed_policy_report_sha256']}`",
            f"- Kernel report SHA-256: `{provenance['kernel_scale_report_sha256']}`",
            "- Labels/returns read: **no**",
            "- Placebo/nonrandom artifacts read: **no**",
            "- Randomness or synthetic samples used: **no**",
            "",
        )
    )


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
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_sha256(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _repo_path(value: object) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("study config path reference is missing")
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
