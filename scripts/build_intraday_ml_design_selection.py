#!/usr/bin/env python3
"""Build the automatic cross-family selection and executable freeze payload."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import ContractError, load_no_rf_contract_bundle, logical_hash
from algobench.ml.selection import (
    automatic_final_set, build_no_rf_freeze_payload,
    representation_gates_from_oof,
)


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
        seed_diagnostics = pd.concat([pd.read_parquet(path) for path in args.seed_diagnostics], ignore_index=True)
        gates = representation_gates_from_oof(records, seed_diagnostics)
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
        args.output_root.mkdir(parents=True, exist_ok=True)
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
