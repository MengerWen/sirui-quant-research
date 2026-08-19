"""Audited all-family post-hoc Final evaluation helpers.

This module never mutates or extends the original Design Freeze.  It exists
for the explicitly requested analysis after the formal Final labels were
already opened, and therefore marks every result as post-hoc/non-confirmatory.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from .artifacts import sha256_file
from .contracts import ContractError, logical_hash
from .metrics import daily_rankic
from .portfolio import requested_quantile_portfolio_returns
from .preprocessing import minimum_cross_section_count


REQUIRED_ALL14_FAMILIES = (
    "raw_ridge", "raw_lasso", "raw_elastic_net", "adaptive_lasso",
    "sparse_group_lasso", "pcr_ridge", "weighted_pls", "regression_tree",
    "pspline_gam", "ae_ridge", "raw_plus_ae_ridge", "hist_gbrt",
    "lightgbm", "xgboost",
)


def build_all14_posthoc_spec(
    selection: Mapping[str, Any], original_freeze: Mapping[str, Any],
) -> dict[str, Any]:
    """Bind all exact Development selections without claiming a new Freeze."""
    exact = selection.get("exact_family_selections")
    if not isinstance(exact, Mapping) or set(exact) != set(REQUIRED_ALL14_FAMILIES):
        raise ContractError("post-hoc all14 exact family selection inventory differs")
    if original_freeze.get("freeze_sha256") != "af019500dde9663e639d62a8a3e22a6cb3b59d5cde1aae4acafa29da847ba31b":
        raise ContractError("post-hoc source Design Freeze identity differs")

    core = {
        "schema_version": "intraday_ml_all14_posthoc_spec_v1",
        "scope": "posthoc_all14_final_after_formal_label_open",
        "formal_design_freeze_modified": False,
        "formal_final_evaluation_count_unchanged": 1,
        "labels_previously_opened": True,
        "refit_scope": "development_only",
        "bridge_executed": False,
        "original_freeze_sha256": original_freeze["freeze_sha256"],
        "selection_logical_sha256": selection.get("selection_logical_sha256"),
        "families": list(REQUIRED_ALL14_FAMILIES),
        "exact_family_selections": {
            family: dict(exact[family]) for family in REQUIRED_ALL14_FAMILIES
        },
    }
    spec_hash = logical_hash(core)
    pipelines: list[str] = []
    specs: dict[str, dict[str, Any]] = {}
    base_configs: dict[str, dict[str, Any]] = {}
    family_by_pipeline: dict[str, str] = {}
    for family in REQUIRED_ALL14_FAMILIES:
        selected = dict(exact[family])
        base_config = selected.pop("base_config", None)
        if not isinstance(base_config, Mapping):
            raise ContractError(f"post-hoc base config missing: {family}")
        candidate_id = str(selected.get("candidate_id", ""))
        if not candidate_id.startswith(f"{family}__"):
            raise ContractError(f"post-hoc candidate/family identity differs: {family}")
        pipeline_id = f"{candidate_id}__posthoc_all14={spec_hash[:12]}"
        selected["family"] = family
        required = {
            "candidate_id", "family", "base_id", "half_life_H",
            "hyperparameters", "checkpoint", "candidate_order",
        }
        if set(selected) != required:
            raise ContractError(f"post-hoc candidate fields differ: {family}")
        pipelines.append(pipeline_id)
        specs[pipeline_id] = selected
        base_configs[pipeline_id] = dict(base_config)
        family_by_pipeline[pipeline_id] = family

    primary = next(
        pipeline for pipeline in pipelines
        if family_by_pipeline[pipeline] == str(selection.get("primary_family"))
    )
    return {
        **core,
        "posthoc_spec_sha256": spec_hash,
        # The existing label-blind refit implementation binds prediction rows
        # through this field name.  Here it is explicitly the post-hoc spec
        # hash, not the original Design Freeze hash.
        "freeze_sha256": spec_hash,
        "primary_pipeline": primary,
        "final_pipelines": pipelines,
        "pipeline_specs": specs,
        "pipeline_base_configs": base_configs,
        "family_by_pipeline": family_by_pipeline,
        "single_factor_signs": dict(original_freeze["single_factor_signs"]),
        "single_factor_order": list(original_freeze["single_factor_order"]),
    }


def annualized_return_statistics(values: Sequence[float]) -> dict[str, float]:
    daily = np.asarray(values, dtype=np.float64)
    if daily.ndim != 1 or daily.size < 2 or not np.isfinite(daily).all():
        raise ContractError("daily portfolio return sequence is invalid")
    daily_std = float(np.std(daily, ddof=1))
    if daily_std <= 0.0:
        raise ContractError("daily portfolio return standard deviation is zero")
    daily_mean = float(np.mean(daily))
    return {
        "daily_mean_return": daily_mean,
        "daily_sample_std": daily_std,
        "annualized_mean_return": daily_mean * 252.0,
        "annualized_volatility": daily_std * math.sqrt(252.0),
        "annualized_sharpe": daily_mean / daily_std * math.sqrt(252.0),
    }


def evaluate_all14_predictions(
    spec: Mapping[str, Any], prediction_paths: Mapping[str, Path],
    *, final_label_root: Path,
) -> tuple[dict[str, Any], pd.DataFrame]:
    """Evaluate RankIC and the three requested Final gross portfolios."""
    if tuple(spec.get("families", ())) != REQUIRED_ALL14_FAMILIES:
        raise ContractError("post-hoc all14 family order differs")
    if set(prediction_paths) != set(REQUIRED_ALL14_FAMILIES):
        raise ContractError("post-hoc all14 prediction inventory differs")
    expected_dates: tuple[str, ...] | None = None
    summaries: dict[str, Any] = {}
    daily_records: list[dict[str, Any]] = []
    for family in REQUIRED_ALL14_FAMILIES:
        path = Path(prediction_paths[family])
        if not path.is_file():
            raise ContractError(f"post-hoc prediction file missing: {family}")
        prediction = pd.read_parquet(path)
        required = {"date", "code", "continuous_score", "prediction_valid"}
        if required - set(prediction) or prediction.duplicated(["date", "code"]).any():
            raise ContractError(f"post-hoc prediction schema/keys invalid: {family}")
        dates = tuple(sorted(prediction["date"].astype(str).unique()))
        if len(dates) != 55:
            raise ContractError(f"post-hoc Final date count differs: {family}")
        if expected_dates is None:
            expected_dates = dates
        elif dates != expected_dates:
            raise ContractError("post-hoc all14 Final dates are not aligned")

        rankics: list[float] = []
        portfolio: dict[str, list[float]] = {
            "long_top20_return": [],
            "short_bottom20_return": [],
            "long_short_top10_bottom10_return": [],
        }
        evaluated_rows = 0
        for value in dates:
            pred_day = prediction.loc[
                prediction["date"].astype(str) == value
            ].copy()
            label_path = final_label_root / f"date={value}.parquet"
            if not label_path.is_file():
                raise ContractError(f"post-hoc Final label shard missing: {value}")
            label = pd.read_parquet(
                label_path, columns=["date", "code", "raw_return"],
            )
            if label.duplicated(["date", "code"]).any():
                raise ContractError(f"post-hoc Final label keys duplicated: {value}")
            joined = pred_day.merge(
                label, on=["date", "code"], how="left", indicator=True,
                validate="one_to_one",
            )
            if not joined["_merge"].eq("both").all():
                raise ContractError(f"post-hoc prediction key lacks label: {family}/{value}")
            valid = (
                joined["prediction_valid"].astype(bool)
                & np.isfinite(joined["continuous_score"].to_numpy(dtype=np.float64))
                & np.isfinite(joined["raw_return"].to_numpy(dtype=np.float64))
            )
            if int(valid.sum()) < minimum_cross_section_count(len(joined)):
                raise ContractError(f"post-hoc Final coverage failed: {family}/{value}")
            score = joined.loc[valid, "continuous_score"].to_numpy(dtype=np.float64)
            raw_return = joined.loc[valid, "raw_return"].to_numpy(dtype=np.float64)
            if np.ptp(score) <= 1e-12:
                raise ContractError(f"post-hoc Final score is nonvarying: {family}/{value}")
            rankic = float(daily_rankic(score, raw_return))
            returns = requested_quantile_portfolio_returns(score, raw_return)
            rankics.append(rankic)
            for key, observed in returns.items():
                portfolio[key].append(float(observed))
            daily_records.append({
                "date": value, "family": family, "daily_rankic": rankic,
                "n_evaluation": int(valid.sum()), **returns,
            })
            evaluated_rows += int(valid.sum())
        summaries[family] = {
            "n_days": len(rankics),
            "n_evaluation_rows": evaluated_rows,
            "mean_daily_rankic": float(np.mean(rankics)),
            "portfolios": {
                key.removesuffix("_return"): annualized_return_statistics(values)
                for key, values in portfolio.items()
            },
            "prediction_path": str(path.resolve()),
            "prediction_sha256": sha256_file(path),
        }

    daily = pd.DataFrame(daily_records)
    if len(daily) != len(REQUIRED_ALL14_FAMILIES) * 55:
        raise ContractError("post-hoc all14 daily result row count differs")
    return {
        "schema_version": "intraday_ml_all14_posthoc_final_evaluation_v1",
        "status": "complete",
        "scope": "posthoc_nonconfirmatory_all14",
        "formal_design_freeze_modified": False,
        "formal_final_evaluation_count_unchanged": 1,
        "labels_were_already_open_before_this_analysis": True,
        "refit_scope": "development_only",
        "bridge_executed": False,
        "family_count": len(REQUIRED_ALL14_FAMILIES),
        "families": list(REQUIRED_ALL14_FAMILIES),
        "final_date_count": 55,
        "portfolio_contract": {
            "weighting": "equal_weight_fractional_decile_tie_preserving",
            "long_top20": "mean_return_of_score_top_20_percent",
            "short_bottom20": "negative_mean_return_of_score_bottom_20_percent",
            "long_short_top10_bottom10": "top_10_percent_mean_minus_bottom_10_percent_mean",
            "costs": "gross_no_fees_no_slippage",
            "sharpe": "daily_mean_over_sample_std_times_sqrt_252",
        },
        "models": summaries,
    }, daily


def validate_posthoc_result(
    spec: Mapping[str, Any], result: Mapping[str, Any], daily: pd.DataFrame,
) -> dict[str, Any]:
    failures: list[str] = []
    if result.get("status") != "complete":
        failures.append("result_not_complete")
    if tuple(result.get("families", ())) != REQUIRED_ALL14_FAMILIES:
        failures.append("family_inventory_differs")
    if set(result.get("models", {})) != set(REQUIRED_ALL14_FAMILIES):
        failures.append("model_summary_inventory_differs")
    expected_columns = {
        "date", "family", "daily_rankic", "n_evaluation",
        "long_top20_return", "short_bottom20_return",
        "long_short_top10_bottom10_return",
    }
    if set(daily) != expected_columns or len(daily) != 14 * 55:
        failures.append("daily_metrics_shape_differs")
    if daily.duplicated(["date", "family"]).any():
        failures.append("daily_metrics_keys_duplicated")
    if daily.select_dtypes(include=[np.number]).isna().any().any():
        failures.append("daily_metrics_nonfinite")
    if result.get("formal_design_freeze_modified") is not False:
        failures.append("formal_freeze_boundary_missing")
    if result.get("formal_final_evaluation_count_unchanged") != 1:
        failures.append("formal_evaluation_count_boundary_missing")
    if spec.get("original_freeze_sha256") != "af019500dde9663e639d62a8a3e22a6cb3b59d5cde1aae4acafa29da847ba31b":
        failures.append("original_freeze_identity_differs")
    return {
        "schema_version": "intraday_ml_all14_posthoc_validation_v1",
        "status": "passed" if not failures else "failed",
        "validator_passed": not failures,
        "failures": failures,
        "family_count": 14,
        "final_date_count": 55,
        "formal_final_evaluation_count_unchanged": 1,
    }
