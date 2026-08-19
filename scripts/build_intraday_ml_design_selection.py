#!/usr/bin/env python3
"""Build the automatic cross-family selection and executable freeze payload."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

import joblib
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle, logical_hash
from algobench.ml.development import DevelopmentDataset
from algobench.ml.metrics import daily_rankic
from algobench.ml.selection import (
    automatic_final_set, build_no_rf_freeze_payload,
    representation_gates_from_oof,
)


AE_FAMILIES = ("ae_ridge", "raw_plus_ae_ridge")
AE_SEEDS = (20260804, 20260817, 20260831)
DETAILED_SEED_COLUMNS = frozenset({
    "date", "fold_id", "family", "candidate_id", "seed_count",
    "seed_mean_rankic_min", "seed_mean_rankic_max", "seed_rankic_range",
    "seed_pairwise_score_spearman_median",
    *(f"seed_{seed}_daily_rankic" for seed in AE_SEEDS),
})
AGGREGATE_SEED_COLUMNS = frozenset({
    "date", "fold_id", "family", "candidate_id", "seed_count",
    "seed_rankic_range",
})
DAILY_RANKIC_EQUIVALENCE_ATOL = 1e-12
PREDICTION_EQUIVALENCE_ATOL = 1e-10
PREDICTION_EQUIVALENCE_RTOL = 1e-8


def _apply_seed_replay_eligibility(
    gates: dict[str, object], replay_audit: dict[str, object],
) -> None:
    if replay_audit.get("selection_eligible") is not False:
        return
    decisions = gates.get("representation_gates")
    evidence = gates.get("evidence")
    if not isinstance(decisions, dict) or not isinstance(evidence, dict):
        raise ContractError("representation gate payload differs")
    for family in AE_FAMILIES:
        item = evidence.get(family)
        if not isinstance(item, dict) or family not in decisions:
            raise ContractError("autoencoder representation gate evidence differs")
        decisions[family] = False
        item["passed"] = False
        item["stochastic_seed_evidence_status"] = "failed_closed_non_equivalent_replay"
        item["seed_replay_selection_eligible"] = False
    gates["stochastic_seed_evidence_policy"] = {
        "policy": "exact_frozen_evidence_required_else_fail_closed",
        "replay_selection_eligible": False,
        "affected_families": list(AE_FAMILIES),
        "replay_audit_sha256": str(replay_audit["audit_sha256"]),
    }


def _atomic_write_parquet(path: Path, frame: pd.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".parquet", dir=path.parent,
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        frame.to_parquet(temporary, index=False)
        with temporary.open("r+b") as handle:
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _replay_autoencoder_seed_diagnostics(
    *, aggregate: pd.DataFrame, daily_records: pd.DataFrame,
    dataset_manifest_path: Path, feature_root: Path, label_root: Path,
    model_bundle_path: Path, oof_path: Path, code_revision: str,
    runtime_compute_path: Path, output_root: Path,
) -> pd.DataFrame:
    """Recover selector-only seed evidence from frozen models without refitting."""

    if frozenset(aggregate.columns) != AGGREGATE_SEED_COLUMNS:
        raise ContractError("aggregate seed diagnostic schema differs")
    aggregate = aggregate.loc[aggregate["family"].isin(AE_FAMILIES)].copy()
    if (
        aggregate.empty
        or set(aggregate["family"].astype(str)) != set(AE_FAMILIES)
        or aggregate.duplicated(["date", "family"]).any()
        or set(aggregate["seed_count"].astype(int)) != {len(AE_SEEDS)}
        or not np.isfinite(aggregate["seed_rankic_range"].to_numpy(dtype=np.float64)).all()
        or (aggregate["seed_rankic_range"].to_numpy(dtype=np.float64) < 0).any()
    ):
        raise ContractError("aggregate autoencoder seed diagnostic identity differs")

    runtime = json.loads(runtime_compute_path.read_text(encoding="utf-8"))
    normalized = runtime.get("normalized_runtime_compute", {})
    torch_record = runtime.get("torch", {})
    if (
        runtime.get("schema_version") != "intraday_ml_runtime_compute_record_v1"
        or runtime.get("stage") != "autoencoder"
        or normalized.get("torch_num_threads") != 1
        or normalized.get("torch_num_interop_threads") != 1
        or torch_record.get("deterministic_algorithms") is not True
        or torch_record.get("float32_matmul_precision") != "highest"
    ):
        raise ContractError("frozen autoencoder replay runtime contract differs")
    import torch

    torch.use_deterministic_algorithms(True)
    torch.backends.cudnn.benchmark = False
    torch.backends.cudnn.deterministic = True
    torch.backends.mkldnn.enabled = True
    torch.set_float32_matmul_precision("highest")
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    manifest = json.loads(dataset_manifest_path.read_text(encoding="utf-8"))
    dataset = DevelopmentDataset(manifest, feature_root, label_root)
    bundle = joblib.load(model_bundle_path)
    if (
        not isinstance(bundle, dict)
        or bundle.get("batch") != "autoencoder"
        or bundle.get("business_revision") != code_revision
        or not isinstance(bundle.get("records"), list)
        or not isinstance(bundle.get("models"), dict)
    ):
        raise ContractError("frozen autoencoder model bundle identity differs")
    model_records = {
        str(item["key"]): item for item in bundle["records"]
        if isinstance(item, dict) and set(("key", "outer_fold", "family", "seed", "candidate_id")) <= set(item)
    }
    models = bundle["models"]
    if set(model_records) != set(models) or len(models) != 36:
        raise ContractError("frozen autoencoder model inventory differs")

    oof = pd.read_parquet(oof_path)
    required_oof = {
        "date", "code", "fold_id", "pipeline_id", "model_id", "candidate_id",
        "continuous_score", "prediction_valid", "business_revision", "data_manifest_hash",
    }
    if (
        required_oof - set(oof)
        or oof.duplicated(["date", "code", "pipeline_id"]).any()
        or set(oof["pipeline_id"].astype(str)) != set(AE_FAMILIES)
        or not (oof["pipeline_id"].astype(str) == oof["model_id"].astype(str)).all()
        or not oof["prediction_valid"].astype(bool).all()
        or set(oof["business_revision"].astype(str)) != {code_revision}
        or set(oof["data_manifest_hash"].astype(str)) != {sha256_file(dataset_manifest_path)}
    ):
        raise ContractError("frozen autoencoder OOF schema differs")

    daily = daily_records.loc[
        daily_records["family"].isin(AE_FAMILIES),
        ["date", "fold_id", "family", "candidate_id", "daily_rankic"],
    ].copy()
    if daily.duplicated(["date", "family"]).any() or len(daily) != len(aggregate):
        raise ContractError("autoencoder daily/seed coverage differs")
    joined = daily.merge(
        aggregate, on=["date", "fold_id", "family", "candidate_id"],
        how="inner", validate="one_to_one", suffixes=("", "_aggregate"),
    )
    if len(joined) != len(daily):
        raise ContractError("autoencoder daily/seed identity differs")

    output_rows: list[dict[str, object]] = []
    max_oof_score_abs_diff = 0.0
    prediction_equivalent = True
    max_ensemble_rankic_abs_diff = 0.0
    max_seed_range_abs_diff = 0.0
    for row in joined.sort_values(["date", "family"]).itertuples(index=False):
        date_value, fold_id, family, candidate_id = (
            str(row.date), str(row.fold_id), str(row.family), str(row.candidate_id),
        )
        day = dataset.day(date_value)
        if not day.data_valid:
            raise ContractError(f"autoencoder replay Development day invalid: {date_value}")
        seed_scores: list[np.ndarray] = []
        for seed in AE_SEEDS:
            key = f"{fold_id}|{family}|{seed}"
            record = model_records.get(key)
            model = models.get(key)
            if (
                record is None or model is None
                or str(record["candidate_id"]) != candidate_id
                or str(record["family"]) != family
                or str(record["outer_fold"]) != fold_id
                or int(record["seed"]) != seed
            ):
                raise ContractError(f"autoencoder replay model identity differs: {key}")
            score = np.asarray(model.predict(day.features), dtype=np.float64)
            if score.shape != (len(day.codes),) or not np.isfinite(score[day.prediction_mask]).all():
                raise ContractError(f"autoencoder replay score differs: {key}/{date_value}")
            seed_scores.append(score)

        ensemble = np.mean(seed_scores, axis=0)
        frozen = oof.loc[
            (oof["date"].astype(str) == date_value)
            & (oof["pipeline_id"].astype(str) == family)
        ]
        frozen = frozen.sort_values("code")
        expected_codes = day.codes[day.prediction_mask].astype(str)
        order = np.argsort(expected_codes)
        if (
            len(frozen) != int(day.prediction_mask.sum())
            or tuple(frozen["code"].astype(str)) != tuple(expected_codes[order])
            or set(frozen["fold_id"].astype(str)) != {fold_id}
            or set(frozen["candidate_id"].astype(str)) != {candidate_id}
        ):
            raise ContractError(f"autoencoder replay OOF keys differ: {family}/{date_value}")
        frozen_score = frozen["continuous_score"].to_numpy(dtype=np.float64)
        replay_score = ensemble[day.prediction_mask][order]
        score_diff = float(np.max(np.abs(frozen_score - replay_score)))
        max_oof_score_abs_diff = max(max_oof_score_abs_diff, score_diff)
        prediction_equivalent = prediction_equivalent and bool(np.allclose(
            frozen_score, replay_score,
            atol=PREDICTION_EQUIVALENCE_ATOL,
            rtol=PREDICTION_EQUIVALENCE_RTOL,
        ))

        mask = day.evaluation_mask
        seed_rankics = [daily_rankic(score[mask], day.raw_return[mask]) for score in seed_scores]
        pairwise = [
            daily_rankic(seed_scores[left][mask], seed_scores[right][mask])
            for left in range(len(seed_scores)) for right in range(left + 1, len(seed_scores))
        ]
        ensemble_rankic = daily_rankic(ensemble[mask], day.raw_return[mask])
        rankic_diff = abs(ensemble_rankic - float(row.daily_rankic))
        seed_range = float(max(seed_rankics) - min(seed_rankics))
        range_diff = abs(seed_range - float(row.seed_rankic_range))
        max_ensemble_rankic_abs_diff = max(max_ensemble_rankic_abs_diff, rankic_diff)
        max_seed_range_abs_diff = max(max_seed_range_abs_diff, range_diff)
        output_rows.append({
            "date": date_value, "fold_id": fold_id, "family": family,
            "candidate_id": candidate_id, "seed_count": len(AE_SEEDS),
            "seed_mean_rankic_min": float(min(seed_rankics)),
            "seed_mean_rankic_max": float(max(seed_rankics)),
            "seed_rankic_range": seed_range,
            "seed_pairwise_score_spearman_median": float(np.median(pairwise)),
            **{
                f"seed_{seed}_daily_rankic": float(value)
                for seed, value in zip(AE_SEEDS, seed_rankics, strict=True)
            },
        })

    replay = pd.DataFrame(output_rows).sort_values(["family", "date"]).reset_index(drop=True)
    if frozenset(replay.columns) != DETAILED_SEED_COLUMNS or len(replay) != len(aggregate):
        raise ContractError("replayed autoencoder seed diagnostic completeness differs")
    replay_path = output_root / "REPLAYED_AUTOENCODER_SEED_DIAGNOSTICS.parquet"
    _atomic_write_parquet(replay_path, replay)
    audit_path = output_root / "AUTOENCODER_SEED_DIAGNOSTIC_REPLAY_AUDIT.json"
    equivalent = (
        prediction_equivalent
        and max_ensemble_rankic_abs_diff <= DAILY_RANKIC_EQUIVALENCE_ATOL
        and max_seed_range_abs_diff <= DAILY_RANKIC_EQUIVALENCE_ATOL
    )
    audit = {
        "schema_version": "intraday_ml_autoencoder_seed_diagnostic_replay_audit_v1",
        "status": (
            "verified_exact_frozen_model_inference_replay"
            if equivalent else "non_equivalent_audit_only"
        ),
        "training_performed": False, "selection_changed_during_replay": False,
        "restricted_bridge_or_final_labels_accessed": False,
        "strict_daily_seed_diagnostic_equivalence": equivalent,
        "prediction_equivalence": prediction_equivalent,
        "selection_eligible": equivalent,
        "daily_rankic_equivalence_atol": DAILY_RANKIC_EQUIVALENCE_ATOL,
        "prediction_equivalence_atol": PREDICTION_EQUIVALENCE_ATOL,
        "prediction_equivalence_rtol": PREDICTION_EQUIVALENCE_RTOL,
        "business_revision": code_revision,
        "row_count": len(replay), "family_count": len(AE_FAMILIES),
        "seed_count": len(AE_SEEDS), "model_count": len(models),
        "max_oof_score_abs_diff": max_oof_score_abs_diff,
        "max_ensemble_rankic_abs_diff": max_ensemble_rankic_abs_diff,
        "max_seed_range_abs_diff": max_seed_range_abs_diff,
        "inputs": {
            "dataset_manifest": {"path": str(dataset_manifest_path.resolve()), "sha256": sha256_file(dataset_manifest_path)},
            "aggregate_seed_diagnostics": {"sha256": logical_hash(aggregate.to_dict(orient="records"))},
            "outer_refit_models": {"path": str(model_bundle_path.resolve()), "sha256": sha256_file(model_bundle_path)},
            "outer_oof": {"path": str(oof_path.resolve()), "sha256": sha256_file(oof_path)},
            "runtime_compute": {"path": str(runtime_compute_path.resolve()), "sha256": sha256_file(runtime_compute_path)},
        },
        "output": {"path": str(replay_path.resolve()), "sha256": sha256_file(replay_path)},
    }
    audit["audit_sha256"] = logical_hash(audit)
    atomic_write_json(audit_path, audit)
    return replay


def _final_config_candidates(path: Path) -> list[dict[str, object]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    schema = payload.get("schema_version")
    if schema == "intraday_ml_full_development_final_config_v1":
        if set(payload) != {
            "schema_version", "selection_universe_end", "selections",
            "validation_dates",
        }:
            raise ContractError(f"v1 final config fields differ: {path}")
        required_item_fields = {
            "acceptance_set", "candidate", "diagnostics", "family",
            "indices_sha256", "observed_best", "parsimony_heuristic",
            "seed", "selected_candidate_id",
        }
    elif schema == "intraday_ml_full_development_final_config_v2":
        if set(payload) != {"schema_version", "batch", "selections"}:
            raise ContractError(f"v2 final config fields differ: {path}")
        required_item_fields = {
            "candidate", "family", "final_acceptance_set",
            "final_observed_best", "outer_fold_id", "selected_candidate_id",
            "selection_indices_sha256", "status",
        }
    else:
        raise ContractError(f"final config selection schema differs: {path}")
    selections = payload.get("selections")
    if not isinstance(selections, list) or not selections:
        raise ContractError(f"final config selection inventory differs: {path}")
    candidates: list[dict[str, object]] = []
    for item in selections:
        if not isinstance(item, dict) or set(item) != required_item_fields:
            raise ContractError(f"final config selection item fields differ: {path}")
        candidate = item.get("candidate")
        if not isinstance(candidate, dict):
            raise ContractError(f"final config candidate differs: {path}")
        family = str(item.get("family", ""))
        if (
            candidate.get("family") != family
            or item.get("selected_candidate_id") != candidate.get("candidate_id")
            or (schema.endswith("_v2") and (
                item.get("outer_fold_id") is not None
                or item.get("status") != "selected"
            ))
        ):
            raise ContractError(f"final config selected candidate identity differs: {path}")
        candidates.append(dict(candidate))
    return candidates


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--daily-rankic", type=Path, action="append", required=True)
    parser.add_argument("--final-config-selection", type=Path, action="append", required=True)
    parser.add_argument("--seed-diagnostics", type=Path, action="append", required=True)
    parser.add_argument("--autoencoder-models", type=Path)
    parser.add_argument("--autoencoder-oof", type=Path)
    parser.add_argument("--autoencoder-runtime-compute", type=Path)
    parser.add_argument("--development-feature-root", type=Path)
    parser.add_argument("--development-label-root", type=Path)
    parser.add_argument("--factor-signs", type=Path, required=True)
    parser.add_argument("--study-id", required=True)
    parser.add_argument("--code-revision", required=True)
    parser.add_argument("--environment-hash", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    try:
        bundle = load_no_rf_contract_bundle(args.config_dir)
        dataset = json.loads(args.dataset_manifest.read_text(encoding="utf-8"))
        records = pd.concat([pd.read_parquet(path) for path in args.daily_rankic], ignore_index=True)
        required = {"date", "family", "daily_rankic"}
        if required - set(records):
            raise ContractError("Development OOF daily RankIC inputs lack required columns")
        daily: dict[str, list[float]] = {}
        canonical_dates = None
        for family in bundle.required_families:
            frame = records.loc[records["family"] == family].sort_values("date")
            if frame.empty or frame["date"].duplicated().any():
                raise ContractError(f"family OOF daily coverage is absent/duplicated: {family}")
            dates = tuple(frame["date"].astype(str))
            if canonical_dates is None:
                canonical_dates = dates
            elif dates != canonical_dates:
                raise ContractError("cross-family OOF dates are not aligned")
            daily[family] = frame["daily_rankic"].astype(float).tolist()
        exact: dict[str, dict[str, object]] = {}
        for path in args.final_config_selection:
            for candidate in _final_config_candidates(path):
                family = str(candidate.pop("family"))
                if family in exact:
                    raise ContractError(f"duplicate exact final family selection: {family}")
                if family == "random_forest":
                    raise ContractError("random_forest selection is forbidden by the no-RF contract")
                exact[family] = candidate
        args.output_root.mkdir(parents=True, exist_ok=True)
        seed_diagnostics = pd.concat([pd.read_parquet(path) for path in args.seed_diagnostics], ignore_index=True)
        ae_seed = seed_diagnostics.loc[seed_diagnostics["family"].isin(AE_FAMILIES)].copy()
        if DETAILED_SEED_COLUMNS - set(ae_seed.columns):
            replay_inputs = (
                args.autoencoder_models, args.autoencoder_oof,
                args.autoencoder_runtime_compute,
                args.development_feature_root, args.development_label_root,
            )
            if any(path is None for path in replay_inputs):
                raise ContractError("detailed autoencoder seed diagnostics absent and replay inputs incomplete")
            replay = _replay_autoencoder_seed_diagnostics(
                aggregate=seed_diagnostics,
                daily_records=records,
                dataset_manifest_path=args.dataset_manifest,
                feature_root=args.development_feature_root,
                label_root=args.development_label_root,
                model_bundle_path=args.autoencoder_models,
                oof_path=args.autoencoder_oof,
                code_revision=args.code_revision,
                runtime_compute_path=args.autoencoder_runtime_compute,
                output_root=args.output_root,
            )
            seed_diagnostics = pd.concat([
                seed_diagnostics.loc[~seed_diagnostics["family"].isin(AE_FAMILIES)],
                replay,
            ], ignore_index=True, sort=False)
        gates = representation_gates_from_oof(records, seed_diagnostics)
        replay_audit_path = args.output_root / "AUTOENCODER_SEED_DIAGNOSTIC_REPLAY_AUDIT.json"
        if replay_audit_path.is_file():
            replay_audit = json.loads(replay_audit_path.read_text(encoding="utf-8"))
            if replay_audit.get("audit_sha256") != logical_hash({
                key: value for key, value in replay_audit.items() if key != "audit_sha256"
            }):
                raise ContractError("autoencoder seed replay audit identity differs")
            _apply_seed_replay_eligibility(gates, replay_audit)
        gate_values = gates["representation_gates"]
        factor_sign_payload = json.loads(args.factor_signs.read_text(encoding="utf-8"))
        factor_signs = factor_sign_payload.get("signs", {})
        factor_order = factor_sign_payload.get("factor_order", [])
        selection = automatic_final_set(
            daily, exact, representation_gates=gate_values,
            family_priority=bundle.required_families,
            no_rf_identity=bundle.identity,
        )
        main = bundle.main
        payload = build_no_rf_freeze_payload(
            selection, study_id=args.study_id,
            feature_hash=dataset["feature_inventory_logical_hash"],
            data_hash=sha256_file(args.dataset_manifest),
            candidate_table_hash=logical_hash(bundle.candidates),
            identity=bundle.identity,
            no_rf_contract_hash=bundle.logical_hashes["no_rf_contract"],
            code_revision=args.code_revision, environment_hash=args.environment_hash,
            selection_rules=bundle.candidates["selection"], weight_rules=main["weights"],
            cv_rules=main["split"], metric_rules={
                "primary": "mean_daily_rankic", "rank_ties": "average",
                "development_reporting_mbb": {"block_length": 5, "replicates": 5000},
                "final_primary_mbb": {"block_length": 5, "replicates": 10000},
            },
            factor_signs=factor_signs,
            factor_order=factor_order,
        )
        selection_path = args.output_root / "AUTOMATIC_SELECTION.json"
        freeze_payload_path = args.output_root / "DESIGN_FREEZE_PAYLOAD.json"
        atomic_write_json(selection_path, selection)
        atomic_write_json(args.output_root / "REPRESENTATION_GATES.json", gates)
        atomic_write_json(freeze_payload_path, payload)
        print(json.dumps({
            "selection_path": str(selection_path.resolve()),
            "selection_sha256": sha256_file(selection_path),
            "freeze_payload_path": str(freeze_payload_path.resolve()),
            "freeze_payload_sha256": sha256_file(freeze_payload_path),
        }, sort_keys=True))
        return 0
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
