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
from algobench.ml.contracts import ContractError, load_contract_bundle, logical_hash
from algobench.ml.selection import (
    FAMILY_PRIORITY, automatic_final_set, build_freeze_payload,
    representation_gates_from_oof,
)
from algobench.ml.random_forest_screening import (
    build_random_forest_design_contract_hash,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--daily-rankic", type=Path, action="append", required=True)
    parser.add_argument("--final-config-selection", type=Path, action="append", required=True)
    parser.add_argument("--rf-screening-decisions", type=Path, required=True)
    parser.add_argument("--seed-diagnostics", type=Path, action="append", required=True)
    parser.add_argument("--factor-signs", type=Path, required=True)
    parser.add_argument("--study-id", required=True)
    parser.add_argument("--code-revision", required=True)
    parser.add_argument("--environment-hash", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    try:
        bundle = load_contract_bundle(args.config_dir)
        dataset = json.loads(args.dataset_manifest.read_text(encoding="utf-8"))
        records = pd.concat([pd.read_parquet(path) for path in args.daily_rankic], ignore_index=True)
        required = {"date", "family", "daily_rankic"}
        if required - set(records):
            raise ContractError("Development OOF daily RankIC inputs lack required columns")
        daily: dict[str, list[float]] = {}
        canonical_dates = None
        for family in FAMILY_PRIORITY:
            frame = records.loc[records["family"] == family].sort_values("date")
            if frame.empty or frame["date"].duplicated().any():
                raise ContractError(f"family OOF daily coverage is absent/duplicated: {family}")
            dates = tuple(frame["date"].astype(str))
            if canonical_dates is None:
                canonical_dates = dates
            elif dates != canonical_dates:
                raise ContractError("cross-family OOF dates are not aligned")
            daily[family] = frame["daily_rankic"].astype(float).tolist()
        rf_screening = json.loads(
            args.rf_screening_decisions.read_text(encoding="utf-8")
        )
        if (
            rf_screening.get("schema_version")
            != "intraday_ml_rf_screening_result_v1"
            or rf_screening.get("status") != "complete"
            or rf_screening.get("restricted_label_roles_opened") != []
            or rf_screening.get("compatible_with_intraday_ml_exact_contract_v1")
            is not False
            or rf_screening.get("screening_contract_logical_hash")
            != logical_hash(bundle.screening)
        ):
            raise ContractError("RF screening decision artifact identity differs")
        exact: dict[str, dict[str, object]] = {}
        for path in args.final_config_selection:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("schema_version") != "intraday_ml_full_development_final_config_v1":
                raise ContractError(f"final config selection schema differs: {path}")
            for item in payload["selections"]:
                candidate = dict(item["candidate"])
                family = str(candidate.pop("family"))
                if family in exact:
                    raise ContractError(f"duplicate exact final family selection: {family}")
                if family == "random_forest":
                    for key in (
                        "rf_two_stage_contract", "stage1_candidate_count",
                        "stage2_candidate_count", "stage2_candidate_ids",
                        "rejected_candidate_ids", "screening_decision_hash",
                        "stage2_selection_hash", "screening_contract_logical_hash",
                        "study_identity",
                    ):
                        candidate[key] = item.get(key)
                    candidate["selection_universe_hash"] = rf_screening.get(
                        "selection_universe_hash"
                    )
                exact[family] = candidate
        seed_diagnostics = pd.concat([pd.read_parquet(path) for path in args.seed_diagnostics], ignore_index=True)
        gates = representation_gates_from_oof(records, seed_diagnostics)
        gate_values = gates["representation_gates"]
        factor_sign_payload = json.loads(args.factor_signs.read_text(encoding="utf-8"))
        factor_signs = factor_sign_payload.get("signs", {})
        factor_order = factor_sign_payload.get("factor_order", [])
        selection = automatic_final_set(daily, exact, representation_gates=gate_values)
        main = bundle.main
        payload = build_freeze_payload(
            selection, study_id=args.study_id,
            feature_hash=dataset["feature_inventory_logical_hash"],
            data_hash=sha256_file(args.dataset_manifest),
            candidate_table_hash=logical_hash(bundle.candidates),
            design_contract_hash=build_random_forest_design_contract_hash(
                base_design_hash=bundle.logical_hashes[
                    "intraday_ml_open5m_total127_v1"
                ],
                candidate_table_hash=bundle.logical_hashes[
                    "intraday_ml_candidate_tables_v2"
                ],
                protocol_contract_hash=bundle.logical_hashes[
                    "intraday_ml_stage_contracts_v2"
                ],
                screening_contract_hash=bundle.logical_hashes[
                    "intraday_ml_rf_screening_contract_v1"
                ],
            ),
            protocol_contract_hash=bundle.logical_hashes[
                "intraday_ml_stage_contracts_v2"
            ],
            screening_contract_hash=logical_hash(bundle.screening),
            selection_universe_hash=str(rf_screening["selection_universe_hash"]),
            study_identity=str(rf_screening["study_identity"]),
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
