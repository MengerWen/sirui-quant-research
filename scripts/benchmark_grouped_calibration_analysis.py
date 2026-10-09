"""用同一真实面板样本比较已发布版本和当前分析实现。"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import types

import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
import algobench.grouped_calibration_precheck as current_core
import run_grouped_calibration_precheck_analysis as current_analysis
from fetch_grouped_calibration_precheck_rqdata import STYLES


def reference_analysis(revision):
    subprocess.check_call(["git", "cat-file", "-e", revision + "^{commit}"], cwd=ROOT)

    def load(name, path):
        source = subprocess.check_output(["git", "show", revision + ":" + path], cwd=ROOT)
        module = types.ModuleType(name)
        module.__file__ = str(ROOT / path)
        sys.modules[name] = module
        exec(compile(source, module.__file__, "exec"), module.__dict__)
        return module, hashlib.sha256(source).hexdigest()

    core, core_hash = load("_reference_grouped_core", "因子/algobench/src/algobench/grouped_calibration_precheck.py")
    sys.modules["algobench.grouped_calibration_precheck"] = core
    try:
        analysis, script_hash = load("_reference_grouped_analysis", "scripts/run_grouped_calibration_precheck_analysis.py")
    finally:
        sys.modules["algobench.grouped_calibration_precheck"] = current_core
    return analysis, {"core": core_hash, "analysis": script_hash}


def compare_tables(reference, optimized, *, atol):
    names = sorted(path.stem for path in (reference / "tables").glob("*.parquet"))
    if names != sorted(path.stem for path in (optimized / "tables").glob("*.parquet")) or len(names) != 21:
        raise ValueError("analysis table inventory differs")
    checks = []
    for name in names:
        a = pd.read_parquet(reference / "tables" / (name + ".parquet"))
        b = pd.read_parquet(optimized / "tables" / (name + ".parquet"))
        if name in ("prediction_fits", "prediction_scores"):
            a, b = a.drop(columns="seconds"), b.drop(columns="seconds")
        pd.testing.assert_frame_equal(a, b, check_exact=False, atol=atol, rtol=0)
        numeric = a.select_dtypes(include="number").columns
        differences = np.abs(a[numeric].to_numpy(float) - b[numeric].to_numpy(float))
        finite = differences[np.isfinite(differences)]
        checks.append({"table": name, "rows": len(a), "max_abs_difference": float(finite.max()) if len(finite) else 0.})
    return checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reference-revision", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--dates", nargs="+", required=True)
    parser.add_argument("--fit-solver", default="highs-ipm", choices=["highs", "highs-ds", "highs-ipm"])
    parser.add_argument("--mechanism-solver", default="highs-ipm", choices=["highs", "highs-ds", "highs-ipm"])
    parser.add_argument("--workers", type=int, default=16, choices=range(1, 17))
    parser.add_argument("--atol", type=float, default=1e-8)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    conf = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    columns = ["date", "code", "candidate_edge_count", "board", "rq_industry", "log_prev_close",
               "log_specific_risk", "raw_beta", "log_tick_move", "log_price_above_5", "log_lots_per_trade_20d"]
    columns += ["rq_" + style for style in STYLES] + conf["market_features"]
    columns += sum([conf["regression"][key] for key in ["slim_activity", "slim_price", "slim_qty", "daily_activity"]], [])
    columns += [kernel + suffix for kernel in current_core.KERNELS
                for suffix in ("__median", "__positive_count", "__zero_count", "__missing_count")]
    columns += ["y_" + kernel for kernel in current_core.KERNELS]
    panel = pd.read_parquet(args.run_root / "panel/precheck_panel.parquet", columns=list(dict.fromkeys(columns)),
                            filters=[("date", "in", args.dates)]).reset_index(drop=True)
    if sorted(panel.date.unique()) != sorted(args.dates):
        raise ValueError("benchmark sample dates are incomplete")
    sample = args.output / "sample.parquet"
    panel.to_parquet(sample, index=False)
    baseline, source_hashes = reference_analysis(args.reference_revision)
    for name in ("SIRUI_PRECHECK_ANALYSIS_WORKERS", "SIRUI_PRECHECK_FIT_WORKERS"):
        os.environ[name] = str(args.workers)
    os.environ.update(SIRUI_PRECHECK_FIT_SOLVER="highs", SIRUI_PRECHECK_MECHANISM_SOLVER="highs")
    reference = baseline.run_analysis(panel, conf, args.output / "reference", args.revision,
                                     canary=True, config_path=args.config)
    os.environ.update(SIRUI_PRECHECK_FIT_SOLVER=args.fit_solver,
                      SIRUI_PRECHECK_MECHANISM_SOLVER=args.mechanism_solver, SIRUI_PRECHECK_CACHE="1")
    optimized = current_analysis.run_analysis(panel, conf, args.output / "optimized", args.revision,
                                               canary=True, config_path=args.config)
    receipt = {"status": "comparing", "scientific_revision": args.revision,
               "checkout_revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
               "reference_revision": args.reference_revision, "reference_source_sha256": source_hashes,
               "sample_sha256": current_core.sha256(sample), "config_sha256": current_core.sha256(args.config),
               "dates": sorted(panel.date.unique()), "stock_days": len(panel), "workers": args.workers,
               "fit_solver": args.fit_solver, "mechanism_solver": args.mechanism_solver, "atol": args.atol,
               "performance": {"reference": reference["performance"], "optimized": optimized["performance"]}}
    try:
        receipt["tables"] = compare_tables(args.output / "reference", args.output / "optimized", atol=args.atol)
        receipt["status"] = "passed"
    except (AssertionError, ValueError) as exc:
        receipt.update(status="failed", error=str(exc)[:4000])
        raise
    finally:
        (args.output / "RESULT.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: receipt[key] for key in ["status", "stock_days", "performance"]}), flush=True)


if __name__ == "__main__":
    main()
