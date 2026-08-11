"""Capability gates for restricted labels and immutable design identities."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from .contracts import ContractError, REVIEW_VERDICTS, canonical_json_bytes


class CapabilityError(PermissionError):
    pass


def require_advance_review(review: Mapping[str, Any], *, expected_step: str) -> str:
    if review.get("verdict") != "advance" or review.get("step_id") != expected_step:
        raise CapabilityError(f"{expected_step} automatic review is not advance")
    return hashlib.sha256(canonical_json_bytes(review)).hexdigest()


def build_design_freeze(payload: Mapping[str, Any]) -> dict[str, Any]:
    required = {
        "study_id", "feature_hash", "data_hash", "preprocessing", "candidate_table_hash",
        "selection_rules", "weight_rules", "cv_rules", "metric_rules", "primary_pipeline",
        "final_pipelines", "seeds", "code_revision", "environment_hash",
    }
    missing = required - set(payload)
    if missing:
        raise ContractError(f"design freeze missing {sorted(missing)}")
    pipelines = tuple(payload["final_pipelines"])
    if not pipelines or len(pipelines) > 5 or len(set(pipelines)) != len(pipelines):
        raise ContractError("design freeze requires one to five unique Final pipelines")
    frozen = dict(payload)
    frozen["schema_version"] = "intraday_ml_design_freeze_v1"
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
