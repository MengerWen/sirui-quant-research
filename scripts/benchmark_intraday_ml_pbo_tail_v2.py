#!/usr/bin/env python3
"""Measure full-cardinality PBO-input and PBO tail work on frozen real values."""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import resource
import shutil
import sys
import tempfile
import time

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import load_no_rf_runtime_contract_bundle
from algobench.ml.pbo import compute_pbo
from algobench.ml.pbo_inputs import (
    PBO_DAILY_PARENT_FAMILIES,
    build_pbo_inputs,
    validate_pbo_input_bundle,
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--portfolio-diagnostics", type=Path, required=True)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    dataset_manifest = args.dataset_root / "dataset/MANIFEST.json"
    fold_manifest = args.dataset_root / "NESTED_FOLDS.json"
    manifest = json.loads(dataset_manifest.read_text(encoding="utf-8"))
    folds = json.loads(fold_manifest.read_text(encoding="utf-8"))
    bundle = load_no_rf_runtime_contract_bundle(args.config_dir)
    research = json.loads(
        (args.config_dir / "NO_RF_RESEARCH_CONTRACT_v2.json").read_text(
            encoding="utf-8",
        )
    )
    families = tuple(research["required_family_inventory"])
    if len(families) != 14 or set(families) != set(bundle.required_families) - {
        "random_forest", "adaboost",
    }:
        raise RuntimeError("PBO real-tail family inventory differs")
    permission = deepcopy(research["random_forest"])
    no_rf_contract = deepcopy(dict(bundle.no_rf))
    no_rf_contract["required_family_inventory"] = list(families)
    no_rf_contract["excluded_family_inventory"] = [
        {
            "family": family,
            "status": "excluded_by_user_approved_contract",
            "reason": "User explicitly excluded this family from future research",
        }
        for family in ("random_forest", "adaboost")
    ]
    no_rf_contract["adaboost"] = permission
    diagnostics = pd.read_parquet(args.portfolio_diagnostics)
    required = {"date", "pipeline_id", "continuous_gross_return"}
    if required - set(diagnostics) or len(diagnostics) != 292 * 14:
        raise RuntimeError("portfolio real-value carrier cardinality differs")
    fold_by_date = {
        str(value): str(outer["fold_id"])
        for outer in folds["outer_folds"]
        for value in outer["validation_dates"]
    }
    if len(fold_by_date) != 112:
        raise RuntimeError("outer OOF date inventory differs")
    started = time.perf_counter()
    frame = diagnostics.loc[
        diagnostics["date"].astype(str).isin(fold_by_date),
        ["date", "pipeline_id", "continuous_gross_return"],
    ].copy()
    frame["date"] = frame["date"].astype(str)
    frame["family"] = frame["pipeline_id"].astype(str).str.replace(
        "__real_cardinality_proxy", "", regex=False,
    )
    if len(frame) != 112 * 14 or set(frame["family"]) != set(families):
        raise RuntimeError("real PBO carrier does not cover every OOF family/date")
    frame["fold_id"] = frame["date"].map(fold_by_date)
    frame["candidate_id"] = frame["family"] + "__real_value_carrier"
    frame["daily_rankic"] = pd.to_numeric(
        frame["continuous_gross_return"], errors="raise",
    ).astype(np.float64)
    if not np.isfinite(frame["daily_rankic"].to_numpy()).all():
        raise RuntimeError("real PBO carrier values are nonfinite")
    proxy_assembly_seconds = time.perf_counter() - started

    identity = sha256_file(dataset_manifest)
    revision = "0" * 40
    study_identity = identity
    with tempfile.TemporaryDirectory(prefix="ml-pbo-real-tail-") as tmp:
        root = Path(tmp)
        parent_paths: dict[str, Path] = {}
        for role, role_families in PBO_DAILY_PARENT_FAMILIES.items():
            active = [family for family in families if family in role_families]
            part = frame.loc[
                frame["family"].isin(active),
                ["date", "fold_id", "family", "candidate_id", "daily_rankic"],
            ].sort_values(["date", "family"], kind="stable")
            path = root / "parents" / f"{role}.parquet"
            path.parent.mkdir(parents=True, exist_ok=True)
            part.to_parquet(path, index=False)
            parent_paths[role] = path
        output_root = root / "pbo_inputs"
        started = time.perf_counter()
        pbo_manifest = build_pbo_inputs(
            parent_paths, output_root,
            required_families=families,
            selection_universe_hash=identity,
            no_rf_contract_hash=identity,
            producer_revision=revision,
            study_id="real-pbo-tail-performance-gate",
            study_identity=study_identity,
            input_parent_producer_run_ids={
                role: f"real-performance-gate:{role}" for role in parent_paths
            },
        )
        pbo_inputs_seconds = time.perf_counter() - started
        matrix_path = Path(pbo_manifest["matrix_path"])
        order_path = Path(pbo_manifest["pipeline_order_path"])
        manifest_path = output_root / "PBO_INPUT_MANIFEST.json"
        started = time.perf_counter()
        order = validate_pbo_input_bundle(
            matrix_path, order_path, manifest_path,
            selection_universe_hash=identity,
            no_rf_contract_hash=identity,
            producer_revision=revision,
            study_id="real-pbo-tail-performance-gate",
            study_identity=study_identity,
        )
        matrix = np.load(matrix_path, allow_pickle=False)
        pbo = compute_pbo(
            matrix, order["pipeline_order"],
            pipeline_families=order["pipeline_families"],
            no_rf_contract=no_rf_contract,
        )
        pbo_seconds = time.perf_counter() - started
        if pbo.get("status") != "complete" or int(pbo["split_count"]) != 70:
            raise RuntimeError("formal PBO computation did not complete")
        matrix_sha256 = sha256_file(matrix_path)
        matrix_shape = list(matrix.shape)
        common_dates = int(pbo_manifest["common_date_count"])
        pipeline_count = int(pbo_manifest["pipeline_count"])
        shutil.rmtree(output_root)
    usage = resource.getrusage(resource.RUSAGE_SELF)
    payload = {
        "schema_version": "intraday_ml_real_pbo_tail_timing_v2",
        "status": "pass",
        "synthetic_or_sampled_data_used": False,
        "all_outer_oof_dates_used": True,
        "real_values_used": "full_real_portfolio_continuous_gross_return_value_carrier",
        "value_carrier_scientific_result_claimed": False,
        "proxy_assembly_seconds_not_charged": proxy_assembly_seconds,
        "dataset_manifest_sha256": identity,
        "portfolio_diagnostics": {
            "path": str(args.portfolio_diagnostics.resolve()),
            "sha256": sha256_file(args.portfolio_diagnostics),
        },
        "development_date_count": len(manifest["development_dates"]),
        "outer_oof_date_count": common_dates,
        "pipeline_count": pipeline_count,
        "matrix_shape": matrix_shape,
        "matrix_sha256": matrix_sha256,
        "pbo_inputs_stage_seconds": pbo_inputs_seconds,
        "pbo_stage_seconds": pbo_seconds,
        "cscv_split_count": 70,
        "peak_rss_bytes": int(usage.ru_maxrss) * 1024,
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
