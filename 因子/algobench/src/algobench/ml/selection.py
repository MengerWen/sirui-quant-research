"""Automatic cross-family champion and frozen Final-set selection."""

from __future__ import annotations

from typing import Any, Mapping, Sequence
import math
import hashlib
import re

import numpy as np

from .bootstrap import derive_seed, mbb_indices, paired_one_se
from .contracts import ContractError, logical_hash


FAMILY_PRIORITY = (
    "raw_ridge", "raw_lasso", "raw_elastic_net", "adaptive_lasso", "sparse_group_lasso",
    "pcr_ridge", "weighted_pls", "regression_tree", "pspline_gam", "ae_ridge",
    "raw_plus_ae_ridge", "random_forest", "adaboost", "hist_gbrt", "lightgbm", "xgboost",
)
REPRESENTATION_PRIORITY = ("pcr_ridge", "weighted_pls", "ae_ridge", "raw_plus_ae_ridge")
_HEX64 = re.compile(r"[0-9a-f]{64}")


def _screened_rf_selection_identity(
    exact_family_selections: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    rf = exact_family_selections.get("random_forest")
    required = {
        "rf_two_stage_contract", "stage1_candidate_count", "stage2_candidate_count",
        "stage2_candidate_ids", "rejected_candidate_ids", "screening_decision_hash",
        "stage2_selection_hash", "screening_contract_logical_hash",
        "selection_universe_hash", "study_identity", "candidate_id",
    }
    if not isinstance(rf, Mapping) or required - set(rf):
        raise ContractError("cross-family selector lacks two-stage RF selection identity")
    stage2_ids = tuple(str(value) for value in rf["stage2_candidate_ids"])
    rejected = tuple(str(value) for value in rf["rejected_candidate_ids"])
    hash_fields = (
        "screening_decision_hash", "stage2_selection_hash",
        "screening_contract_logical_hash", "selection_universe_hash", "study_identity",
    )
    if (
        rf["rf_two_stage_contract"] is not True
        or rf["stage1_candidate_count"] != 72
        or rf["stage2_candidate_count"] != 18
        or len(stage2_ids) != 18
        or len(set(stage2_ids)) != 18
        or len(rejected) != 54
        or len(set(rejected)) != 54
        or set(stage2_ids) & set(rejected)
        or str(rf["candidate_id"]) not in stage2_ids
        or any(_HEX64.fullmatch(str(rf[key])) is None for key in hash_fields)
    ):
        raise ContractError("cross-family selector received invalid two-stage RF selection identity")
    return {
        "study_identity": str(rf["study_identity"]),
        "screening_contract_logical_hash": str(rf["screening_contract_logical_hash"]),
        "selection_universe_hash": str(rf["selection_universe_hash"]),
        "screening_decision_hash": str(rf["screening_decision_hash"]),
        "stage2_selection_hash": str(rf["stage2_selection_hash"]),
        "selected_candidate_id": str(rf["candidate_id"]),
    }


def representation_gates_from_oof(oof_daily: Any, seed_diagnostics: Any) -> dict[str, Any]:
    """Evaluate every predictive representation gate from aligned Development OOF."""
    import pandas as pd

    if not isinstance(oof_daily, pd.DataFrame) or not {"date", "fold_id", "family", "daily_rankic"}.issubset(oof_daily):
        raise ContractError("representation gate OOF input schema differs")
    if not isinstance(seed_diagnostics, pd.DataFrame):
        raise ContractError("representation seed diagnostics must be a frame")
    raw = oof_daily.loc[oof_daily["family"] == "raw_ridge", ["date", "fold_id", "daily_rankic"]].rename(
        columns={"daily_rankic": "raw"},
    )
    if raw.empty or raw["date"].duplicated().any():
        raise ContractError("raw Ridge OOF anchor coverage differs")
    decisions: dict[str, bool] = {}
    evidence: dict[str, Any] = {}
    for family in REPRESENTATION_PRIORITY:
        challenger = oof_daily.loc[oof_daily["family"] == family, ["date", "fold_id", "daily_rankic"]].rename(
            columns={"fold_id": "challenger_fold", "daily_rankic": "challenger"},
        )
        joined = raw.merge(challenger, on="date", how="inner", validate="one_to_one")
        if len(joined) != len(raw) or not (joined["fold_id"] == joined["challenger_fold"]).all():
            raise ContractError(f"representation/raw OOF alignment differs: {family}")
        delta = (joined["challenger"] - joined["raw"]).to_numpy(dtype=np.float64)
        indices = mbb_indices(
            len(delta), block_length=5, replicates=5000,
            seed=derive_seed("representation_gate", fold="development", candidate=family, replicate="all"),
        )
        se = float(np.std(delta[indices].mean(axis=1), ddof=1))
        mean_delta = float(delta.mean())
        fold_means = joined.assign(delta=delta).groupby("fold_id")["delta"].mean()
        month_means = joined.assign(delta=delta, month=joined["date"].astype(str).str[:7]).groupby("month")["delta"].mean()
        positive_folds = int((fold_means > 0).sum())
        positive_months = int((month_means > 0).sum())
        seed_range = 0.0
        pairwise_median = 1.0
        stochastic_ok = True
        if family in {"ae_ridge", "raw_plus_ae_ridge"}:
            diag = seed_diagnostics.loc[seed_diagnostics["family"] == family].sort_values("date")
            seed_columns = [f"seed_{seed}_daily_rankic" for seed in (20260804, 20260817, 20260831)]
            if len(diag) != len(joined) or any(column not in diag or diag[column].isna().any() for column in seed_columns):
                raise ContractError(f"stochastic representation seed diagnostics differ: {family}")
            seed_means = [float(diag[column].mean()) for column in seed_columns]
            seed_range = max(seed_means) - min(seed_means)
            pairwise_median = float(diag["seed_pairwise_score_spearman_median"].median())
            stochastic_ok = seed_range <= 0.5 * se and pairwise_median >= 0.90
        passed = (
            mean_delta > se + 1e-12
            and positive_folds >= math.ceil(2 * len(fold_means) / 3)
            and positive_months >= math.ceil(0.60 * len(month_means))
            and stochastic_ok
        )
        decisions[family] = bool(passed)
        evidence[family] = {
            "mean_delta": mean_delta, "paired_mbb_se": se,
            "positive_outer_folds": positive_folds, "outer_fold_count": len(fold_means),
            "positive_months": positive_months, "month_count": len(month_means),
            "seed_mean_rankic_range": seed_range,
            "seed_pairwise_score_spearman_median": pairwise_median,
            "passed": bool(passed),
            "mbb_indices_sha256": hashlib.sha256(indices.astype("<i8").tobytes()).hexdigest(),
        }
    return {
        "schema_version": "intraday_ml_representation_gates_v1",
        "representation_gates": decisions, "evidence": evidence,
    }


def _validated_daily(
    values: Mapping[str, Sequence[float]], family_priority: Sequence[str] = FAMILY_PRIORITY,
) -> dict[str, np.ndarray]:
    result = {key: np.asarray(value, dtype=np.float64) for key, value in values.items()}
    priority = tuple(str(item) for item in family_priority)
    if not priority or len(priority) != len(set(priority)) or set(result) != set(priority):
        raise ContractError("cross-family selector requires the exact eligible family champions")
    lengths = {value.size for value in result.values()}
    if len(lengths) != 1 or next(iter(lengths)) < 5 or not all(np.isfinite(value).all() for value in result.values()):
        raise ContractError("cross-family daily RankIC must be finite and aligned")
    return result


def automatic_final_set(
    family_daily_rankic: Mapping[str, Sequence[float]],
    exact_family_selections: Mapping[str, Mapping[str, Any]],
    *,
    representation_gates: Mapping[str, bool],
    reporting_replicates: int = 5000,
    family_priority: Sequence[str] = FAMILY_PRIORITY,
    no_rf_identity: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Apply PLAN 6.8 without discretionary input or Final metrics."""
    priority = tuple(str(item) for item in family_priority)
    daily = _validated_daily(family_daily_rankic, priority)
    if set(exact_family_selections) != set(priority):
        raise ContractError("exact full-Development family selections are incomplete")
    if no_rf_identity is None:
        if priority != FAMILY_PRIORITY:
            raise ContractError("non-default selector universe requires no-RF identity")
        rf_selection_identity = _screened_rf_selection_identity(exact_family_selections)
    else:
        from .no_rf_contract import NO_RF_FAMILY

        if NO_RF_FAMILY in priority or NO_RF_FAMILY in exact_family_selections:
            raise ContractError("random_forest is forbidden in no-RF cross-family selection")
        required_identity = {
            "candidate_table_logical_hash", "design_logical_hash",
            "protocol_logical_hash", "manifest_hash", "selection_universe_hash",
            "study_identity",
        }
        if set(no_rf_identity) != required_identity or any(
            _HEX64.fullmatch(str(no_rf_identity[key])) is None for key in required_identity
        ):
            raise ContractError("no-RF cross-family study identity is invalid")
        rf_selection_identity = None
    if set(representation_gates) != set(REPRESENTATION_PRIORITY):
        raise ContractError("representation gate decisions are incomplete")
    cross = paired_one_se(
        daily, priority, block_length=5, replicates=reporting_replicates,
    )
    positive = [family for family in cross["acceptance_set"] if float(daily[family].mean()) > 0]
    if positive:
        primary_family = positive[0]
        status = "development_positive_champion"
        primary_role = "confirmatory_primary"
    else:
        primary_family = "raw_ridge"
        status = "no_development_positive_champion"
        primary_role = "preregistered_confirmatory_fallback"

    lgb, xgb = daily["lightgbm"], daily["xgboost"]
    if float((xgb - lgb).mean()) > float(np.std((xgb - lgb), ddof=1)):
        boosted = "xgboost"
    else:
        boosted = "lightgbm"
    eligible_representation = [name for name in REPRESENTATION_PRIORITY if representation_gates[name]]
    representation = None
    representation_selector = None
    if eligible_representation:
        representation_selector = paired_one_se(
            {name: daily[name] for name in eligible_representation},
            eligible_representation, block_length=5, replicates=reporting_replicates,
        )
        representation = representation_selector["acceptance_set"][0]

    family_order = [primary_family, "raw_ridge", "raw_elastic_net", boosted]
    if representation is not None:
        family_order.append(representation)
    family_order = list(dict.fromkeys(family_order))
    artifact_core = {
        "schema_version": "intraday_ml_automatic_selection_v1",
        "status": status, "primary_family": primary_family, "primary_role": primary_role,
        "family_order": family_order, "boosted_anchor_family": boosted,
        "representation_challenger_family": representation,
        "exact_family_selections": dict(exact_family_selections),
        "cross_family_observed_best": cross["observed_best"],
        "cross_family_acceptance_set": list(cross["acceptance_set"]),
        "cross_family_diagnostics": cross["diagnostics"],
        "cross_family_indices_sha256": cross["indices_sha256"],
        "representation_gates": dict(representation_gates),
        "representation_selector": None if representation_selector is None else {
            "observed_best": representation_selector["observed_best"],
            "acceptance_set": list(representation_selector["acceptance_set"]),
            "diagnostics": representation_selector["diagnostics"],
            "indices_sha256": representation_selector["indices_sha256"],
        },
        "rf_selection_identity": rf_selection_identity,
        "rf_contract_status": (
            "two_stage_screened" if no_rf_identity is None
            else "excluded_by_user_approved_contract"
        ),
        "no_rf_study_identity": None if no_rf_identity is None else dict(no_rf_identity),
        "selector_input_forbidden_metrics_absent": True,
        "discretionary_override_used": False,
    }
    selection_hash = logical_hash(artifact_core)
    pipelines: list[dict[str, Any]] = []
    for family in family_order:
        selected = dict(exact_family_selections[family])
        candidate_id = str(selected.get("candidate_id", ""))
        if not candidate_id.startswith(f"{family}__"):
            raise ContractError(f"exact selection candidate/family identity differs: {family}")
        pipeline_id = f"{candidate_id}__selection={selection_hash[:12]}"
        pipelines.append({"pipeline_id": pipeline_id, "family": family, **selected})
    result = dict(artifact_core)
    result.update({
        "selection_logical_sha256": selection_hash,
        "primary_pipeline": pipelines[0]["pipeline_id"],
        "final_pipelines": [item["pipeline_id"] for item in pipelines],
        "pipelines": pipelines,
    })
    return result


def build_freeze_payload(
    selection: Mapping[str, Any],
    *,
    study_id: str,
    feature_hash: str,
    data_hash: str,
    candidate_table_hash: str,
    design_contract_hash: str,
    protocol_contract_hash: str,
    screening_contract_hash: str,
    selection_universe_hash: str,
    study_identity: str,
    code_revision: str,
    environment_hash: str,
    selection_rules: Mapping[str, Any],
    weight_rules: Mapping[str, Any],
    cv_rules: Mapping[str, Any],
    metric_rules: Mapping[str, Any],
    factor_signs: Mapping[str, int],
    factor_order: Sequence[str],
) -> dict[str, Any]:
    pipelines = list(selection.get("pipelines", []))
    if not pipelines or len(pipelines) > 5:
        raise ContractError("automatic selection does not contain a valid Final set")
    if len(factor_signs) != 127 or len(factor_order) != 127 or set(factor_order) != set(factor_signs) or set(factor_signs.values()) - {-1, 1}:
        raise ContractError("frozen single-factor Development signs differ")
    rf_identity = selection.get("rf_selection_identity")
    if not isinstance(rf_identity, Mapping) or (
        rf_identity.get("study_identity") != study_identity
        or rf_identity.get("screening_contract_logical_hash")
        != screening_contract_hash
        or rf_identity.get("selection_universe_hash") != selection_universe_hash
    ):
        raise ContractError("freeze payload RF selection identity differs")
    return {
        "study_id": study_id, "feature_hash": feature_hash, "data_hash": data_hash,
        "preprocessing": "same_day_robust_z_clip10", "candidate_table_hash": candidate_table_hash,
        "design_contract_hash": design_contract_hash,
        "protocol_contract_hash": protocol_contract_hash,
        "screening_contract_hash": screening_contract_hash,
        "selection_universe_hash": selection_universe_hash,
        "study_identity": study_identity,
        "compatible_with_intraday_ml_exact_contract_v1": False,
        "selection_rules": dict(selection_rules), "weight_rules": dict(weight_rules),
        "cv_rules": dict(cv_rules), "metric_rules": dict(metric_rules),
        "primary_pipeline": selection["primary_pipeline"],
        "primary_role": selection["primary_role"],
        "selection_status": selection["status"],
        "selection_artifact_hash": selection["selection_logical_sha256"],
        "final_pipelines": list(selection["final_pipelines"]),
        "pipeline_specs": {
            item["pipeline_id"]: {
                key: item[key] for key in (
                    "candidate_id", "family", "base_id", "half_life_H",
                    "hyperparameters", "checkpoint", "candidate_order",
                )
            } for item in pipelines
        },
        "pipeline_base_configs": {item["pipeline_id"]: item["base_config"] for item in pipelines},
        "seeds": [20260804, 20260817, 20260831],
        "single_factor_signs": dict(factor_signs),
        "single_factor_order": list(factor_order),
        "single_factor_multiplicity": {
            "method": "Benjamini-Yekutieli", "q": 0.05,
            "block_length": 5, "replicates": 10000,
            "bh_sensitivity_only": True,
        },
        "code_revision": code_revision, "environment_hash": environment_hash,
    }


def build_no_rf_freeze_payload(
    selection: Mapping[str, Any],
    *,
    study_id: str,
    feature_hash: str,
    data_hash: str,
    candidate_table_hash: str,
    identity: Mapping[str, str],
    no_rf_contract_hash: str,
    code_revision: str,
    environment_hash: str,
    selection_rules: Mapping[str, Any],
    weight_rules: Mapping[str, Any],
    cv_rules: Mapping[str, Any],
    metric_rules: Mapping[str, Any],
    factor_signs: Mapping[str, int],
    factor_order: Sequence[str],
) -> dict[str, Any]:
    """Build the executable freeze payload for the no-RF selection universe."""

    pipelines = list(selection.get("pipelines", []))
    required_identity = {
        "candidate_table_logical_hash", "design_logical_hash",
        "protocol_logical_hash", "manifest_hash", "selection_universe_hash",
        "study_identity",
    }
    if (
        not pipelines or len(pipelines) > 5
        or selection.get("rf_contract_status") != "excluded_by_user_approved_contract"
        or set(identity) != required_identity
        or any(_HEX64.fullmatch(str(value)) is None for value in identity.values())
        or _HEX64.fullmatch(str(no_rf_contract_hash)) is None
    ):
        raise ContractError("no-RF automatic selection/freeze identity differs")
    if any(item.get("family") == "random_forest" for item in pipelines):
        raise ContractError("random_forest pipeline is forbidden in no-RF freeze")
    if (
        len(factor_signs) != 127 or len(factor_order) != 127
        or set(factor_order) != set(factor_signs)
        or set(factor_signs.values()) - {-1, 1}
    ):
        raise ContractError("frozen single-factor Development signs differ")
    return {
        "study_id": study_id, "feature_hash": feature_hash, "data_hash": data_hash,
        "preprocessing": "same_day_robust_z_clip10",
        "candidate_table_hash": candidate_table_hash,
        "design_contract_hash": identity["design_logical_hash"],
        "protocol_contract_hash": identity["protocol_logical_hash"],
        "no_rf_contract_hash": no_rf_contract_hash,
        "manifest_hash": identity["manifest_hash"],
        "selection_universe_hash": identity["selection_universe_hash"],
        "study_identity": identity["study_identity"],
        "compatible_with_intraday_ml_exact_contract_v1": False,
        "compatible_with_intraday_ml_rf_screening_contract_v1": False,
        "random_forest_status": "excluded_by_user_approved_contract",
        "selection_rules": dict(selection_rules), "weight_rules": dict(weight_rules),
        "cv_rules": dict(cv_rules), "metric_rules": dict(metric_rules),
        "primary_pipeline": selection["primary_pipeline"],
        "primary_role": selection["primary_role"],
        "selection_status": selection["status"],
        "selection_artifact_hash": selection["selection_logical_sha256"],
        "final_pipelines": list(selection["final_pipelines"]),
        "pipeline_specs": {
            item["pipeline_id"]: {
                key: item[key] for key in (
                    "candidate_id", "family", "base_id", "half_life_H",
                    "hyperparameters", "checkpoint", "candidate_order",
                )
            } for item in pipelines
        },
        "pipeline_base_configs": {
            item["pipeline_id"]: item["base_config"] for item in pipelines
        },
        "seeds": [20260804, 20260817, 20260831],
        "single_factor_signs": dict(factor_signs),
        "single_factor_order": list(factor_order),
        "single_factor_multiplicity": {
            "method": "Benjamini-Yekutieli", "q": 0.05,
            "block_length": 5, "replicates": 10000,
            "bh_sensitivity_only": True,
        },
        "code_revision": code_revision, "environment_hash": environment_hash,
    }


def build_attribution_unit_specs(
    fold_manifest: Mapping[str, Any],
    inner_selection_payloads: Sequence[Mapping[str, Any]],
    candidate_table: Mapping[str, Any],
    *,
    feature_hash: str,
    feature_names: Sequence[str],
    feature_metadata: Sequence[Mapping[str, Any]],
    correlation_clusters: Mapping[str, Mapping[str, Sequence[int]]],
    family_priority: Sequence[str] = FAMILY_PRIORITY,
    no_rf_contract: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve every OOF family champion to executable attribution work."""
    from .development import render_raw_linear_candidates
    from .model_adapters import render_predictive_candidates

    if len(feature_names) != 127:
        raise ContractError("attribution spec feature inventory differs")
    if len(feature_metadata) != 127 or [str(row.get("factor_id")) for row in feature_metadata] != list(feature_names):
        raise ContractError("attribution feature metadata order differs")
    raw = render_raw_linear_candidates(candidate_table, feature_hash)
    priority = tuple(str(item) for item in family_priority)
    if no_rf_contract is not None:
        from .no_rf_contract import validate_no_rf_family_universe

        validate_no_rf_family_universe(
            priority, no_rf_contract, purpose="attribution", require_complete=True,
        )
    predictive = render_predictive_candidates(
        candidate_table, tuple(family for family in priority if family not in {
            "raw_ridge", "raw_lasso", "raw_elastic_net",
        }),
        feature_hash=feature_hash,
    )
    candidates = {item.candidate_id: item for item in (*raw, *predictive)}
    base_rows = {
        (family["family_slug"], str(row["id"])): dict(row)
        for family in candidate_table["families"] for row in family["base_configs"]
    }
    selected: dict[tuple[str, str], str] = {}
    for payload in inner_selection_payloads:
        for item in payload.get("selections", []):
            if "outer_fold_id" not in item:
                continue
            key = (str(item["outer_fold_id"]), str(item["family"]))
            if key in selected:
                raise ContractError(f"duplicate OOF family selection: {key}")
            selected[key] = str(item["selected_candidate_id"])
    layer_groups = {
        "L1": list(range(0, 47)), "L2": list(range(47, 51)),
        "L3": list(range(51, 79)), "L4": list(range(79, 91)), "L5": list(range(91, 127)),
    }
    metadata_groups: dict[str, list[int]] = {}
    for index, row in enumerate(feature_metadata):
        for field in ("kind", "logical_factor_id", "source_scorer", "source_specification_id"):
            value = row.get(field)
            if value is not None:
                metadata_groups.setdefault(f"{field}:{value}", []).append(index)
        if row.get("kind") == "algorithm_purpose":
            logical = str(row.get("logical_factor_id", ""))
            purpose = logical.split("_", 1)[1].split("_", 1)[0] if "_" in logical else logical
            metadata_groups.setdefault(f"purpose_family:{purpose}", []).append(index)
    units: list[dict[str, Any]] = []
    for outer in fold_manifest["outer_folds"]:
        fold_id = str(outer["fold_id"])
        fold_clusters = correlation_clusters.get(fold_id)
        if not isinstance(fold_clusters, Mapping):
            raise ContractError(f"train-only correlation clusters absent: {fold_id}")
        for name, values in fold_clusters.items():
            indices = list(values)
            if len(indices) < 2 or min(indices) < 0 or max(indices) >= 127:
                raise ContractError(f"train-only correlation cluster invalid: {fold_id}/{name}")
        for family in priority:
            candidate_id = selected.get((fold_id, family))
            if candidate_id not in candidates:
                raise ContractError(f"OOF selected candidate is absent: {fold_id}/{family}")
            candidate = candidates[candidate_id]
            lofo: dict[str, list[int]] = {}
            if family == "raw_ridge":
                lofo.update({f"factor:{name}": [index] for index, name in enumerate(feature_names)})
                lofo.update({f"layer:{name}": values for name, values in layer_groups.items()})
                lofo.update({f"cluster:{name}": list(values) for name, values in fold_clusters.items()})
            elif family == "raw_elastic_net":
                lofo.update({f"layer:{name}": values for name, values in layer_groups.items()})
            elif family in {"lightgbm", "xgboost"}:
                lofo.update({f"layer:{name}": values for name, values in layer_groups.items()})
                lofo.update({f"cluster:{name}": list(values) for name, values in fold_clusters.items()})
            units.append({
                "unit_id": f"{fold_id}__{family}", "fold_id": fold_id,
                "train_dates": list(outer["train_dates"]),
                "validation_dates": list(outer["validation_dates"]),
                "candidate": {
                    "candidate_id": candidate.candidate_id, "family": candidate.family,
                    "base_id": candidate.base_id, "half_life_H": candidate.half_life,
                    "hyperparameters": dict(candidate.hyperparameters),
                    "checkpoint": getattr(candidate, "checkpoint", None),
                    "candidate_order": candidate.order,
                },
                "base_config": base_rows[(family, candidate.base_id)],
                "seeds": [20260804, 20260817, 20260831] if family in {
                    "random_forest", "adaboost", "lightgbm", "xgboost", "ae_ridge", "raw_plus_ae_ridge",
                } else [20260804],
                "shap_required": family in {
                    "regression_tree", "random_forest", "hist_gbrt", "lightgbm", "xgboost",
                },
                "lofo_groups": lofo,
                "permutation_groups": {
                    **metadata_groups,
                    **{f"cluster:{name}": list(values) for name, values in fold_clusters.items()},
                },
            })
    return {
        "schema_version": "intraday_ml_attribution_unit_specs_v1",
        "feature_names": list(feature_names), "layer_groups": layer_groups,
        "metadata_groups": metadata_groups,
        "correlation_clusters_by_fold": {
            fold: {key: list(value) for key, value in clusters.items()}
            for fold, clusters in correlation_clusters.items()
        },
        "units": units, "selection_eligible": False,
    }
