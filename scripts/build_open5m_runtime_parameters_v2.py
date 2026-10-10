#!/usr/bin/env python3
"""Publish validated v2 parameters or a one-day constant-R19 binding regression."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

import pandas as pd
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_grouped_kernel_parameters import TABLE_SCHEMA, table_from_reference
from algobench.formal_runtime_v2 import build_runtime_parameters_v2, structural_binding_v2, REESTIMATED_GROUPS
from algobench.formal_structural_binding import validate_runtime_parameters, resolve_stock_structural_scales, KERNEL_FIELDS
from algobench.grouped_kernel_calibration import file_sha256
from algobench.ml.artifacts import atomic_write_json

R19_CONTENT_SHA256 = "40513893b34f31abf82ea5c7e54aa5d3be15456169e05ef0a52cd84f68826f27"


def constant_regression_table(reference, runtime, runtime_path, date, output_root, revision):
    table = table_from_reference(reference)
    if output_root.exists() and any(output_root.iterdir()):
        raise ValueError("constant regression table requires a fresh directory")
    receipt = table.files.get(date)
    if receipt is None:
        raise ValueError("regression date is missing from the accepted parameter table")
    path = table.root / receipt["path"]
    if file_sha256(path) != receipt["sha256"]:
        raise ValueError("source parameter shard hash mismatch")
    frame = pd.read_parquet(path, columns=["date", "code"])
    for kernel in KERNEL_FIELDS:
        frame[kernel] = runtime["parameters"][kernel]
        frame[kernel + "__level"] = "shared"
        frame[kernel + "__stock_bucket"] = -1
        frame[kernel + "__market_bucket"] = -1
    output_root.mkdir(parents=True, exist_ok=True)
    target = output_root / f"date={date}.parquet"
    frame.to_parquet(target, index=False, compression="zstd")
    manifest = {"schema_version": TABLE_SCHEMA, "status": "complete", "source": "r19_constant_binding_regression",
                "canary": True, "business_revision": revision, "date_count": 1, "dates": [date],
                "stock_days": len(frame), "parameter_pack_sha256": reference["parameter_pack_sha256"],
                "source_parameter_table_manifest_sha256": reference["manifest_sha256"],
                "r19_runtime_sha256": file_sha256(runtime_path), "r19_runtime_content_sha256": runtime["bundle_content_sha256"],
                "files": [{"date": date, "path": target.name, "rows": len(frame), "bytes": target.stat().st_size,
                           "sha256": file_sha256(target)}]}
    atomic_write_json(output_root / "manifest.json", manifest)
    return {"directory": str(output_root.resolve()), "manifest_sha256": file_sha256(output_root / "manifest.json"),
            "parameter_pack_sha256": reference["parameter_pack_sha256"]}


def run(args):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("business revision mismatch")
    if args.output.exists():
        raise ValueError("runtime output already exists")
    reference = {"directory": str(args.parameter_table.resolve()), "manifest_sha256": args.parameter_table_manifest_sha256,
                 "parameter_pack_sha256": args.parameter_pack_sha256}
    r19 = json.loads(args.r19_runtime.read_text(encoding="utf-8"))
    validate_runtime_parameters(r19)
    if r19["bundle_content_sha256"] != args.expected_r19_content_sha256:
        raise ValueError("R19 runtime content identity differs from the authorized source")
    regression = args.regression_date is not None
    if regression:
        reference = constant_regression_table(reference, r19, args.r19_runtime, args.regression_date,
                                               args.output.parent / "constant_r19_parameter_table", revision)
        structural = r19["structural_calibration"]
    else:
        structural = json.loads((args.structural_root / "calibration_bundle.json").read_text(encoding="utf-8"))
        structural = deepcopy(structural)
        for group in set(structural["parameter_groups"]) - REESTIMATED_GROUPS:
            structural["parameter_groups"][group] = deepcopy(r19["structural_calibration"]["parameter_groups"][group])
    window = load_formal_evaluation_specs(ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml").factor_windows["open5m_v1"]
    document = build_runtime_parameters_v2(reference, structural, args.r19_runtime,
                                          window_spec=window, binding_regression_only=regression)
    staging = args.output.with_name(args.output.name + ".pending")
    if staging.exists():
        raise ValueError("runtime staging output already exists")
    atomic_write_json(staging, document)
    from algobench.formal_engine import PreregisterCatalog, ScoreParameters
    from algobench.formal_preregister_loader import load_count_proxy_registry
    catalog = PreregisterCatalog.from_path(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml",
                                          frozen_parameters_path=staging, window_spec=window)
    for item in catalog.specifications:
        ScoreParameters.from_mapping(item.parameters, registered_scale=item.scale)
    binding = structural_binding_v2(document)
    stocks = sorted(document["structural_calibration"]["parameter_groups"]["f85_depth_scale"]["values"]["stock_metadata"])
    for code in (*stocks, "000000", "300000"):
        resolve_stock_structural_scales(binding, code)
    staging.replace(args.output)
    atomic_write_json(args.output.with_name("parameter_conformance.json"), {
        "schema_version": "formal_open5m_parameter_conformance_v2", "passed": True,
        "runtime_content_sha256": document["bundle_content_sha256"],
        "registered_specifications": len(catalog.specifications), "known_stock_scales_checked": len(stocks),
        "registered_output_columns": len(load_count_proxy_registry(ROOT / "PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml").factor_ids),
        "unseen_stock_fallback_checked": True, "execution_policy": document["execution_policy"],
        "binding_regression_only": regression, "kernel_parameter_table": reference})
    print(json.dumps({"output": str(args.output), "sha256": file_sha256(args.output),
                      "content_sha256": document["bundle_content_sha256"], "revision": revision}))
    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parameter-table", type=Path, required=True)
    parser.add_argument("--parameter-table-manifest-sha256", required=True)
    parser.add_argument("--parameter-pack-sha256", required=True)
    parser.add_argument("--r19-runtime", type=Path, required=True)
    parser.add_argument("--expected-r19-content-sha256", default=R19_CONTENT_SHA256)
    parser.add_argument("--expected-revision", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--structural-root", type=Path)
    mode.add_argument("--regression-date")
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args(argv)


if __name__ == "__main__":
    raise SystemExit(run(parse_args()))
