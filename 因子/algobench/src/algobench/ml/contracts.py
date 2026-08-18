"""Typed frozen contracts and automatic review gates for the Open5m ML study."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from datetime import date
import hashlib
import json
import math
import os
from pathlib import Path
import re
from typing import Any, Iterable, Mapping, Sequence

import yaml

from algobench.formal_preregister_loader import load_count_proxy_registry


class ContractError(ValueError):
    """A frozen methodological or stage identity contract was violated."""


CONFIG_NAMES = (
    "intraday_ml_open5m_total127_v1.yaml",
    "intraday_ml_candidate_tables_v2.yaml",
    "intraday_ml_numerical_algorithms_v1.yaml",
    "intraday_ml_stage_contracts_v2.yaml",
)
RF_SCREENING_CONFIG_NAME = "RF_SCREENING_CONTRACT.json"
NO_RF_CONFIG_NAME = "NO_RF_RESEARCH_CONTRACT.json"
NO_RF_CANDIDATE_OVERLAY_NAME = "intraday_ml_candidate_tables_v3_no_rf.json"
NO_RF_STAGE_OVERLAY_NAME = "intraday_ml_stage_contracts_v4_no_rf.json"
NO_RF_V2_PACKAGE_NAME = "intraday_ml_contract_package_v2_no_rf.json"
SCHEMA_VERSIONS = tuple(name.removesuffix(".yaml") for name in CONFIG_NAMES)
REVIEW_VERDICTS = frozenset({"advance", "repair_and_recheck", "stop_failed"})
REPRESENTATION_ROLES = frozenset(
    {"predictive", "structural_diagnosis", "historical_structure_reconstruction"}
)
PREDICTIVE_REPRESENTATIONS = frozenset(
    {"raw", "fold_local_weighted_pca", "weighted_pls", "x_only_autoencoder", "raw_plus_x_only_autoencoder"}
)
RETURN_CONDITIONED_REPRESENTATIONS = frozenset({"ipca", "conditional_autoencoder"})
CONTROL_SCORERS = ("c01_periodic_c", "c02_fixed_c", "c03_volpart_c")
CONTROL_LOGICAL_IDS = ("ctrl01", "ctrl02", "ctrl03")
LAYER_COUNTS = {"L1": 47, "L2": 4, "L3": 28, "L4": 12, "L5": 36}
FORBIDDEN_PROJECTIONS = frozenset({"buy", "sell", "net", "absnet"})
_HEX64 = re.compile(r"[0-9a-f]{64}")
_HEX40 = re.compile(r"[0-9a-f]{40}")

_ROOT_FIELDS = {
    "intraday_ml_open5m_total127_v1": {
        "schema_version", "validator_policy", "source", "features", "dates", "split",
        "weights", "source_review_path", "source_review_sha256_path",
        "source_identity_policy", "target", "feature", "data_validity",
    },
    "intraday_ml_candidate_tables_v2": {
        "schema_version", "validator_policy", "candidate_identity", "ordered_axes", "seeds",
        "selection", "deferred_model_ids", "deferred_representation_ids", "families",
        "rf_screening_contract",
    },
    "intraday_ml_numerical_algorithms_v1": {
        "schema_version", "validator_policy", "numerical_contract", "random_stream",
        "bootstrap", "algorithm_contracts", "logical_hash",
    },
    "intraday_ml_stage_contracts_v2": {
        "schema_version", "validator_policy", "runtime_compute", "server_environment_baseline",
        "environment_provisioning", "required_runtime_identities", "automatic_review", "progress",
        "study_publication", "polling_seconds", "stages", "termination_reasons", "sandbox",
        "contract_compatibility",
    },
}


def _reject_nonfinite(value: Any, path: str = "$") -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ContractError(f"nonfinite value at {path}")
    if isinstance(value, Mapping):
        for key, item in value.items():
            _reject_nonfinite(item, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _reject_nonfinite(item, f"{path}[{index}]")


def canonical_json_bytes(value: Any) -> bytes:
    """Canonical UTF-8 JSON used for all configuration and candidate identities."""

    _reject_nonfinite(value)
    try:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ContractError(f"value is not canonical-JSON encodable: {exc}") from exc


def logical_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_yaml(path: Path, expected_schema: str) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ContractError(f"{path} root must be a mapping")
    _reject_nonfinite(raw)
    if raw.get("schema_version") != expected_schema:
        raise ContractError(f"{path} schema_version must be {expected_schema}")
    fields = set(raw)
    required = _ROOT_FIELDS[expected_schema]
    if fields != required:
        raise ContractError(
            f"{path} root fields differ: missing={sorted(required-fields)}, extra={sorted(fields-required)}"
        )
    policy = raw.get("validator_policy")
    if policy != {
        "extra_fields": "forbid",
        "missing_required_field": "fail",
        "unknown_enum": "fail",
        "nonfinite_number": "fail",
    }:
        raise ContractError(f"{path} validator_policy is not fail-closed")
    return raw


@dataclass(frozen=True)
class ContractBundle:
    main: Mapping[str, Any]
    candidates: Mapping[str, Any]
    numerical: Mapping[str, Any]
    stages: Mapping[str, Any]
    screening: Mapping[str, Any]
    logical_hashes: Mapping[str, str]


@dataclass(frozen=True)
class NoRFContractBundle:
    main: Mapping[str, Any]
    candidates: Mapping[str, Any]
    numerical: Mapping[str, Any]
    stages: Mapping[str, Any]
    no_rf: Mapping[str, Any]
    required_families: tuple[str, ...]
    excluded_families: tuple[str, ...]
    logical_hashes: Mapping[str, str]
    identity: Mapping[str, str]


def load_contract_bundle(config_dir: str | Path) -> ContractBundle:
    root = Path(config_dir)
    docs = {
        schema: _load_yaml(root / filename, schema)
        for filename, schema in zip(CONFIG_NAMES, SCHEMA_VERSIONS, strict=True)
    }
    _validate_main(docs[SCHEMA_VERSIONS[0]])
    _validate_candidates(docs[SCHEMA_VERSIONS[1]])
    _validate_numerical(docs[SCHEMA_VERSIONS[2]])
    _validate_stages(docs[SCHEMA_VERSIONS[3]])
    from .random_forest_screening import load_random_forest_screening_contract

    screening = load_random_forest_screening_contract(root / RF_SCREENING_CONFIG_NAME)
    hashes = {schema: logical_hash(doc) for schema, doc in docs.items()}
    hashes[str(screening["schema_version"])] = logical_hash(screening)
    return ContractBundle(
        main=docs[SCHEMA_VERSIONS[0]],
        candidates=docs[SCHEMA_VERSIONS[1]],
        numerical=docs[SCHEMA_VERSIONS[2]],
        stages=docs[SCHEMA_VERSIONS[3]],
        screening=screening,
        logical_hashes=hashes,
    )


def _load_exact_json(path: Path, expected_fields: set[str]) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot load {path}: {exc}") from exc
    if not isinstance(raw, dict) or set(raw) != expected_fields:
        raise ContractError(f"{path} fields differ from the frozen schema")
    _reject_nonfinite(raw)
    policy = raw.get("validator_policy")
    if policy != {
        "extra_fields": "forbid", "missing_required_field": "fail",
        "unknown_enum": "fail", "nonfinite_number": "fail",
    }:
        raise ContractError(f"{path} validator_policy is not fail-closed")
    return raw


def _load_no_rf_contract_bundle_v1(config_dir: str | Path) -> NoRFContractBundle:
    """Derive the versioned no-RF study without changing any non-RF contract."""

    root = Path(config_dir)
    base = load_contract_bundle(root)
    contract = _load_exact_json(root / NO_RF_CONFIG_NAME, {
        "schema_version", "validator_policy", "random_forest",
        "required_family_inventory", "excluded_family_inventory",
        "deferred_family_inventory", "base_contracts", "compatibility",
        "parent_eligibility", "label_capability", "resource_policy",
    })
    candidate_overlay = _load_exact_json(root / NO_RF_CANDIDATE_OVERLAY_NAME, {
        "schema_version", "validator_policy", "derivation", "base_schema_version",
        "base_logical_hash", "excluded_families", "non_rf_candidate_semantics",
        "rf_candidate_count",
    })
    stage_overlay = _load_exact_json(root / NO_RF_STAGE_OVERLAY_NAME, {
        "schema_version", "validator_policy", "derivation", "base_schema_version",
        "base_logical_hash", "excluded_dispatch_families",
        "required_family_inventory_source", "unexpected_rf_task_policy",
        "development_dag_schema_version", "development_required_stages",
        "development_forbidden_stages", "artifact_role_contract",
        "milestone_validators",
    })
    from .no_rf_contract import NO_RF_FAMILY, validate_no_rf_contract

    validate_no_rf_contract(contract)
    base_candidate_hash = logical_hash(base.candidates)
    base_stage_hash = logical_hash(base.stages)
    bases = contract["base_contracts"]
    if (
        bases.get("candidate_table_schema") != base.candidates.get("schema_version")
        or bases.get("candidate_table_logical_hash") != base_candidate_hash
        or bases.get("stage_contract_schema") != base.stages.get("schema_version")
        or bases.get("stage_contract_logical_hash") != base_stage_hash
        or candidate_overlay.get("base_schema_version") != base.candidates.get("schema_version")
        or candidate_overlay.get("base_logical_hash") != base_candidate_hash
        or candidate_overlay.get("excluded_families") != [NO_RF_FAMILY]
        or candidate_overlay.get("rf_candidate_count") != 0
        or stage_overlay.get("base_schema_version") != base.stages.get("schema_version")
        or stage_overlay.get("base_logical_hash") != base_stage_hash
        or stage_overlay.get("excluded_dispatch_families") != [NO_RF_FAMILY]
        or stage_overlay.get("development_dag_schema_version")
        != "intraday_ml_no_rf_development_dag_v1"
        or stage_overlay.get("development_required_stages") != [
            "source_preflight", "dataset_build", "protocol_core", "raw_linear",
            "structural_predictive", "nonlinear", "advanced_sparse", "autoencoder",
            "structural_diagnosis", "combinations_portfolios", "attribution_inputs",
            "attribution", "pbo_inputs", "pbo", "development_review",
            "development_result_build", "development_validate",
        ]
        or stage_overlay.get("development_forbidden_stages") != [
            "freeze", "bridge", "final_prediction", "final_evaluation", "result_build",
        ]
        or stage_overlay.get("artifact_role_contract") != {
            "producer_cardinality": "exactly_one",
            "dangling_parent_policy": "fail_before_launch",
            "external_parent_roles": [],
        }
        or stage_overlay.get("milestone_validators") != {
            "development": "intraday_ml_development_validation_result_v1",
            "full_lifecycle": "intraday_ml_full_lifecycle_validation_v1",
        }
    ):
        raise ContractError("no-RF overlay does not bind the exact frozen base contracts")

    candidates = deepcopy(dict(base.candidates))
    candidates["schema_version"] = str(candidate_overlay["schema_version"])
    candidates["families"] = [
        deepcopy(item) for item in base.candidates["families"]
        if item["family_slug"] != NO_RF_FAMILY
    ]
    candidates.pop("rf_screening_contract", None)
    candidates["no_rf_contract"] = {
        "schema_version": contract["schema_version"], "path": NO_RF_CONFIG_NAME,
    }
    candidates["contract_derivation"] = deepcopy(candidate_overlay)
    candidates["required_family_inventory"] = list(contract["required_family_inventory"])
    candidates["excluded_family_inventory"] = deepcopy(contract["excluded_family_inventory"])
    candidates["contract_compatibility"] = deepcopy(contract["compatibility"])

    stages = deepcopy(dict(base.stages))
    stages["schema_version"] = str(stage_overlay["schema_version"])
    stages["contract_compatibility"] = {
        "candidate_table_contract": candidate_overlay["schema_version"],
        "no_rf_contract": contract["schema_version"],
        **deepcopy(contract["compatibility"]),
        "legacy_parent_policy": "reject",
    }
    stages["family_policy"] = {
        "required_families": list(contract["required_family_inventory"]),
        "excluded_families": [NO_RF_FAMILY],
        "unexpected_excluded_task_policy": "fail_before_executor_start",
        "random_forest_worker_allocation": 0,
    }
    stages["contract_derivation"] = deepcopy(stage_overlay)

    hashes = {
        "main": logical_hash(base.main),
        "candidate_table": logical_hash(candidates),
        "numerical": logical_hash(base.numerical),
        "protocol": logical_hash(stages),
        "no_rf_contract": logical_hash(contract),
    }
    identity = {
        "candidate_table_logical_hash": hashes["candidate_table"],
        "design_logical_hash": logical_hash({
            "main": hashes["main"], "candidate_table": hashes["candidate_table"],
            "numerical": hashes["numerical"], "no_rf_contract": hashes["no_rf_contract"],
        }),
        "protocol_logical_hash": hashes["protocol"],
        "manifest_hash": logical_hash({
            "contract": hashes["no_rf_contract"], "protocol": hashes["protocol"],
            "required": contract["required_family_inventory"],
            "excluded": contract["excluded_family_inventory"],
            "compatibility": contract["compatibility"],
        }),
        "selection_universe_hash": logical_hash({
            "candidate_table": hashes["candidate_table"],
            "required": contract["required_family_inventory"],
            "excluded": contract["excluded_family_inventory"],
        }),
    }
    identity["study_identity"] = logical_hash(identity)
    return NoRFContractBundle(
        base.main, candidates, base.numerical, stages, contract,
        tuple(str(item) for item in contract["required_family_inventory"]),
        (NO_RF_FAMILY,), hashes, identity,
    )


def _load_v2_component(root: Path, row: Mapping[str, Any]) -> dict[str, Any]:
    required = {"role", "path", "schema_version", "sha256", "logical_hash"}
    if set(row) != required:
        raise ContractError("no-RF v2 package component fields differ")
    path = root / str(row["path"])
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot load no-RF v2 component {path}: {exc}") from exc
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != row["schema_version"]
        or sha256_file(path) != row["sha256"]
        or logical_hash(value) != row["logical_hash"]
    ):
        raise ContractError(f"no-RF v2 package component identity differs: {path}")
    return value


def _load_v2_runtime_artifact(
    environment_name: str, *, schema_version: str,
) -> tuple[Path, dict[str, Any]]:
    raw = os.environ.get(environment_name, "")
    if not raw:
        raise ContractError(f"activated no-RF v2 runtime requires {environment_name}")
    path = Path(raw).resolve()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ContractError(f"cannot load {environment_name}: {exc}") from exc
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != schema_version
        or value.get("status", "pass") != "pass"
    ):
        raise ContractError(f"activated no-RF v2 runtime artifact differs: {path}")
    return path, value


def _load_no_rf_contract_bundle_v2(
    root: Path, package: Mapping[str, Any], runtime: NoRFContractBundle,
) -> NoRFContractBundle:
    if (
        package.get("status") != "approved_active_after_real_data_admission"
        or package.get("formal_identity_status") != "active_one_shot"
    ):
        raise ContractError("activated no-RF v2 package status differs")
    components = package.get("components")
    if not isinstance(components, list) or len(components) != 5:
        raise ContractError("no-RF v2 component inventory differs")
    loaded = {
        str(row["role"]): _load_v2_component(root, row)
        for row in components if isinstance(row, Mapping)
    }
    if set(loaded) != {
        "numerical", "candidate_table", "stage_protocol",
        "performance_admission", "research_contract",
    }:
        raise ContractError("no-RF v2 component roles differ")
    admission_path, admission = _load_v2_runtime_artifact(
        "ALGOBENCH_ML_PERFORMANCE_ADMISSION",
        schema_version="intraday_ml_performance_admission_result_v2",
    )
    resource_path, resource = _load_v2_runtime_artifact(
        "ALGOBENCH_ML_RESOURCE_CALIBRATION",
        schema_version="intraday_ml_resource_calibration_v2",
    )
    backend_path, backend = _load_v2_runtime_artifact(
        "ALGOBENCH_ML_BACKEND_FREEZE",
        schema_version="intraday_ml_backend_freeze_v1",
    )
    environment_path, environment = _load_v2_runtime_artifact(
        "ALGOBENCH_ML_ENVIRONMENT_MANIFEST",
        schema_version="intraday_ml_environment_manifest_v1",
    )
    if (
        admission.get("verdict") != "pass"
        or admission.get("formal_development_launch_authorized") is not True
        or admission.get("bridge_freeze_final_authorized") is not False
        or admission.get("synthetic_or_sampled_data_used") is not False
        or admission.get("resource_calibration", {}).get("sha256")
        != sha256_file(resource_path)
        or admission.get("backend_freeze", {}).get("sha256")
        != sha256_file(backend_path)
        or resource.get("synthetic_or_sampled_data_used") is not False
        or backend.get("synthetic_or_sampled_data_used") is not False
        or backend.get("cross_backend_equivalence_claimed") is not False
    ):
        raise ContractError("activated no-RF v2 real-data admission binding differs")
    research = loaded["research_contract"]
    required = tuple(str(item) for item in research["required_family_inventory"])
    excluded = tuple(str(item) for item in research["excluded_family_inventory"])
    expected_excluded = ("random_forest", "adaboost")
    permission_row = {
        "status": "excluded_by_user_approved_contract",
        "real_data_fit_allowed": False,
        "task_dispatch_allowed": False,
        "parent_eligible": False,
        "required_for_development": False,
        "required_for_freeze": False,
        "required_for_bridge": False,
        "required_for_final": False,
    }
    if (
        required != tuple(
            family for family in runtime.required_families
            if family not in expected_excluded
        )
        or excluded != expected_excluded
        or research.get("random_forest") != permission_row
        or research.get("adaboost") != permission_row
        or research.get("authorization", {}).get("formal_development") is not True
        or any(
            research.get("authorization", {}).get(key) is not False
            for key in ("bridge", "design_freeze", "final", "final_label_capability_open")
        )
    ):
        raise ContractError("activated no-RF v2 research authorization differs")

    candidates = deepcopy(dict(runtime.candidates))
    candidates["families"] = [
        deepcopy(item) for item in runtime.candidates["families"]
        if str(item["family_slug"]) not in excluded
    ]
    candidates["required_family_inventory"] = list(required)
    candidates["excluded_family_inventory"] = list(excluded)
    candidates["schema_version"] = str(loaded["candidate_table"]["schema_version"])
    candidates["v2_contract"] = deepcopy(loaded["candidate_table"])
    numerical = deepcopy(dict(runtime.numerical))
    numerical["v2_contract"] = deepcopy(loaded["numerical"])
    stages = deepcopy(dict(runtime.stages))
    stages["schema_version"] = str(loaded["stage_protocol"]["schema_version"])
    stages["v2_contract"] = deepcopy(loaded["stage_protocol"])
    stages["family_policy"] = {
        "required_families": list(required),
        "excluded_families": list(excluded),
        "unexpected_excluded_task_policy": "fail_before_executor_start",
        "random_forest_worker_allocation": 0,
        "adaboost_worker_allocation": 0,
    }
    from .runtime_resources import runtime_compute_from_evidence
    stages["runtime_compute"] = runtime_compute_from_evidence(resource, backend)
    no_rf = deepcopy(dict(runtime.no_rf))
    no_rf["required_family_inventory"] = list(required)
    no_rf["excluded_family_inventory"] = [
        {
            "family": family,
            "status": "excluded_by_user_approved_contract",
            "reason": "User explicitly excluded this family from future research",
        }
        for family in excluded
    ]
    no_rf["adaboost"] = deepcopy(permission_row)

    artifact_hashes = {
        "performance_admission": sha256_file(admission_path),
        "resource_calibration": sha256_file(resource_path),
        "backend_freeze": sha256_file(backend_path),
        "environment_manifest": sha256_file(environment_path),
    }
    package_hash = logical_hash(package)
    hashes = {
        "main": logical_hash(runtime.main),
        "candidate_table": logical_hash({
            "runtime": runtime.candidates, "v2": loaded["candidate_table"],
        }),
        "numerical": logical_hash({
            "runtime": runtime.numerical, "v2": loaded["numerical"],
        }),
        "protocol": logical_hash({
            "runtime": runtime.stages, "v2": loaded["stage_protocol"],
            "runtime_artifacts": artifact_hashes,
        }),
        "no_rf_contract": logical_hash(research),
        "contract_package": package_hash,
        **artifact_hashes,
    }
    frozen_data = admission.get("frozen_real_data")
    task_inventory_hash = admission.get("frozen_task_inventory_logical_hash")
    business_revision = admission.get("business_revision")
    if (
        not isinstance(frozen_data, Mapping)
        or not _HEX64.fullmatch(str(task_inventory_hash))
        or not _HEX40.fullmatch(str(business_revision))
        or environment.get("repo_revision") != business_revision
    ):
        raise ContractError("activated no-RF v2 one-shot identity inputs differ")
    identity = {
        "candidate_table_logical_hash": hashes["candidate_table"],
        "design_logical_hash": logical_hash({
            "main": hashes["main"], "candidate_table": hashes["candidate_table"],
            "numerical": hashes["numerical"], "no_rf_contract": hashes["no_rf_contract"],
            "contract_package": package_hash,
        }),
        "protocol_logical_hash": hashes["protocol"],
        "manifest_hash": logical_hash({
            "business_revision": business_revision,
            "contract_package": package_hash,
            "frozen_real_data": frozen_data,
            "frozen_task_inventory_hash": task_inventory_hash,
            **artifact_hashes,
        }),
        "selection_universe_hash": logical_hash({
            "candidate_table": hashes["candidate_table"],
            "required": required,
            "excluded": research["excluded_family_inventory"],
            "boosting_promotions": admission["frozen_task_inventory"][
                "boosting_promoted_signatures"
            ],
            "frozen_task_inventory_hash": task_inventory_hash,
        }),
    }
    identity["study_identity"] = logical_hash(identity)
    return NoRFContractBundle(
        runtime.main, candidates, numerical, stages, no_rf,
        required, excluded, hashes, identity,
    )


def load_no_rf_contract_bundle(config_dir: str | Path) -> NoRFContractBundle:
    """Load legacy audit contracts or the explicitly activated v2 package."""

    root = Path(config_dir)
    runtime = _load_no_rf_contract_bundle_v1(root)
    package_path = root / NO_RF_V2_PACKAGE_NAME
    if not package_path.is_file():
        return runtime
    try:
        package = json.loads(package_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ContractError(f"cannot load {package_path}: {exc}") from exc
    activation = package.get("activation", {}) if isinstance(package, Mapping) else {}
    if not isinstance(activation, Mapping) or activation.get("formal_run_authorized") is not True:
        return runtime
    activation_mode = os.environ.get("ALGOBENCH_ML_V2_ACTIVATION")
    if activation_mode is None:
        # The v1 loader remains available only for terminated-study audit and
        # unit fixtures.  Formal entry points provide the explicit capability
        # below together with all four immutable v2 evidence artifacts.
        return runtime
    if activation_mode != "formal":
        raise ContractError("unknown no-RF v2 activation capability")
    if activation.get("formal_identity_generation_authorized") is not True:
        raise ContractError("no-RF v2 formal run is active without identity authorization")
    return _load_no_rf_contract_bundle_v2(root, package, runtime)


def load_no_rf_runtime_contract_bundle(config_dir: str | Path) -> NoRFContractBundle:
    """Load the execution graph contract without resolving activated evidence.

    This narrow entry point exists for the performance-admission builder.  The
    admission artifact is itself an input to the activated scientific identity,
    so attempting to load that identity while constructing the artifact would
    create a circular dependency.  Formal execution must continue to use
    :func:`load_no_rf_contract_bundle`.
    """

    return _load_no_rf_contract_bundle_v1(Path(config_dir))


def _validate_main(doc: Mapping[str, Any]) -> None:
    source = _mapping(doc, "source")
    features = _mapping(doc, "features")
    dates = _mapping(doc, "dates")
    if (source.get("source_formal_count"), source.get("source_diagnostic_count"), source.get("source_total_count")) != (490, 5, 495):
        raise ContractError("source inventory must be 490 formal + 5 diagnostic = 495")
    if source.get("registry_sha256") != "8e801248ca9fc013e2afa2c0902051bc1c038356f549e51a7a06c6e6dd2e0f01":
        raise ContractError("unexpected logical registry hash")
    if features.get("selected_count") != 127 or features.get("expected_layer_counts") != LAYER_COUNTS:
        raise ContractError("selected feature inventory must be 127 with frozen layer counts")
    if tuple(features.get("control_source_scorers", ())) != CONTROL_SCORERS:
        raise ContractError("control source scorer metadata differs")
    if tuple(features.get("control_logical_factor_ids", ())) != CONTROL_LOGICAL_IDS:
        raise ContractError("control factor annotations differ")
    if dates.get("accepted_date_count") != 354 or str(dates.get("request_end")) != "2026-06-30":
        raise ContractError("date contract differs")
    split = _mapping(doc, "split")
    if any(split.get(key) != 0 for key in ("purge_days", "embargo_days", "gap_days")):
        raise ContractError("purge/embargo/gap must all be zero")


def _validate_candidates(doc: Mapping[str, Any]) -> None:
    if doc.get("rf_screening_contract") != {
        "schema_version": "intraday_ml_rf_screening_contract_v1",
        "path": RF_SCREENING_CONFIG_NAME,
        "compatibility": "incompatible_with_intraday_ml_candidate_tables_v1",
    }:
        raise ContractError("RF screening candidate-table binding differs")
    families = doc.get("families")
    if not isinstance(families, list) or not families:
        raise ContractError("families must be a non-empty list")
    required = {"family_slug", "status", "ordered_axes", "fixed_parameters", "base_configs", "checkpoints", "half_life_H"}
    seen: set[str] = set()
    expected_counts = {
        "raw_ridge": 9, "raw_lasso": 6, "raw_elastic_net": 18,
        "adaptive_lasso": 18, "sparse_group_lasso": 18, "spike_and_slab": 0,
        "regression_tree": 12, "random_forest": 18, "adaboost": 4,
        "hist_gbrt": 8, "pspline_gam": 12, "lightgbm": 16, "xgboost": 16,
        "pcr_ridge": 5, "weighted_pls": 8, "ae_ridge": 4, "raw_plus_ae_ridge": 4,
    }
    for family in families:
        if not isinstance(family, dict) or set(family) != required:
            raise ContractError("family fields must exactly match typed schema")
        slug = str(family["family_slug"])
        if slug in seen:
            raise ContractError(f"duplicate family {slug}")
        seen.add(slug)
        if family["status"] not in {"eligible", "diagnostic_only", "deferred"}:
            raise ContractError(f"unknown family status for {slug}")
        rows = family["base_configs"]
        if not isinstance(rows, list) or len(rows) != expected_counts.get(slug, -1):
            raise ContractError(f"unexpected candidate row count for {slug}")
        ids = [str(row.get("id", "")) for row in rows]
        if len(ids) != len(set(ids)) or any(not re.fullmatch(r"[A-Z]+\d{2}", item) for item in ids):
            raise ContractError(f"invalid/duplicate base config IDs for {slug}")
        if family["status"] == "eligible" and family["half_life_H"] != [120, 60, 40, 20]:
            raise ContractError(f"half-life order differs for {slug}")
    if seen != set(expected_counts):
        raise ContractError(f"family inventory differs: {sorted(set(expected_counts)^seen)}")
    if doc.get("deferred_model_ids") != ["spike_and_slab"]:
        raise ContractError("Spike-and-Slab must remain explicitly deferred")
    if len(next(f for f in families if f["family_slug"] == "lightgbm")["base_configs"]) != 16:
        raise ContractError("LightGBM exact table must contain 16 rows")
    if len(next(f for f in families if f["family_slug"] == "xgboost")["base_configs"]) != 16:
        raise ContractError("XGBoost exact table must contain 16 rows")
    ridge_grid = [10000, 1000, 100, 10, 1, 0.1, 0.01, 0.001, 0.0001]
    for slug in ("pcr_ridge", "ae_ridge", "raw_plus_ae_ridge"):
        family = next(item for item in families if item["family_slug"] == slug)
        if family["fixed_parameters"].get("ridge_normalized_lambdas") != ridge_grid:
            raise ContractError(f"{slug} must materialize the frozen Ridge lambda axis")


def _validate_numerical(doc: Mapping[str, Any]) -> None:
    numerical = _mapping(doc, "numerical_contract")
    if numerical.get("cross_section_std_ddof") != 0 or numerical.get("time_series_std_ddof") != 1:
        raise ContractError("ddof contract differs")
    if numerical.get("quantile_method") != "linear":
        raise ContractError("quantile method must be linear")
    pspline = _mapping(numerical, "pspline_chunked_gram")
    if set(pspline) != {
        "activation", "row_block_size", "linear_system_relative_jitter", "prediction_compare",
        "coefficient_compare", "edf_compare",
    }:
        raise ContractError("P-spline chunked Gram contract fields differ")
    if pspline.get("activation") != "required" or pspline.get("row_block_size") != 50000:
        raise ContractError("P-spline chunked Gram activation/block size differs")
    if pspline.get("linear_system_relative_jitter") != 1.0e-6:
        raise ContractError("P-spline relative linear-system jitter differs")
    expected = {
        "prediction_compare": {"atol": 1.0e-10, "rtol": 1.0e-8},
        "coefficient_compare": {"atol": 1.0e-8, "rtol": 1.0e-7},
        "edf_compare": {"atol": 1.0e-8, "rtol": 1.0e-8},
    }
    for key, value in expected.items():
        if pspline.get(key) != value:
            raise ContractError(f"P-spline {key} tolerance differs")
    random_stream = _mapping(doc, "random_stream")
    if random_stream.get("numpy_bit_generator") != "PCG64DXSM" or random_stream.get("master_seed") != 20260804:
        raise ContractError("random stream contract differs")


def _validate_stages(doc: Mapping[str, Any]) -> None:
    if doc.get("contract_compatibility") != {
        "candidate_table_contract": "intraday_ml_candidate_tables_v2",
        "rf_screening_contract": "intraday_ml_rf_screening_contract_v1",
        "compatible_with_exact_v1": False,
        "legacy_parent_policy": "reject",
        "manifest_declaration": "incompatible_with_intraday_ml_exact_contract_v1",
    }:
        raise ContractError("RF screened protocol compatibility declaration differs")
    if doc.get("polling_seconds") != 40:
        raise ContractError("polling interval must be 40 seconds")
    runtime = _mapping(doc, "runtime_compute")
    if set(runtime) != {"cpu", "memory", "gpu", "scheduler"}:
        raise ContractError("runtime compute sections differ")
    cpu = _mapping(runtime, "cpu")
    if set(cpu) != {
        "scope_quota_cores", "dispatch_slots", "per_model_library_threads",
        "torch_num_threads", "torch_num_interop_threads", "torch_dataloader_workers",
    }:
        raise ContractError("runtime CPU fields differ")
    integer_fields = (
        "scope_quota_cores", "dispatch_slots", "per_model_library_threads",
        "torch_num_threads", "torch_num_interop_threads", "torch_dataloader_workers",
    )
    if any(not isinstance(cpu[key], int) or isinstance(cpu[key], bool) for key in integer_fields):
        raise ContractError("runtime CPU values must be integers")
    if (
        cpu["scope_quota_cores"] != 14 or cpu["dispatch_slots"] != 12
        or not 0 < cpu["dispatch_slots"] <= cpu["scope_quota_cores"] <= 16
        or cpu["per_model_library_threads"] != 1
        or cpu["torch_num_threads"] != 1
        or cpu["torch_num_interop_threads"] != 1
        or cpu["torch_dataloader_workers"] != 0
    ):
        raise ContractError("runtime CPU contract differs")
    memory = _mapping(runtime, "memory")
    if memory != {
        "dispatch_budget": "72G", "memory_high": "92G",
        "memory_max": "100G", "swap_max": 0,
    }:
        raise ContractError("runtime memory contract differs")
    gpu = _mapping(runtime, "gpu")
    if set(gpu) != {"allowed_families", "workers", "device", "memory_budget", "exclusive_lock"}:
        raise ContractError("runtime GPU fields differ")
    if (
        gpu["allowed_families"] != [
            "xgboost", "lightgbm", "ae_ridge", "raw_plus_ae_ridge",
        ]
        or gpu["workers"] != 1 or gpu["device"] != "cuda:0"
        or gpu["memory_budget"] != "40G" or gpu["exclusive_lock"] != "gpu0"
    ):
        raise ContractError("runtime GPU contract differs")
    scheduler = _mapping(runtime, "scheduler")
    if scheduler != {
        "backend": "process",
        "gpu_executor": "dedicated_fresh_process_per_gpu_task",
        "gpu_worker_process_affinity": (
            "one_task_per_process_with_family_executor_isolation"
        ),
        "upward_adaptation": "forbidden_after_freeze",
        "safety_down_throttle": "allowed_and_logged",
    }:
        raise ContractError("runtime scheduler contract differs")
    expected = {
        "source_preflight", "dataset_build", "protocol_core", "raw_linear", "structural_predictive",
        "nonlinear", "advanced_sparse", "autoencoder", "structural_diagnosis",
        "combinations_portfolios", "attribution", "pbo", "freeze", "final_prediction",
        "final_evaluation", "result_build", "validate",
    }
    stages = _mapping(doc, "stages")
    if set(stages) != expected:
        raise ContractError("stage enum differs")
    for stage, item in stages.items():
        if set(item) != {"argv", "watchdog_seconds", "capability"} or not isinstance(item["argv"], list):
            raise ContractError(f"invalid typed stage {stage}")


def _mapping(doc: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = doc.get(key)
    if not isinstance(value, Mapping):
        raise ContractError(f"{key} must be a mapping")
    return value


def derive_total127_inventory(registry_path: str | Path) -> tuple[Mapping[str, Any], ...]:
    """Derive the sole total-only allowlist from formal loader metadata."""

    registry = load_count_proxy_registry(registry_path)
    if (len(registry.formal_factor_ids), len(registry.diagnostic_factor_ids), len(registry.factor_ids)) != (490, 5, 495):
        raise ContractError("registry inventory is not 490/5/495")
    scorer_controls = {
        str(row["logical_factor_id"])
        for row in registry.manifest
        if row.get("source_scorer") in CONTROL_SCORERS
    }
    if scorer_controls != set(CONTROL_LOGICAL_IDS):
        raise ContractError("control scorer metadata and ctrl annotations disagree")
    formal = set(registry.formal_factor_ids)
    selected = tuple(
        row for row in registry.manifest
        if row["factor_id"] in formal
        and row.get("logical_factor_id") not in scorer_controls
        and row.get("projection") in {"total", "purpose_specific"}
    )
    layers = Counter(str(row.get("layer")) for row in selected)
    if len(selected) != 127 or dict(layers) != LAYER_COUNTS:
        raise ContractError(f"derived inventory differs: count={len(selected)}, layers={dict(layers)}")
    factor_ids = [str(row["factor_id"]) for row in selected]
    if len(factor_ids) != len(set(factor_ids)):
        raise ContractError("duplicate selected factor ID")
    for row in selected:
        factor_id = str(row["factor_id"])
        if row.get("kind") == "market_behavior_diagnostic" or row.get("projection") in FORBIDDEN_PROJECTIONS:
            raise ContractError(f"forbidden selected factor {factor_id}")
        if any(token in factor_id for token in ("__qty", "__amount", "diag__")):
            raise ContractError(f"forbidden selected factor token {factor_id}")
    return selected


def validate_date_roles(dates: Sequence[str | date], roles: Sequence[str]) -> None:
    if len(dates) != len(roles):
        raise ContractError("date/role length differs")
    seen: dict[str, str] = {}
    for raw_date, role in zip(dates, roles, strict=True):
        value = date.fromisoformat(str(raw_date))
        key = value.isoformat()
        if value > date(2026, 6, 30):
            raise ContractError("date exceeds frozen request end")
        if date(2026, 3, 23) <= value <= date(2026, 3, 27):
            raise ContractError("blackout date has a role")
        if key in seen and seen[key] != role:
            raise ContractError("same date crosses roles")
        seen[key] = role


def validate_representation_role(name: str, role: str, *, reads_same_day_return: bool) -> None:
    if role not in REPRESENTATION_ROLES:
        raise ContractError(f"unknown representation role {role}")
    if name in RETURN_CONDITIONED_REPRESENTATIONS and role != "historical_structure_reconstruction":
        raise ContractError(f"{name} must be historical reconstruction")
    if reads_same_day_return and role == "predictive":
        raise ContractError("return-conditioned representation cannot be predictive")
    if role == "predictive" and name not in PREDICTIVE_REPRESENTATIONS:
        raise ContractError(f"representation {name} is not predictive-eligible")


@dataclass(frozen=True)
class StepReview:
    study_id: str | None
    step_id: str
    run_id: str | None
    reviewer: str
    revision: str
    input_artifacts: tuple[Mapping[str, Any], ...]
    commands: tuple[Mapping[str, Any], ...]
    acceptance_checks: tuple[Mapping[str, Any], ...]
    unresolved_findings: tuple[Any, ...]
    verdict: str
    reviewed_at_utc: str
    supersedes_review_sha256: str | None = None
    schema_version: str = "intraday_ml_step_review_v1"

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "StepReview":
        required = {
            "schema_version", "study_id", "step_id", "run_id", "reviewer", "revision",
            "input_artifacts", "commands", "acceptance_checks", "unresolved_findings", "verdict",
            "reviewed_at_utc",
        }
        allowed = required | {"supersedes_review_sha256"}
        if set(raw) - allowed or required - set(raw):
            raise ContractError("STEP_REVIEW fields differ from schema")
        review = cls(
            study_id=raw["study_id"], step_id=str(raw["step_id"]), run_id=raw["run_id"],
            reviewer=str(raw["reviewer"]), revision=str(raw["revision"]),
            input_artifacts=tuple(raw["input_artifacts"]), commands=tuple(raw["commands"]),
            acceptance_checks=tuple(raw["acceptance_checks"]),
            unresolved_findings=tuple(raw["unresolved_findings"]), verdict=str(raw["verdict"]),
            reviewed_at_utc=str(raw["reviewed_at_utc"]),
            supersedes_review_sha256=raw.get("supersedes_review_sha256"),
            schema_version=str(raw["schema_version"]),
        )
        review.validate()
        return review

    @classmethod
    def load(cls, path: str | Path) -> "StepReview":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            raise ContractError("STEP_REVIEW root must be a mapping")
        return cls.from_mapping(raw)

    def validate(self) -> None:
        if self.schema_version != "intraday_ml_step_review_v1" or self.reviewer != "codex":
            raise ContractError("STEP_REVIEW identity differs")
        if self.verdict not in REVIEW_VERDICTS:
            raise ContractError("unknown STEP_REVIEW verdict")
        if not _HEX40.fullmatch(self.revision):
            raise ContractError("STEP_REVIEW revision must be a 40-hex Git revision")
        if not self.step_id or not self.reviewed_at_utc.endswith("Z"):
            raise ContractError("STEP_REVIEW step/time missing")
        for artifact in self.input_artifacts:
            if set(artifact) != {"role", "path", "sha256_or_logical_hash"} or not all(artifact.values()):
                raise ContractError("invalid STEP_REVIEW input artifact")
        for command in self.commands:
            if set(command) != {"argv", "exit_code", "stdout_path", "stderr_path"}:
                raise ContractError("invalid STEP_REVIEW command")
            if not isinstance(command["argv"], list) or not command["argv"]:
                raise ContractError("STEP_REVIEW argv must be non-empty list")
        for check in self.acceptance_checks:
            if set(check) != {"check_id", "status", "evidence"} or check["status"] not in {"pass", "fail"}:
                raise ContractError("invalid STEP_REVIEW acceptance check")
        if self.verdict == "advance":
            if self.unresolved_findings or any(check["status"] != "pass" for check in self.acceptance_checks):
                raise ContractError("advance requires all checks pass and no findings")
            if any(command["exit_code"] != 0 for command in self.commands):
                raise ContractError("advance requires all recorded commands to succeed")
        if self.verdict == "repair_and_recheck" and not self.unresolved_findings:
            raise ContractError("repair_and_recheck requires findings")
        if self.supersedes_review_sha256 is not None and not _HEX64.fullmatch(self.supersedes_review_sha256):
            raise ContractError("invalid supersedes review hash")

    def to_mapping(self) -> dict[str, Any]:
        result = {
            "schema_version": self.schema_version, "study_id": self.study_id, "step_id": self.step_id,
            "run_id": self.run_id, "reviewer": self.reviewer, "revision": self.revision,
            "input_artifacts": list(self.input_artifacts), "commands": list(self.commands),
            "acceptance_checks": list(self.acceptance_checks),
            "unresolved_findings": list(self.unresolved_findings), "verdict": self.verdict,
            "reviewed_at_utc": self.reviewed_at_utc,
        }
        if self.supersedes_review_sha256 is not None:
            result["supersedes_review_sha256"] = self.supersedes_review_sha256
        return result

    def write_new(self, path: str | Path) -> str:
        self.validate()
        target = Path(path)
        if target.exists():
            raise ContractError("STEP_REVIEW overwrite forbidden")
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self.to_mapping(), ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        target.write_text(payload, encoding="utf-8")
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def validate_source_review(path: str | Path, sidecar: str | Path) -> Mapping[str, Any]:
    review_path = Path(path)
    digest = sha256_file(review_path)
    if Path(sidecar).read_text(encoding="ascii").strip().split()[0] != digest:
        raise ContractError("SOURCE_REVIEW sidecar mismatch")
    raw = json.loads(review_path.read_text(encoding="utf-8"))
    required = {
        "schema_version", "source_run_root", "formal_study_result_sha256", "interval_contract_sha256",
        "source_business_revision", "source_schema_version", "registry_sha256",
        "factor_manifest_logical_hash", "label_manifest_logical_hashes", "reviewer", "review_policy",
        "reviewed_at_utc", "verdict",
    }
    if not isinstance(raw, dict) or set(raw) != required:
        raise ContractError("SOURCE_REVIEW fields differ")
    if raw["schema_version"] != "intraday_ml_source_review_v1" or raw["verdict"] != "advance":
        raise ContractError("SOURCE_REVIEW not approved")
    if raw["registry_sha256"] != "8e801248ca9fc013e2afa2c0902051bc1c038356f549e51a7a06c6e6dd2e0f01":
        raise ContractError("SOURCE_REVIEW registry differs")
    return raw


def candidate_identity(payload: Mapping[str, Any], family_slug: str) -> str:
    required = {
        "family", "preprocessing_mode", "feature_inventory_hash", "representation",
        "representation_version", "dimension", "model_hyperparameters", "half_life_H", "checkpoint",
    }
    forbidden = {"fold", "runtime_path", "seed"}
    if set(payload) != required or forbidden.intersection(payload):
        raise ContractError("candidate identity fields differ")
    return f"{family_slug}__{logical_hash(payload)[:12]}"
