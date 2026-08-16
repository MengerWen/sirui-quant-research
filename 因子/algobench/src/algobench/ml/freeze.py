"""Capability gates for restricted labels and immutable design identities."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from .contracts import ContractError, REVIEW_VERDICTS, canonical_json_bytes, logical_hash


class CapabilityError(PermissionError):
    pass


def require_advance_review(review: Mapping[str, Any], *, expected_step: str) -> str:
    if review.get("verdict") != "advance" or review.get("step_id") != expected_step:
        raise CapabilityError(f"{expected_step} automatic review is not advance")
    return hashlib.sha256(canonical_json_bytes(review)).hexdigest()


def build_design_freeze(payload: Mapping[str, Any]) -> dict[str, Any]:
    no_rf = "no_rf_contract_hash" in payload
    required = {
        "study_id", "feature_hash", "data_hash", "preprocessing", "candidate_table_hash",
        "selection_rules", "weight_rules", "cv_rules", "metric_rules", "primary_pipeline",
        "final_pipelines", "seeds", "code_revision", "environment_hash",
        "design_contract_hash", "protocol_contract_hash",
        "selection_universe_hash", "study_identity",
        "compatible_with_intraday_ml_exact_contract_v1",
    }
    if no_rf:
        required |= {
            "no_rf_contract_hash", "manifest_hash",
            "compatible_with_intraday_ml_rf_screening_contract_v1",
            "random_forest_status",
        }
    else:
        required.add("screening_contract_hash")
    missing = required - set(payload)
    if missing:
        identity_fields = {
            "design_contract_hash", "protocol_contract_hash", "screening_contract_hash",
            "selection_universe_hash", "study_identity",
            "compatible_with_intraday_ml_exact_contract_v1",
        }
        if missing & identity_fields:
            raise ContractError(f"design freeze missing screened study identity {sorted(missing)}")
        raise ContractError(f"design freeze missing {sorted(missing)}")
    pipelines = tuple(payload["final_pipelines"])
    if not pipelines or len(pipelines) > 5 or len(set(pipelines)) != len(pipelines):
        raise ContractError("design freeze requires one to five unique Final pipelines")
    if payload["compatible_with_intraday_ml_exact_contract_v1"] is not False:
        raise ContractError("design freeze must reject exact-contract-v1 compatibility")
    identity_keys = (
        "design_contract_hash", "protocol_contract_hash",
        "selection_universe_hash", "study_identity",
    ) + (() if no_rf else ("screening_contract_hash",))
    for key in identity_keys:
        value = str(payload[key])
        if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
            raise ContractError(f"design freeze {key} is not a logical SHA-256")
    frozen = dict(payload)
    if no_rf:
        if (
            payload["compatible_with_intraday_ml_rf_screening_contract_v1"] is not False
            or payload["random_forest_status"] != "excluded_by_user_approved_contract"
            or any(
                spec.get("family") == "random_forest"
                for spec in payload.get("pipeline_specs", {}).values()
            )
        ):
            raise ContractError("no-RF design freeze contains RF or compatible RF identity")
        for key in ("no_rf_contract_hash", "manifest_hash"):
            value = str(payload[key])
            if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
                raise ContractError(f"design freeze {key} is not a logical SHA-256")
    frozen["schema_version"] = (
        "intraday_ml_design_freeze_v3_no_rf" if no_rf
        else "intraday_ml_design_freeze_v2"
    )
    frozen["design_logical_hash"] = logical_hash(frozen)
    frozen["freeze_sha256"] = hashlib.sha256(canonical_json_bytes(frozen)).hexdigest()
    return frozen


def authorize_label_role(role: str, *, freeze: Mapping[str, Any] | None = None, review: Mapping[str, Any] | None = None) -> None:
    if role == "development":
        return
    if role == "bridge":
        if freeze is None or review is None:
            raise CapabilityError("Bridge label access requires freeze and automatic review")
        require_advance_review(review, expected_step="bridge_access")
        return
    if role == "final":
        if freeze is None or review is None:
            raise CapabilityError("Final label access requires sealed predictions and automatic review")
        require_advance_review(review, expected_step="final_label_access")
        if not review.get("sealed_prediction_manifest_sha256"):
            raise CapabilityError("Final access review lacks sealed prediction identity")
        return
    raise CapabilityError(f"unknown label capability role: {role}")
