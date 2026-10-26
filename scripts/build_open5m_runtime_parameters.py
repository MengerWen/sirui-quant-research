#!/usr/bin/env python3
"""将 601 日通用核与九组结构参数绑定为可审计的整库运行参数。"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_structural_binding import build_runtime_parameters, validate_runtime_parameters
from algobench.ml.artifacts import atomic_write_json
from algobench.artifact_io import ObjectPublication


def read_document(path, *, optional=False):
    publication = ObjectPublication.for_path(path)
    if publication is not None:
        return publication.read_json(path, optional=optional, with_sha256=True)
    if optional and not path.exists():
        return None
    raw = path.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def publish_document(path, document, staging_root):
    return atomic_write_json(path, document,
        object_publication=ObjectPublication.for_path(path), staging_root=staging_root)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel-bundle", type=Path, required=True)
    parser.add_argument("--structural-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--benchmark-only", action="store_true")
    args = parser.parse_args(argv)
    kernel, kernel_sha = read_document(args.kernel_bundle)
    structural_path = args.structural_root / ("benchmark_calibration_bundle.json" if args.benchmark_only else "calibration_bundle.json")
    if read_document(args.output, optional=True) is not None:
        raise FileExistsError(args.output)
    structural, structural_sha = read_document(structural_path)
    sources = {name: {"path": str(path.resolve()), "sha256": digest}
        for name, path, digest in (("kernel", args.kernel_bundle, kernel_sha),
                                  ("structural", structural_path, structural_sha))}
    specs = load_formal_evaluation_specs(ROOT / "因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml")
    window = specs.factor_windows["open5m_v1"]
    from algobench.formal_runtime_corrected344 import STRUCTURAL_SCHEMA, T1_STRUCTURAL_SCHEMA
    corrected = structural.get("schema_version") in (STRUCTURAL_SCHEMA, T1_STRUCTURAL_SCHEMA)
    t1 = structural.get('schema_version') == T1_STRUCTURAL_SCHEMA
    if corrected:
        if args.benchmark_only:
            raise ValueError("corrected 344 runtime requires a complete full-period calibration")
        from algobench.formal_runtime_corrected344 import build_runtime_parameters_corrected344
        result = build_runtime_parameters_corrected344(kernel, structural, window_spec=window, source_files=sources)
    else:
        result = build_runtime_parameters(kernel, structural, window_spec=window, source_files=sources, benchmark_only=args.benchmark_only)
    from algobench.formal_runtime_v2 import validate_runtime_document
    validate_runtime_document(result, window_spec=window)
    from algobench.formal_engine import PreregisterCatalog, ScoreParameters
    from algobench.formal_structural_binding import validate_structural_binding, resolve_stock_structural_scales
    with tempfile.TemporaryDirectory(prefix="sirui-runtime-parameters-", dir=os.environ.get("SIRUI_F40_TEMP_ROOT")) as local:
        staging = Path(local)/"runtime_parameters.json"
        atomic_write_json(staging, result)
        catalog = PreregisterCatalog.from_path(ROOT / ('PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml'
            if t1 else 'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml'),
            frozen_parameters_path=staging, window_spec=window,
            feature_manifest_path=(ROOT / ('因子/algobench/configs/open5m_corrected_344_scope_v3.json'
                if t1 else '因子/algobench/configs/open5m_corrected_344_scope_v1.json')) if corrected else None)
        for spec in catalog.specifications:
            ScoreParameters.from_mapping(spec.parameters, registered_scale=spec.scale)
        binding = validate_structural_binding(structural, benchmark_only=args.benchmark_only)
        stocks = sorted(structural["parameter_groups"]["f85_depth_scale"]["values"]["stock_metadata"])
        for code in (*stocks, "000000", "300000"):
            resolve_stock_structural_scales(binding, code)
        publish_document(args.output, result, Path(local))
        publish_document(args.output.with_name("parameter_conformance.json"), {
            "passed": True, "runtime_content_sha256": result["bundle_content_sha256"],
            "registered_specifications": len(catalog.specifications), "known_stock_scales_checked": len(stocks),
            "unseen_stock_fallback_checked": True, "execution_policy": result["execution_policy"],
            "benchmark_only": args.benchmark_only}, Path(local))
    print(json.dumps({"output": str(args.output.resolve()), "content_sha256": result["bundle_content_sha256"], "benchmark_only": args.benchmark_only}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
