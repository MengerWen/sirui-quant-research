#!/usr/bin/env python3
"""Measure real-data premodel validation and frozen task-graph control overhead."""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import resource
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import load_no_rf_runtime_contract_bundle, logical_hash
from algobench.ml.data import preflight_source
from algobench.ml.development import (
    build_predictive_task_graph, no_rf_predictive_batch_families,
    run_protocol_core,
)
from algobench.ml.raw_linear_runtime import raw_linear_execution_unit_count


def _activated_no_rf(base: dict, research: dict) -> dict:
    contract = deepcopy(base)
    required = list(research["required_family_inventory"])
    excluded = ("random_forest", "adaboost")
    contract["required_family_inventory"] = required
    contract["excluded_family_inventory"] = [
        {
            "family": family,
            "status": "excluded_by_user_approved_contract",
            "reason": "User explicitly excluded this family from future research",
        }
        for family in excluded
    ]
    contract["adaboost"] = deepcopy(research["adaboost"])
    return contract


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--source-registry", type=Path, required=True)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--resource-calibration", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    dataset_manifest = args.dataset_root / "dataset/MANIFEST.json"
    fold_manifest = args.dataset_root / "NESTED_FOLDS.json"
    feature_root = args.dataset_root / "dataset/features_same_day_robust_z_clip10"
    label_root = args.dataset_root / "dataset/labels_development"
    manifest = json.loads(dataset_manifest.read_text(encoding="utf-8"))
    if int(manifest.get("feature_count", 0)) != 127 or len(
        manifest.get("development_dates", ())
    ) != 292:
        raise RuntimeError("control-overhead dataset identity differs")

    started = time.perf_counter()
    source = preflight_source(
        args.source_root.resolve(), args.source_registry.resolve(),
    )
    source_preflight_seconds = time.perf_counter() - started

    with tempfile.TemporaryDirectory(prefix="ml-real-protocol-") as tmp:
        protocol_root = Path(tmp)
        started = time.perf_counter()
        protocol = run_protocol_core(
            dataset_manifest,
            feature_root=feature_root,
            label_root=label_root,
            output_root=protocol_root,
        )
        protocol_core_seconds = time.perf_counter() - started
        generated_fold = protocol_root / "NESTED_FOLDS.json"
        generated_fold_hash = sha256_file(generated_fold)
        frozen_fold_hash = sha256_file(fold_manifest)
        if generated_fold_hash != frozen_fold_hash:
            raise RuntimeError("protocol-core fold identity differs from frozen input")

    os.environ["ALGOBENCH_ML_RESOURCE_CALIBRATION"] = str(
        args.resource_calibration.resolve()
    )
    os.environ["ALGOBENCH_ML_RESOURCE_CALIBRATION_SHA256"] = sha256_file(
        args.resource_calibration
    )
    bundle = load_no_rf_runtime_contract_bundle(args.config_dir)
    research = json.loads(
        (args.config_dir / "NO_RF_RESEARCH_CONTRACT_v2.json").read_text(
            encoding="utf-8",
        )
    )
    required = tuple(research["required_family_inventory"])
    if len(required) != 14 or set(required) != set(bundle.required_families) - {
        "adaboost",
    }:
        raise RuntimeError("control-overhead v2 family universe differs")
    no_rf = _activated_no_rf(dict(bundle.no_rf), research)
    batches = no_rf_predictive_batch_families(required)
    model_stage_seconds: dict[str, float] = {}
    task_counts: dict[str, int] = {}
    inventory_hashes: dict[str, str] = {}

    started = time.perf_counter()
    task_counts["raw_linear"] = raw_linear_execution_unit_count(
        dataset_manifest, fold_manifest, bundle.candidates,
    )
    inventory_hashes["raw_linear"] = logical_hash({
        "unit_count": task_counts["raw_linear"],
        "families": ["raw_ridge", "raw_lasso", "raw_elastic_net"],
    })
    model_stage_seconds["raw_linear"] = time.perf_counter() - started

    for stage, families in batches.items():
        started = time.perf_counter()
        graph = build_predictive_task_graph(
            stage, dataset_manifest, fold_manifest, bundle.candidates,
            numerical_contract=bundle.numerical["numerical_contract"],
            runtime_compute=bundle.stages["runtime_compute"],
            producer_revision="0" * 40,
            batch_families=batches,
            no_rf_contract=no_rf,
        )
        inventory = graph.inventory_record()
        model_stage_seconds[stage] = time.perf_counter() - started
        task_counts[stage] = graph.total_units
        inventory_hashes[stage] = str(inventory["inventory_logical_hash"])
    expected_model_stages = {
        "raw_linear", "structural_predictive", "nonlinear",
        "advanced_sparse", "autoencoder",
    }
    if set(model_stage_seconds) != expected_model_stages:
        raise RuntimeError("control-overhead model stage inventory differs")
    usage = resource.getrusage(resource.RUSAGE_SELF)
    payload = {
        "schema_version": "intraday_ml_real_control_overhead_v3",
        "status": "pass",
        "synthetic_or_sampled_data_used": False,
        "all_rows_used": True,
        "development_row_count": int(protocol["development_row_count"]),
        "development_date_count": 292,
        "feature_count": 127,
        "dataset_manifest_sha256": sha256_file(dataset_manifest),
        "fold_inventory_sha256": frozen_fold_hash,
        "source_preflight_seconds": source_preflight_seconds,
        "source_preflight_proposal_logical_hash": logical_hash(source.proposal()),
        "protocol_core_seconds": protocol_core_seconds,
        "protocol_core_fold_repeat_exact": True,
        "model_stage_nonfit_graph_seconds": model_stage_seconds,
        "model_stage_frozen_task_counts": task_counts,
        "model_stage_inventory_logical_hashes": inventory_hashes,
        "model_fit_prediction_evaluation_included": False,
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
