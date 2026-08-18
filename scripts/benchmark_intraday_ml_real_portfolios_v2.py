#!/usr/bin/env python3
"""Measure portfolio-stage overhead at exact frozen real OOF cardinality."""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import resource
import sys
import time

import numpy as np
import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.contracts import load_no_rf_runtime_contract_bundle
from algobench.ml.development import DevelopmentDataset, run_combinations_portfolios


FAMILIES = (
    "raw_ridge", "raw_lasso", "raw_elastic_net", "adaptive_lasso",
    "sparse_group_lasso", "pcr_ridge", "weighted_pls", "regression_tree",
    "pspline_gam", "ae_ridge", "raw_plus_ae_ridge", "hist_gbrt",
    "lightgbm", "xgboost",
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset-root", type=Path, required=True)
    parser.add_argument("--config-dir", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--reference-portfolio", type=Path)
    args = parser.parse_args()
    args.output_root.mkdir(parents=True, exist_ok=True)
    manifest_path = args.dataset_root / "dataset/MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    no_rf_contract = deepcopy(dict(
        load_no_rf_runtime_contract_bundle(args.config_dir).no_rf
    ))
    no_rf_contract["required_family_inventory"] = list(FAMILIES)
    no_rf_contract["excluded_family_inventory"] = [
        {
            "family": str(family),
            "status": "excluded_by_user_approved_contract",
            "reason": "User explicitly excluded this family from future research",
        }
        for family in ("random_forest", "adaboost")
    ]
    no_rf_contract["adaboost"] = deepcopy(no_rf_contract["random_forest"])
    dataset = DevelopmentDataset(
        manifest,
        args.dataset_root / "dataset/features_same_day_robust_z_clip10",
        args.dataset_root / "dataset/labels_development",
    )
    pipeline_ids = np.asarray([
        f"{family}__real_cardinality_proxy" for family in FAMILIES
    ])
    started = time.perf_counter()
    frames = []
    source_row_count = 0
    for value in manifest["development_dates"]:
        day = dataset.day(value)
        mask = day.prediction_mask
        codes = day.codes[mask].astype(str)
        scores = day.features[mask, :len(FAMILIES)]
        source_row_count += len(codes)
        frames.append(pd.DataFrame({
            "date": np.repeat(str(value), len(codes) * len(FAMILIES)),
            "code": np.tile(codes, len(FAMILIES)),
            "pipeline_id": np.repeat(pipeline_ids, len(codes)),
            "continuous_score": scores.T.reshape(-1),
            "prediction_valid": True,
        }))
    proxy = pd.concat(frames, ignore_index=True)
    del frames
    assembly_seconds = time.perf_counter() - started
    proxy_path = args.output_root / "REAL_CARDINALITY_OOF_PROXY.parquet"
    started = time.perf_counter()
    proxy.to_parquet(proxy_path, index=False)
    proxy_write_seconds = time.perf_counter() - started
    proxy_sha256 = sha256_file(proxy_path)
    proxy_bytes = proxy_path.stat().st_size
    del proxy

    portfolio_root = args.output_root / "portfolio_output"
    portfolio_root.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    result = run_combinations_portfolios(
        (proxy_path,), manifest_path,
        feature_root=(
            args.dataset_root / "dataset/features_same_day_robust_z_clip10"
        ),
        label_root=args.dataset_root / "dataset/labels_development",
        output_root=portfolio_root,
        no_rf_contract=no_rf_contract,
    )
    portfolio_seconds = time.perf_counter() - started
    output_portfolio = Path(result["portfolio_path"])
    equivalence = None
    if args.reference_portfolio is not None:
        reference_frame = pd.read_parquet(args.reference_portfolio)
        output_frame = pd.read_parquet(output_portfolio)
        try:
            pd.testing.assert_frame_equal(
                reference_frame, output_frame,
                check_exact=True, check_like=False,
            )
            equivalence = True
        except AssertionError:
            equivalence = False
    proxy_path.unlink()
    payload = {
        "schema_version": "intraday_ml_real_portfolio_overhead_gate_v2",
        "status": "pass" if equivalence is not False else "fail",
        "synthetic_or_sampled_data_used": False,
        "all_rows_used": True,
        "real_values_used": (
            "first_14_frozen_factor_columns_only_as_value-insensitive_"
            "full-cardinality_OOF_stage_inputs"
        ),
        "model_fit_or_prediction_cost_included": False,
        "development_date_count": len(manifest["development_dates"]),
        "source_row_count": source_row_count,
        "pipeline_count": len(FAMILIES),
        "oof_cardinality": source_row_count * len(FAMILIES),
        "proxy_assembly_seconds_not_charged": assembly_seconds,
        "proxy_write_seconds_not_charged": proxy_write_seconds,
        "proxy_parquet_sha256": proxy_sha256,
        "proxy_parquet_bytes": proxy_bytes,
        "proxy_deleted_after_measurement": True,
        "portfolio_stage_seconds": portfolio_seconds,
        "portfolio_result": result,
        "reference_portfolio_sha256": (
            None if args.reference_portfolio is None
            else sha256_file(args.reference_portfolio)
        ),
        "output_portfolio_sha256": sha256_file(output_portfolio),
        "legacy_merge_equivalence_measured": equivalence is not None,
        "legacy_merge_frame_exact": equivalence,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    atomic_write_json(args.output_root / "PORTFOLIO_OVERHEAD.json", payload)
    print(json.dumps(payload, sort_keys=True))
    return 0 if payload["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
