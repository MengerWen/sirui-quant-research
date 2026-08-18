"""Fail-closed policy helpers for the user-approved no-RF study contract."""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from .contracts import ContractError


NO_RF_FAMILY = "random_forest"
USER_EXCLUDED_FAMILIES = ("random_forest", "adaboost")
NO_RF_STATUS = "excluded_by_user_approved_contract"


def contains_random_forest(value: Any) -> bool:
    """Detect explicit RF family identities without guessing from path names."""

    if isinstance(value, Mapping):
        return any(
            (str(key) in {"family", "family_slug", "model_family"}
             and str(item) == NO_RF_FAMILY)
            or contains_random_forest(item)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(contains_random_forest(item) for item in value)
    return False


def contains_adaboost(value: Any) -> bool:
    """Detect explicit AdaBoost family identities in future-study artifacts."""

    if isinstance(value, Mapping):
        return any(
            (str(key) in {"family", "family_slug", "model_family"}
             and str(item) == "adaboost")
            or contains_adaboost(item)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(contains_adaboost(item) for item in value)
    return False


def _family(item: Any) -> str | None:
    if isinstance(item, Mapping):
        for key in ("family", "family_slug", "model_family"):
            if key in item:
                return str(item[key])
        return None
    value = getattr(item, "family", None)
    return None if value is None else str(value)


def validate_no_rf_contract(contract: Mapping[str, Any]) -> None:
    rf = contract.get("random_forest")
    if rf != {
        "status": NO_RF_STATUS,
        "real_data_fit_allowed": False,
        "task_dispatch_allowed": False,
        "parent_eligible": False,
        "required_for_development": False,
        "required_for_freeze": False,
        "required_for_bridge": False,
        "required_for_final": False,
    }:
        raise ContractError("random_forest no-RF permission contract differs")
    required = tuple(str(item) for item in contract.get("required_family_inventory", ()))
    excluded = tuple(
        str(item.get("family")) for item in contract.get("excluded_family_inventory", ())
        if isinstance(item, Mapping)
    )
    if not required or len(required) != len(set(required)) or NO_RF_FAMILY in required:
        raise ContractError("no-RF required-family inventory is invalid")
    if excluded not in ((NO_RF_FAMILY,), USER_EXCLUDED_FAMILIES):
        raise ContractError("user-excluded family inventory differs")
    if excluded == USER_EXCLUDED_FAMILIES and contract.get("adaboost") != rf:
        raise ContractError("adaboost user-exclusion permission contract differs")
    compatibility = contract.get("compatibility", {})
    if (
        compatibility.get("compatible_with_intraday_ml_exact_contract_v1") is not False
        or compatibility.get("compatible_with_intraday_ml_rf_screening_contract_v1") is not False
        or compatibility.get("legacy_rf_artifact_reuse") != "forbidden"
        or compatibility.get("two_stage_rf_artifact_reuse") != "forbidden"
        or compatibility.get("random_forest_missing_semantics") != "excluded_not_failed"
        or compatibility.get("conclusion_scope") != "no_rf_universe_only"
    ):
        raise ContractError("no-RF compatibility contract differs")
    labels = contract.get("label_capability", {})
    if labels != {
        "final_label_capability_open": False,
        "contract_may_open_final_labels": False,
    }:
        raise ContractError("no-RF Final label capability must remain closed")


def _validate_records(
    records: Iterable[Any], contract: Mapping[str, Any], *, kind: str,
) -> dict[str, Any]:
    validate_no_rf_contract(contract)
    rows = tuple(records)
    excluded = {
        str(item["family"]) for item in contract["excluded_family_inventory"]
    }
    rejected = tuple(item for item in rows if _family(item) in excluded)
    if rejected:
        raise ContractError(
            f"unexpected random_forest or other user-excluded family in {kind}"
        )
    return {
        f"rf_{kind}_count": 0,
        f"adaboost_{kind}_count": 0,
        f"{kind}_count": len(rows),
    }


def validate_no_rf_task_inventory(
    records: Iterable[Any], contract: Mapping[str, Any],
) -> dict[str, Any]:
    return _validate_records(records, contract, kind="task_inventory")


def validate_no_rf_ready_queue(
    records: Iterable[Any], contract: Mapping[str, Any],
) -> dict[str, Any]:
    return _validate_records(records, contract, kind="ready_queue")


def validate_no_rf_resume_records(
    records: Iterable[Any], contract: Mapping[str, Any],
) -> dict[str, Any]:
    return _validate_records(records, contract, kind="resume")


def validate_no_rf_artifacts(
    records: Iterable[Any], contract: Mapping[str, Any],
) -> dict[str, Any]:
    return _validate_records(records, contract, kind="artifact")


def validate_no_rf_family_universe(
    families: Sequence[str], contract: Mapping[str, Any], *, purpose: str,
    require_complete: bool = False,
) -> dict[str, Any]:
    validate_no_rf_contract(contract)
    ordered = tuple(str(item) for item in families)
    if not purpose or not ordered or len(ordered) != len(set(ordered)):
        raise ContractError(f"{purpose or 'no-RF'} family universe is empty or duplicated")
    excluded = {
        str(item["family"]) for item in contract["excluded_family_inventory"]
    }
    if set(ordered) & excluded:
        raise ContractError(
            f"random_forest or other user-excluded family is forbidden in {purpose} universe"
        )
    required = tuple(str(item) for item in contract["required_family_inventory"])
    unknown = set(ordered) - set(required)
    if unknown:
        raise ContractError(f"unexpected families in no-RF {purpose} universe: {sorted(unknown)}")
    if require_complete and ordered != required:
        raise ContractError(f"no-RF {purpose} family inventory is incomplete or reordered")
    return {
        "purpose": purpose,
        "family_count": len(ordered),
        "families": list(ordered),
        "rf_count": 0,
        "adaboost_count": 0,
        "random_forest_status": NO_RF_STATUS,
    }


def no_rf_parent_eligibility(
    result: Mapping[str, Any], *, contract: Mapping[str, Any],
    expected_identity: Mapping[str, str],
) -> dict[str, Any]:
    """Never repair or wrap an incompatible/partial/RF result as a parent."""

    validate_no_rf_contract(contract)
    failures: list[str] = []
    if _family(result) == NO_RF_FAMILY:
        failures.append("random_forest_parent_forbidden")
    if result.get("status") != "complete":
        failures.append("result_not_complete")
    if result.get("validator_passed") is not True:
        failures.append("validator_not_passed")
    if result.get("eligible_as_parent") is not True:
        failures.append("producer_not_parent_eligible")
    if result.get("study_identity") != expected_identity.get("study_identity"):
        failures.append("study_identity_mismatch")
    return {
        "eligible_as_parent": not failures,
        "failures": failures,
        "random_forest_parent_artifact_count": int(_family(result) == NO_RF_FAMILY),
        "required_study_identity": expected_identity.get("study_identity"),
    }
