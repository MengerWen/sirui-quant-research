"""Typed no-RF Development stage DAG and milestone boundary validators."""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from .contracts import ContractError, logical_hash
from .no_rf_contract import NO_RF_FAMILY, contains_adaboost, contains_random_forest


NO_RF_MODEL_STAGE_FAMILIES: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "raw_linear": ("raw_ridge", "raw_lasso", "raw_elastic_net"),
    "structural_predictive": ("pcr_ridge", "weighted_pls"),
    "nonlinear": (
        "regression_tree", "pspline_gam", "adaboost", "hist_gbrt",
        "lightgbm", "xgboost",
    ),
    "advanced_sparse": ("adaptive_lasso", "sparse_group_lasso"),
    "autoencoder": ("ae_ridge", "raw_plus_ae_ridge"),
})

DEVELOPMENT_WORK_STAGES = (
    "source_preflight", "dataset_build", "protocol_core", "raw_linear",
    "structural_predictive", "nonlinear", "advanced_sparse", "autoencoder",
    "structural_diagnosis", "combinations_portfolios", "attribution_inputs",
    "attribution", "pbo_inputs", "pbo",
)
DEVELOPMENT_REQUIRED_STAGES = (
    *DEVELOPMENT_WORK_STAGES, "development_review", "development_result_build",
)
FORBIDDEN_DEVELOPMENT_STAGES = (
    "freeze", "bridge", "final_prediction", "final_evaluation", "result_build",
)
FULL_LIFECYCLE_REQUIRED_STAGES = (
    "development_validate", "freeze", "final_prediction", "final_evaluation",
    "result_build",
)


@dataclass(frozen=True)
class DevelopmentStageSpec:
    stage: str
    required_parent_roles: tuple[str, ...]
    produced_artifact_roles: tuple[str, ...]
    families: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            not self.stage
            or len(self.required_parent_roles) != len(set(self.required_parent_roles))
            or len(self.produced_artifact_roles) != len(set(self.produced_artifact_roles))
            or not self.produced_artifact_roles
        ):
            raise ContractError(f"invalid Development stage spec: {self.stage}")


_MODEL_RESULTS = (
    "raw_linear_result", "structural_predictive_result", "nonlinear_result",
    "advanced_sparse_result", "autoencoder_result",
)
_MODEL_DAILY = (
    "raw_linear_daily_rankic", "structural_predictive_daily_rankic",
    "nonlinear_daily_rankic", "advanced_sparse_daily_rankic",
    "autoencoder_daily_rankic",
)
_MODEL_PREDICTIONS = (
    "raw_linear_oof_predictions", "structural_predictive_oof_predictions",
    "nonlinear_oof_predictions", "advanced_sparse_oof_predictions",
    "autoencoder_oof_predictions",
)
_MODEL_SELECTIONS = (
    "raw_linear_inner_selections", "structural_predictive_inner_selections",
    "nonlinear_inner_selections", "advanced_sparse_inner_selections",
    "autoencoder_inner_selections",
)
_MODEL_REFITS = (
    "raw_linear_outer_refit_models",
    "structural_predictive_outer_refit_models",
    "nonlinear_outer_refit_models",
    "advanced_sparse_outer_refit_models",
    "autoencoder_outer_refit_models",
)


DEVELOPMENT_STAGE_SPECS: tuple[DevelopmentStageSpec, ...] = (
    DevelopmentStageSpec("source_preflight", (), ("source_preflight_proposal",)),
    DevelopmentStageSpec(
        "dataset_build", ("source_preflight_proposal",),
        ("dataset_manifest", "dataset_build_result"),
    ),
    DevelopmentStageSpec(
        "protocol_core", ("dataset_manifest",),
        ("nested_fold_manifest", "protocol_core_result"),
    ),
    DevelopmentStageSpec(
        "raw_linear", ("dataset_manifest", "nested_fold_manifest", "protocol_core_result"),
        ("raw_linear_oof_predictions", "raw_linear_daily_rankic",
         "raw_linear_inner_selections", "raw_linear_final_config_selections",
         "raw_linear_outer_refit_models",
         "raw_linear_result"),
        NO_RF_MODEL_STAGE_FAMILIES["raw_linear"],
    ),
    DevelopmentStageSpec(
        "structural_predictive",
        ("dataset_manifest", "nested_fold_manifest", "protocol_core_result"),
        ("structural_predictive_oof_predictions", "structural_predictive_daily_rankic",
         "structural_predictive_inner_selections",
         "structural_predictive_final_config_selections",
         "structural_predictive_outer_refit_models",
         "structural_predictive_result"),
        NO_RF_MODEL_STAGE_FAMILIES["structural_predictive"],
    ),
    DevelopmentStageSpec(
        "nonlinear", ("dataset_manifest", "nested_fold_manifest", "protocol_core_result"),
        ("nonlinear_oof_predictions", "nonlinear_daily_rankic",
         "nonlinear_inner_selections", "nonlinear_final_config_selections",
         "nonlinear_outer_refit_models",
         "nonlinear_result"),
        NO_RF_MODEL_STAGE_FAMILIES["nonlinear"],
    ),
    DevelopmentStageSpec(
        "advanced_sparse", ("dataset_manifest", "nested_fold_manifest", "protocol_core_result"),
        ("advanced_sparse_oof_predictions", "advanced_sparse_daily_rankic",
         "advanced_sparse_inner_selections", "advanced_sparse_final_config_selections",
         "advanced_sparse_outer_refit_models",
         "advanced_sparse_result"),
        NO_RF_MODEL_STAGE_FAMILIES["advanced_sparse"],
    ),
    DevelopmentStageSpec(
        "autoencoder", ("dataset_manifest", "nested_fold_manifest", "protocol_core_result"),
        ("autoencoder_oof_predictions", "autoencoder_daily_rankic",
         "autoencoder_inner_selections", "autoencoder_final_config_selections",
         "autoencoder_outer_refit_models",
         "autoencoder_result"),
        NO_RF_MODEL_STAGE_FAMILIES["autoencoder"],
    ),
    DevelopmentStageSpec(
        "structural_diagnosis",
        ("dataset_manifest", "nested_fold_manifest", *_MODEL_RESULTS),
        ("correlation_clusters", "structural_diagnosis_result"),
    ),
    DevelopmentStageSpec(
        "combinations_portfolios", ("dataset_manifest", *_MODEL_PREDICTIONS),
        ("portfolio_diagnostics", "combinations_portfolios_result"),
    ),
    DevelopmentStageSpec(
        "attribution_inputs",
        ("dataset_manifest", "nested_fold_manifest", *_MODEL_SELECTIONS,
         "correlation_clusters"),
        ("attribution_unit_specs", "attribution_inputs_result"),
    ),
    DevelopmentStageSpec(
        "attribution", ("dataset_manifest", "attribution_unit_specs", *_MODEL_REFITS),
        ("attribution_result",),
    ),
    DevelopmentStageSpec(
        "pbo_inputs", _MODEL_DAILY,
        ("pbo_daily_rankic_matrix", "pbo_pipeline_order", "pbo_input_manifest",
         "pbo_inputs_result"),
    ),
    DevelopmentStageSpec(
        "pbo", ("pbo_daily_rankic_matrix", "pbo_pipeline_order", "pbo_input_manifest"),
        ("pbo_result",),
    ),
    DevelopmentStageSpec(
        "development_review",
        ("dataset_build_result", "protocol_core_result", *_MODEL_RESULTS,
         "structural_diagnosis_result", "combinations_portfolios_result",
         "attribution_inputs_result", "attribution_result", "pbo_inputs_result",
         "pbo_result"),
        ("development_review",),
    ),
    DevelopmentStageSpec(
        "development_result_build", ("development_review",),
        ("development_study_result",),
    ),
    DevelopmentStageSpec(
        "development_validate",
        ("development_review", "development_study_result"),
        ("development_validation_result",),
    ),
)

EXTERNAL_PARENT_ROLES: Mapping[str, str] = MappingProxyType({})


@dataclass(frozen=True)
class DevelopmentDag:
    specs: tuple[DevelopmentStageSpec, ...]
    required_families: tuple[str, ...]
    _by_stage: Mapping[str, DevelopmentStageSpec] = field(init=False, repr=False)
    _producer_by_role: Mapping[str, DevelopmentStageSpec] = field(init=False, repr=False)
    _topological_stages: tuple[str, ...] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        by_stage = {spec.stage: spec for spec in self.specs}
        if len(by_stage) != len(self.specs):
            raise ContractError("Development stage names must be unique")
        producer: dict[str, DevelopmentStageSpec] = {}
        for spec in self.specs:
            for role in spec.produced_artifact_roles:
                if role in producer:
                    raise ContractError(f"artifact role has multiple producers: {role}")
                producer[role] = spec
        missing = {
            role for spec in self.specs for role in spec.required_parent_roles
            if role not in producer and role not in EXTERNAL_PARENT_ROLES
        }
        if missing:
            raise ContractError(f"dangling parent artifact roles: {sorted(missing)}")
        object.__setattr__(self, "_by_stage", MappingProxyType(by_stage))
        object.__setattr__(self, "_producer_by_role", MappingProxyType(producer))
        object.__setattr__(self, "_topological_stages", self._topological_order())

    def _topological_order(self) -> tuple[str, ...]:
        dependencies = {
            spec.stage: {
                self._producer_by_role[role].stage
                for role in spec.required_parent_roles
                if role in self._producer_by_role
            }
            for spec in self.specs
        }
        ready = [spec.stage for spec in self.specs if not dependencies[spec.stage]]
        ordered: list[str] = []
        while ready:
            stage = min(ready, key=lambda item: tuple(self._by_stage).index(item))
            ready.remove(stage)
            ordered.append(stage)
            for candidate in self.specs:
                if stage in dependencies[candidate.stage]:
                    dependencies[candidate.stage].remove(stage)
                    if not dependencies[candidate.stage] and candidate.stage not in ordered:
                        ready.append(candidate.stage)
        if len(ordered) != len(self.specs):
            raise ContractError("Development artifact dependency graph contains a cycle")
        return tuple(ordered)

    @property
    def topological_stages(self) -> tuple[str, ...]:
        return self._topological_stages

    def stage(self, stage: str) -> DevelopmentStageSpec:
        try:
            return self._by_stage[stage]
        except KeyError as exc:
            raise ContractError(f"unknown Development stage: {stage}") from exc

    def producer_for(self, role: str) -> DevelopmentStageSpec:
        try:
            return self._producer_by_role[role]
        except KeyError as exc:
            raise ContractError(f"artifact role has no Development producer: {role}") from exc

    def inventory_record(self) -> dict[str, Any]:
        rows = [{
            "stage": spec.stage,
            "required_parent_roles": list(spec.required_parent_roles),
            "produced_artifact_roles": list(spec.produced_artifact_roles),
            "families": list(spec.families),
        } for spec in self.specs]
        return {
            "schema_version": "intraday_ml_no_rf_development_dag_v1",
            "stages": rows,
            "topological_stages": list(self.topological_stages),
            "external_parent_roles": dict(EXTERNAL_PARENT_ROLES),
            "dag_logical_hash": logical_hash({"stages": rows, "external": dict(EXTERNAL_PARENT_ROLES)}),
        }

    def validation_record(self) -> dict[str, Any]:
        rows = self.inventory_record()["stages"]
        rf_specs = [row for row in rows if NO_RF_FAMILY in row["families"]]
        rf_parents = [
            role for row in rows for role in row["required_parent_roles"]
            if role == NO_RF_FAMILY or role.startswith(f"{NO_RF_FAMILY}:")
        ]
        rf_outputs = [
            role for row in rows for role in row["produced_artifact_roles"]
            if role == NO_RF_FAMILY or role.startswith(f"{NO_RF_FAMILY}:")
        ]
        ada_specs = [row for row in rows if "adaboost" in row["families"]]
        ada_parents = [
            role for row in rows for role in row["required_parent_roles"]
            if role == "adaboost" or role.startswith("adaboost:")
        ]
        ada_outputs = [
            role for row in rows for role in row["produced_artifact_roles"]
            if role == "adaboost" or role.startswith("adaboost:")
        ]
        return {
            "DAG_TOPOLOGICAL_SORT_COMPLETE": len(self.topological_stages) == len(self.specs),
            "DANGLING_PARENT_ROLE_COUNT": 0,
            "CYCLIC_DEPENDENCY_COUNT": 0,
            "RF_CANDIDATE_COUNT": int(NO_RF_FAMILY in self.required_families),
            "RF_TASK_COUNT": len(rf_specs),
            "RF_DEPENDENCY_COUNT": len(rf_parents),
            "RF_PARENT_COUNT": len(rf_parents),
            "RF_OUTPUT_TARGET_COUNT": len(rf_outputs),
            "ADABOOST_CANDIDATE_COUNT": int("adaboost" in self.required_families),
            "ADABOOST_TASK_COUNT": len(ada_specs),
            "ADABOOST_DEPENDENCY_COUNT": len(ada_parents),
            "ADABOOST_PARENT_COUNT": len(ada_parents),
            "ADABOOST_OUTPUT_TARGET_COUNT": len(ada_outputs),
            "FREEZE_STAGE_IN_DEVELOPMENT_GRAPH": "freeze" in self._by_stage,
            "FINAL_STAGE_IN_DEVELOPMENT_GRAPH": any(
                item in self._by_stage for item in ("bridge", "final_prediction", "final_evaluation")
            ),
            "DAG_LOGICAL_HASH": self.inventory_record()["dag_logical_hash"],
        }


def build_no_rf_development_dag(required_families: Sequence[str]) -> DevelopmentDag:
    required = tuple(str(item) for item in required_families)
    expected = tuple(family for stage in NO_RF_MODEL_STAGE_FAMILIES.values() for family in stage)
    admitted = {frozenset(expected), frozenset(
        family for family in expected if family != "adaboost"
    )}
    if (
        not required or len(required) != len(set(required)) or NO_RF_FAMILY in required
        or frozenset(required) not in admitted
    ):
        raise ContractError("no-RF Development required-family inventory differs")
    specs = tuple(
        DevelopmentStageSpec(
            spec.stage, spec.required_parent_roles, spec.produced_artifact_roles,
            tuple(family for family in spec.families if family in required),
        )
        for spec in DEVELOPMENT_STAGE_SPECS
    )
    return DevelopmentDag(specs, required)


def validate_no_rf_study_manifest_identity(
    manifest: Mapping[str, Any], *, identity: Mapping[str, str],
    required_families: Sequence[str],
) -> None:
    manifest_identity = manifest.get("identities")
    scientific_keys = {
        "candidate_table_logical_hash", "design_logical_hash",
        "protocol_logical_hash", "selection_universe_hash",
    }
    if (
        manifest.get("schema_version") != "intraday_ml_no_rf_study_manifest_v1"
        or not isinstance(manifest_identity, Mapping)
        or set(manifest_identity) != {
            *scientific_keys, "manifest_hash", "study_identity",
        }
        or any(
            manifest_identity.get(key) != identity.get(key)
            for key in scientific_keys
        )
        or any(
            len(str(value)) != 64
            or any(char not in "0123456789abcdef" for char in str(value))
            for value in manifest_identity.values()
        )
        or manifest_identity.get("study_identity") != logical_hash({
            key: value for key, value in manifest_identity.items()
            if key != "study_identity"
        })
        or manifest.get("required_family_inventory") != list(required_families)
        or manifest.get("excluded_family_inventory") != (
            [NO_RF_FAMILY, "adaboost"]
            if "adaboost" not in required_families else [NO_RF_FAMILY]
        )
        or manifest.get("final_label_capability_open") is not False
        or contains_random_forest(manifest.get("runs", ()))
        or (
            "adaboost" not in required_families
            and contains_adaboost(manifest.get("runs", ()))
        )
    ):
        raise ContractError("no-RF study manifest identity/family/capability differs")


def _active_runs(runs: Sequence[Mapping[str, Any]]) -> tuple[Mapping[str, Any], ...]:
    active = tuple(item for item in runs if not item.get("superseded_by_run_id"))
    if any(contains_random_forest(item) for item in active):
        raise ContractError("random_forest run/artifact is forbidden")
    return active


def _validate_stage_set(
    runs: Sequence[Mapping[str, Any]], required_stages: Sequence[str], *, allow_stages: Sequence[str] = (),
) -> tuple[Mapping[str, Any], ...]:
    # Terminal failures remain in the study manifest as audit evidence, but
    # they are not milestone producers.  Only a complete validated run can
    # satisfy a required stage or count as an extra/duplicate producer.
    active = tuple(
        item for item in _active_runs(runs)
        if item.get("status") == "complete"
        and item.get("validator_passed") is True
    )
    by_stage: dict[str, list[Mapping[str, Any]]] = {}
    for run in active:
        by_stage.setdefault(str(run.get("stage")), []).append(run)
    required = set(required_stages)
    missing = required - set(by_stage)
    extras = set(by_stage) - required - set(allow_stages)
    duplicates = sorted(stage for stage in required if len(by_stage.get(stage, ())) != 1)
    if missing or extras or duplicates:
        raise ContractError(
            f"milestone stage set differs: missing={sorted(missing)} extra={sorted(extras)} "
            f"duplicate={duplicates}"
        )
    selected = tuple(by_stage[stage][0] for stage in required_stages)
    return selected


def validate_development_work_stage_runs(
    runs: Sequence[Mapping[str, Any]], required_families: Sequence[str],
) -> dict[str, Any]:
    active = _active_runs(runs)
    forbidden = sorted({str(item.get("stage")) for item in active} & set(FORBIDDEN_DEVELOPMENT_STAGES))
    if forbidden:
        raise ContractError(f"forbidden lifecycle stage in Development milestone: {forbidden}")
    selected = _validate_stage_set(active, DEVELOPMENT_WORK_STAGES)
    observed = tuple(
        family for stage in NO_RF_MODEL_STAGE_FAMILIES
        for run in selected if run.get("stage") == stage
        for family in run.get("family_inventory", ())
    )
    required = tuple(str(item) for item in required_families)
    if len(observed) != len(set(observed)) or set(observed) != set(required):
        raise ContractError("Development required-family completion inventory differs")
    return {"work_stage_count": len(selected), "required_family_count": len(required)}


def validate_development_result_stage_runs(
    runs: Sequence[Mapping[str, Any]], required_families: Sequence[str],
) -> dict[str, Any]:
    active = _active_runs(runs)
    required = (*DEVELOPMENT_WORK_STAGES, "development_review")
    _validate_stage_set(active, required)
    validate_development_work_stage_runs(
        [item for item in active if item.get("stage") in DEVELOPMENT_WORK_STAGES],
        required_families,
    )
    return {"result_input_stage_count": len(required), "development_review_present": True}


def validate_stage_parent_roles(stage: str, parents: Sequence[Mapping[str, Any]]) -> None:
    spec = next((item for item in DEVELOPMENT_STAGE_SPECS if item.stage == stage), None)
    if spec is None:
        raise ContractError(f"unknown typed Development stage: {stage}")
    roles = tuple(str(item.get("role", "")) for item in parents)
    if len(roles) != len(set(roles)) or set(roles) != set(spec.required_parent_roles):
        raise ContractError(
            f"{stage} parent role inventory differs: expected={sorted(spec.required_parent_roles)} "
            f"observed={sorted(roles)}"
        )


def validate_development_stage_runs(
    runs: Sequence[Mapping[str, Any]], required_families: Sequence[str],
) -> dict[str, bool]:
    active = _active_runs(runs)
    forbidden = sorted({str(item.get("stage")) for item in active} & set(FORBIDDEN_DEVELOPMENT_STAGES))
    if forbidden:
        raise ContractError(f"forbidden lifecycle stage in Development milestone: {forbidden}")
    _validate_stage_set(active, DEVELOPMENT_REQUIRED_STAGES)
    validate_development_work_stage_runs(
        [item for item in active if item.get("stage") in DEVELOPMENT_WORK_STAGES],
        required_families,
    )
    return {
        "DEVELOPMENT_COMPLETE": True,
        "FULL_LIFECYCLE_COMPLETE": False,
        "VALIDATOR_PASSED": True,
        "ELIGIBLE_AS_PARENT_FOR_DESIGN_FREEZE": True,
        "ELIGIBLE_AS_PARENT_FOR_BRIDGE": False,
        "ELIGIBLE_AS_PARENT_FOR_FINAL": False,
        "READY_FOR_DESIGN_FREEZE": True,
        "BRIDGE_AUTHORIZED": False,
        "FINAL_AUTHORIZED": False,
        "FINAL_LABEL_CAPABILITY_OPEN": False,
    }


def _parent_hash(run: Mapping[str, Any], role: str) -> str | None:
    matches = [item for item in run.get("parent_artifacts", ()) if item.get("role") == role]
    if len(matches) != 1:
        return None
    value = str(matches[0].get("sha256", ""))
    return value if len(value) == 64 else None


def validate_full_lifecycle_stage_runs(
    runs: Sequence[Mapping[str, Any]], *, development_validation_sha256: str,
    require_result_build: bool = True,
) -> dict[str, bool]:
    if len(development_validation_sha256) != 64:
        raise ContractError("Development validation artifact hash is invalid")
    required_stages = (
        FULL_LIFECYCLE_REQUIRED_STAGES
        if require_result_build else FULL_LIFECYCLE_REQUIRED_STAGES[:-1]
    )
    selected = _validate_stage_set(
        runs, required_stages, allow_stages=DEVELOPMENT_REQUIRED_STAGES,
    )
    by_stage = {str(item["stage"]): item for item in selected}
    positions = {
        str(item.get("stage")): index for index, item in enumerate(_active_runs(runs))
    }
    ordered = [positions[stage] for stage in required_stages]
    if ordered != sorted(ordered):
        raise ContractError("full lifecycle temporal order differs")
    if _parent_hash(by_stage["freeze"], "development_validation_result") != development_validation_sha256:
        raise ContractError("freeze did not consume the exact validated Development parent")
    prediction_parents = tuple(
        str(item.get("role", ""))
        for item in by_stage["final_prediction"].get("parent_artifacts", ())
    )
    if (
        _parent_hash(by_stage["final_prediction"], "design_freeze") is None
        or "dataset_manifest" not in prediction_parents
        or any("bridge" in role.lower() for role in prediction_parents)
    ):
        raise ContractError("Development-only Final prediction parent contract differs")
    if _parent_hash(by_stage["final_evaluation"], "final_label_access_review") is None:
        raise ContractError("Final label capability review is absent")
    completed_final_evaluations = [
        item for item in runs
        if item.get("stage") == "final_evaluation"
        and item.get("status") == "complete"
        and item.get("validator_passed") is True
    ]
    if len(completed_final_evaluations) != 1:
        raise ContractError("exactly one completed Final evaluation is required")
    return {
        "DEVELOPMENT_COMPLETE": True,
        "FULL_LIFECYCLE_COMPLETE": True,
        "VALIDATOR_PASSED": True,
        "BRIDGE_EXECUTED": False,
        "REFIT_SCOPE": "development_only",
        "FINAL_EVALUATION_COUNT": 1,
    }
