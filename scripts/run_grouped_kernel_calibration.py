"""Build the frozen SZSE six-kernel parameter pack from sealed precheck inputs."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

import numpy as np
import pandas as pd
import psutil
import pyarrow.parquet as pq

from algobench.grouped_calibration_precheck import KERNELS
from algobench.grouped_kernel_calibration import (
    LEVELS, file_sha256, fit_full_model, kernel_buckets, level_centers, load_config,
    market_boundaries, resolve_parameters, tracking_error,
)


def json_value(value):
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, np.ndarray)):
        return [json_value(v) for v in value]
    if isinstance(value, np.generic):
        return json_value(value.item())
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def write_json(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(json_value(value), ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


class MemorySampler:
    """Sample the owned process tree; guard records the scope's kernel memory peak."""
    def __init__(self):
        self.peak = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.sample, daemon=True)

    def sample(self):
        owned = psutil.Process()
        while not self.stop.is_set():
            try:
                processes = [owned, *owned.children(recursive=True)]
                total = 0
                for process in processes:
                    try:
                        total += process.memory_info().rss
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                self.peak = max(self.peak, total)
            except psutil.NoSuchProcess:
                pass
            self.stop.wait(.1)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join()


def fit_job(job):
    name, frame, model_config, fit_config = job
    with MemorySampler() as memory:
        model = fit_full_model(frame, model_config, fit_config)
    model["peak_rss_bytes"] = memory.peak
    return name, model


def fit_models(frame, config, workers=3):
    jobs = [(name, frame[["code", item["target"], *item["features"]]], item, config["models"]["fit"])
            for name, item in config["models"].items() if name != "fit"]
    if workers == 1:
        return dict(fit_job(job) for job in jobs)
    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn")) as pool:
        return dict(pool.map(fit_job, jobs))


def coefficients_table(models, config):
    rows = []
    for name, model in models.items():
        kernel = next(k for k, v in config["kernels"].items() if v["stock_layer"]["feature"] == "model." + name)
        for j, feature in enumerate([*model["features"], "intercept"]):
            intercept = feature == "intercept"
            rows.append({"model": name, "kernel": kernel, "feature": feature,
                         "coefficient": model["intercept"] if intercept else model["coefficients"][j],
                         "standardized_coefficient": model["standardized_intercept"] if intercept else model["standardized_coefficients"][j],
                         "train_mean": 0. if intercept else model["train_mean"][j],
                         "train_std": 1. if intercept else model["train_std"][j],
                         "fit_seconds": model["fit_seconds"], "peak_rss_bytes": model["peak_rss_bytes"],
                         "train_stock_days": model["train_stock_days"], "train_stocks": model["train_stocks"]})
    return pd.DataFrame(rows)


def compare_coefficients(coefficients, reference):
    reference = reference[(reference.model == "slim") & (reference.alpha == 0)]
    means = reference.groupby(["kernel", "feature"]).coefficient.agg(["mean", "count"]).reset_index()
    means = means.rename(columns={"mean": "precheck_five_fold_mean", "count": "precheck_fold_count"})
    compared = coefficients.merge(means, on=["kernel", "feature"], how="left", validate="one_to_one")
    if compared.precheck_fold_count.isna().any() or (compared.precheck_fold_count != 5).any():
        raise ValueError("precheck coefficient reference must contain five folds per feature")
    compared["difference"] = compared.coefficient - compared.precheck_five_fold_mean
    return compared


def acceptance_tables(cells, precheck, config, market_edges, conservation):
    shared = cells[cells.level == "shared"][["kernel", "m"]].copy()
    shared["expected_m"] = shared.kernel.map(config["acceptance"]["shared_centers"])
    shared["difference"] = shared.m - shared.expected_m
    shared["passed"] = shared.m == shared.expected_m
    comparisons = []
    for exact, key in [(True, "stock_only_centers_equal_precheck"), (False, "stock_only_centers_compare_precheck")]:
        for kernel, rule in config["acceptance"][key].items():
            part = precheck[precheck.kernel == kernel]
            for field, value in rule.items():
                part = part[part[field] == value]
            part = part[part.group.notna()][["group", "center"]].rename(
                columns={"group": "stock_bucket", "center": "precheck_m"})
            current = cells[(cells.kernel == kernel) & (cells.level == "stock_only")][["stock_bucket", "m"]]
            joined = current.merge(part, on="stock_bucket", how="outer", validate="one_to_one")
            joined["kernel"], joined["exact_required"] = kernel, exact
            joined["difference"] = joined.m - joined.precheck_m
            joined["passed"] = joined.m == joined.precheck_m
            comparisons.append(joined)
    stock = pd.concat(comparisons, ignore_index=True)
    nesting = config["acceptance"]["market_edge_nesting"]
    coarse, fine = market_edges[nesting["coarse_k"]], market_edges[nesting["fine_k"]]
    # Merged duplicate quartiles keep the median edge, including two-day canaries.
    nested = len(coarse) == 1 and coarse[0] in fine and (len(fine) < 3 or coarse[0] == fine[1])
    checks = {"A1": True, "A2": bool(shared.passed.all()),
              "A3": bool(stock[stock.exact_required].passed.all()),
              "A4": all(item["passed"] for item in conservation.values()), "A5": bool(nested),
              "A6": "reported", "A7": "reported", "A8": "reported", "A9": "pending_guard_exit"}
    return checks, shared, stock


def run(args, repo_root=ROOT, workers=3):
    root, output = Path(repo_root), Path(args.output_root)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("execution revision mismatch")
    config = load_config(args.config, root)
    if output.exists() and any(output.iterdir()):
        # The launcher and guard may already have created their own evidence.
        allowed = {"launcher.sh", "launcher.log", "launcher.pid", "formal.log", "guard_manifest.json",
                   "canary-2d", "canary-61d", "timing_gate.json"}
        if any(path.name not in allowed for path in output.iterdir()):
            raise ValueError("output root contains business results")
        for name in ["canary-2d", "canary-61d"]:
            if (output / name).exists():
                seal = json.loads((output / name / "SEALED.json").read_text(encoding="utf-8"))
                if seal.get("status") != "canary_complete" or seal.get("execution_revision") != revision:
                    raise ValueError("run root canaries must be sealed at the execution revision")
    output.mkdir(parents=True, exist_ok=True)
    for name in ["pack", "models", "acceptance", "evidence"]:
        (output / name).mkdir(exist_ok=True)
    progress = Path(args.progress_path) if args.progress_path else output / "progress.json"
    manifest = {"execution_revision": revision, "science_revision": config["input"]["science_revision"],
                "config_sha256": file_sha256(args.config), "command": sys.argv,
                "started_at_utc": datetime.now(timezone.utc).isoformat(), "stages": {},
                "defaults": {"fit_workers": workers, "internal_threads": 1,
                             "rss_sample_interval_seconds": .1, "zero_std_scale": 1.,
                             "canary_scientific_acceptance": "report_only_A2_A3",
                             "market_boundary_nesting_canary": "required"},
                "scratch": {"path": os.environ.get("SIRUI_TASK_SCRATCH"),
                            "purpose": "Python bytecode and task-local temporary files",
                            "retention": "retain through sealing and hash-verified evidence return"}}

    @contextmanager
    def stage(name):
        before = time.perf_counter()
        write_json(progress, {"stage": name, "status": "running", "stages": manifest["stages"]})
        print(json.dumps({"stage": name, "status": "running"}), flush=True)
        with MemorySampler() as memory:
            yield
        manifest["stages"][name] = {"wall_seconds": time.perf_counter() - before,
                                     "peak_tree_rss_bytes": memory.peak}
        write_json(progress, {"stage": name, "status": "finished", "stages": manifest["stages"]})
        write_json(output / "run_manifest.json", manifest)
        print(json.dumps({"stage": name, **manifest["stages"][name]}), flush=True)

    with stage("read_and_validate"):
        precheck_root = Path(args.precheck_run_root)
        seal = json.loads((precheck_root / "SEALED.json").read_text(encoding="utf-8"))
        if seal.get("sealed") is not True or seal.get("status") != "complete":
            raise ValueError("precheck input is not sealed complete")
        panel_path = precheck_root / config["input"]["panel"]
        digest = file_sha256(panel_path)
        if digest != config["input"]["panel_sha256"] or seal.get("panel_sha256") != digest:
            raise ValueError("panel hash mismatch")
        if seal.get("revision") != config["input"]["science_revision"] or seal.get("config_sha256") != config["input"]["precheck_config"]["sha256"]:
            raise ValueError("precheck science identity mismatch")
        parquet = pq.ParquetFile(panel_path)
        if parquet.metadata.num_rows != config["input"]["stock_days"]:
            raise ValueError("panel row count mismatch")
        columns = {"date", "code", config["market_layer"]["feature"]}
        for name, item in config["models"].items():
            if name != "fit":
                columns.update([item["target"], *item["features"]])
        for kernel, item in config["kernels"].items():
            columns.update([kernel + "__median", kernel + "__positive_count"])
            if not item["stock_layer"]["feature"].startswith("model."):
                columns.add(item["stock_layer"]["feature"])
        frame = parquet.read(columns=sorted(columns)).to_pandas()
        if frame[["date", "code"]].isna().any().any() or frame.duplicated(["date", "code"]).any():
            raise ValueError("invalid panel keys")
        frame["date"] = frame.date.astype(str)
        dates = (root / config["input"]["dates"]["path"]).read_text(encoding="utf-8").splitlines()
        if sorted(frame.date.unique()) != dates:
            raise ValueError("panel dates differ from frozen calendar")
        if args.dates is not None:
            if not args.dates or len(set(args.dates)) != len(args.dates) or not set(args.dates).issubset(dates):
                raise ValueError("invalid canary date subset")
            frame = frame[frame.date.isin(args.dates)].reset_index(drop=True)
        for kernel in KERNELS:
            counts = frame[kernel + "__positive_count"].to_numpy(float)
            if not np.isfinite(counts).all() or (counts < 0).any() or (counts % 1 != 0).any():
                raise ValueError("invalid positive pair counts")
        manifest.update(panel_sha256=digest, panel_path=str(panel_path), full_stock_days=parquet.metadata.num_rows,
                        dates_sha256=config["input"]["dates"]["sha256"],
                        precheck_config_sha256=config["input"]["precheck_config"]["sha256"],
                        input_seal_sha256=file_sha256(precheck_root / "SEALED.json"),
                        stock_days=len(frame), dates=sorted(frame.date.unique()), canary=args.dates is not None)
        manifest["precheck_table_sha256"] = {name: file_sha256(precheck_root / path)
                                             for name, path in config["input"]["precheck_tables"].items()}
        support = pd.read_parquet(precheck_root / config["input"]["precheck_tables"]["group_support"])
        reference_coefficients = pd.read_parquet(precheck_root / config["input"]["precheck_tables"]["coefficients"])
    with stage("fit_models"):
        models = fit_models(frame, config, workers)
        manifest["model_fits"] = {name: {key: model[key] for key in ["fit_seconds", "peak_rss_bytes", "train_stock_days", "train_stocks"]} for name, model in models.items()}
    with stage("boundaries_and_assignment"):
        market_edges = market_boundaries(frame, config)
        buckets = {k: kernel_buckets(frame, k, config, models, market_edges) for k in KERNELS}
    with stage("level_and_annual_centers"):
        cells = pd.concat([level_centers(frame, k, buckets[k][0], buckets[k][1],
                                        buckets[k][2]["stock_actual_k"], buckets[k][2]["market_actual_k"])
                           for k in KERNELS], ignore_index=True)
    with stage("resolve_and_tracking"):
        usages, errors, conservation = [], [], {}
        for kernel in KERNELS:
            sb, mb, boundary = buckets[kernel]
            part = cells[cells.kernel == kernel]
            full = resolve_parameters(sb, mb, part, config["fallback"], boundary["has_market_layer"])
            usage = full.groupby(["level", "reason"], sort=True).size().rename("stock_days").reset_index()
            missing_levels = [level for level in LEVELS if level not in set(usage.level)]
            if missing_levels:
                usage = pd.concat([usage, pd.DataFrame({"level": missing_levels, "reason": "not_used", "stock_days": 0})], ignore_index=True)
            usages.append(usage.assign(kernel=kernel))
            conservation[kernel] = {"panel_stock_days": len(frame), "resolved_stock_days": len(full),
                                    "level_stock_days": {level: int((full.level == level).sum()) for level in LEVELS},
                                    "passed": bool(len(full) == len(frame) and full.level.isin(LEVELS).all()
                                                   and int(usage.stock_days.sum()) == len(frame))}
            for scenario in ["shared", "stock_only", "market_only", "full"]:
                resolved = full if scenario == "full" else resolve_parameters(sb, mb, part, config["fallback"], boundary["has_market_layer"], scenario)
                errors.append({"kernel": kernel, "scenario": scenario,
                               **tracking_error(frame.code, frame[kernel + "__median"], resolved.m)})
        usage = pd.concat(usages, ignore_index=True)
        checks, shared, stock = acceptance_tables(cells, support, config, market_edges, conservation)
        coefficients = coefficients_table(models, config)
        coefficient_comparison = compare_coefficients(coefficients, reference_coefficients)
    with stage("write_outputs"):
        cells.to_parquet(output / "pack/cells.parquet", index=False)
        cells.to_csv(output / "pack/cells.csv", index=False)
        usage.to_csv(output / "pack/fallback_usage.csv", index=False)
        coefficients.to_csv(output / "models/coefficients.csv", index=False)
        coefficient_comparison.to_csv(output / "models/coefficients_vs_precheck.csv", index=False)
        shared.to_csv(output / "acceptance/shared_centers.csv", index=False)
        stock.to_csv(output / "acceptance/stock_only_vs_precheck.csv", index=False)
        write_json(output / "acceptance/conservation.json", conservation)
        cells.assign(low_support=cells.stocks_per_day_min < config["acceptance"]["low_support_flag_stocks_per_day"]).to_csv(output / "acceptance/support.csv", index=False)
        pd.DataFrame(errors).to_csv(output / "acceptance/tracking_error.csv", index=False)
        cells[["kernel", "level", "stock_bucket", "market_bucket", "center_2024", "center_2025", "center_2026h1"]].to_csv(output / "acceptance/annual_centers.csv", index=False)
        pack = {"schema_version": config["schema_version"], "parameter_pack": config["parameter_pack"],
                "canary": args.dates is not None, "execution_revision": revision,
                "science_revision": config["input"]["science_revision"], "config_sha256": manifest["config_sha256"],
                "panel_sha256": manifest["panel_sha256"], "input": config["input"],
                "feature_definitions": {"market_layer": config["market_layer"], "spec_path": config["spec"],
                                        "spec_sha256": file_sha256(root / config["spec"]),
                                        "definitions": (root / config["spec"]).read_text(encoding="utf-8").split("## 三、特征定义", 1)[1].split("## 四、", 1)[0].strip()},
                "models": models, "model_fit": config["models"]["fit"],
                "kernels": config["kernels"], "boundaries": {k: buckets[k][2] for k in KERNELS},
                "market_boundaries": market_edges, "boundary_rules": config["stock_layer_boundaries"],
                "estimator": config["estimator"], "fallback": config["fallback"],
                "fallback_usage": usage.to_dict("records"),
                "files": {"cells.parquet": file_sha256(output / "pack/cells.parquet"),
                          "cells.csv": file_sha256(output / "pack/cells.csv"),
                          "fallback_usage.csv": file_sha256(output / "pack/fallback_usage.csv")}}
        write_json(output / "pack/grouped_kernel_scales_szse_v1.json", pack)
    critical = ["A1", "A4", "A5"] if args.dates is not None else ["A1", "A2", "A3", "A4", "A5"]
    passed = all(checks[key] is True for key in critical)
    result = {"status": "awaiting_guard_acceptance" if passed else "acceptance_failed",
              "canary": args.dates is not None, "calculation_passed": passed,
              "acceptance": checks, "critical_checks": [*critical, "A9"],
              "stock_days": len(frame), "date_count": frame.date.nunique(),
              "execution_revision": revision, "output_root": str(output)}
    manifest["finished_at_utc"] = datetime.now(timezone.utc).isoformat()
    write_json(output / "run_manifest.json", manifest)
    write_json(output / "RESULT.json", result)
    write_json(progress, {"stage": "calculation_finished", "status": result["status"], "stages": manifest["stages"]})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--precheck-run-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--progress-path", type=Path)
    parser.add_argument("--dates", nargs="+")
    args = parser.parse_args()
    existing_result = (args.output_root / "RESULT.json").exists()
    try:
        result = run(args)
    except Exception as error:
        if not existing_result and not (args.output_root / "SEALED.json").exists():
            write_json(args.output_root / "RESULT.json", {"status": "failed", "error": str(error),
                                                           "canary": args.dates is not None})
        raise
    return 0 if result["calculation_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
