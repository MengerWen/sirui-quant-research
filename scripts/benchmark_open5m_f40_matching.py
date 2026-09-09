"""使用冻结搜索门和成本参数验证真实股票的精确匹配与资源占用。"""

from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import asdict
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "因子/algobench/src"))
from algobench.formal_f40_stages import local_f40_sources, file_sha256
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench.formal_calibration_quantiles import merge_equal_stock_days
from algobench.ml.artifacts import atomic_write_json
from calibrate_open5m_f40_stages import _collect_f40_stage_with_resources


def _sample(stop, destination):
    cgroup = next(line.split(":", 2)[2] for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0:"))
    scope = Path("/sys/fs/cgroup") / cgroup.lstrip("/")
    with destination.open("w") as handle:
        while not stop.is_set():
            row = {"time": time.time()}
            for name in ("memory.current", "memory.peak", "memory.stat", "memory.events", "cpu.stat"):
                path = scope / name
                if path.exists():
                    content = path.read_text().strip()
                    row[name] = {key: int(value) for key, value in (line.split() for line in content.splitlines())} if " " in content else int(content)
            handle.write(json.dumps(row)+"\n")
            handle.flush()
            stop.wait(1.)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--temp-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--date", action="append", required=True)
    parser.add_argument("--codes", help="Comma-separated diagnostic subset; omit for the complete date")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--memory-target-gib", type=float, default=60.)
    args = parser.parse_args(argv)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, text=True).strip()
    if revision != args.expected_revision or args.workers < 1 or not 0 < args.memory_target_gib < 100:
        raise ValueError("invalid revision or worker count")
    source, output, hot = args.source_root.resolve(), args.output_root.resolve(), args.temp_root.resolve()
    if source == output or source in output.parents or hot == source or source in hot.parents:
        raise ValueError("diagnostic output and temporary data must be outside the immutable source")
    hot.mkdir(parents=True, exist_ok=False)
    if (output / "result.json").exists():
        raise ValueError("diagnostic output already contains a result")
    output.mkdir(parents=True, exist_ok=True)
    os.environ["SIRUI_F40_TEMP_ROOT"] = str(hot)
    os.environ["SIRUI_F40_MATCH_LOCK"] = str(hot / "matching.lock")
    telemetry = hot / "telemetry"
    telemetry.mkdir()
    os.environ["SIRUI_F40_TELEMETRY_DIR"] = str(telemetry)
    started = time.perf_counter()
    stop = threading.Event()
    sampler = threading.Thread(target=_sample, args=(stop, hot / "resources.jsonl"), daemon=True)
    sampler.start()
    result = {"passed": False, "business_revision": revision, "source_root": str(source), "dates": args.date,
        "codes": args.codes, "workers": args.workers, "memory_target_gib": args.memory_target_gib, "large_graph_concurrency": 1, "scope": "real_f40_matching_diagnostic", "days": []}
    try:
        parameter_receipt = next((source / "f40_stages/match_1").glob("date=*/receipt.json"))
        parameters = json.loads(parameter_receipt.read_text())["parameters"]
        params = StructuralCalibrationParameters(**parameters)
        result["parameter_receipt"] = str(parameter_receipt)
        result["parameter_receipt_sha256"] = file_sha256(parameter_receipt)
        result["parameters"] = parameters
        for day in args.date:
            manifests = list((source / "f40_episode_cache" / f"date={day}").glob("*/manifest.json"))
            if len(manifests) != 1:
                raise ValueError("diagnostic requires one verified prepared episode cache")
            path = manifests[0]
            manifest = json.loads(path.read_text())
            rows = manifest["sources"]
            wanted = set(args.codes.split(",")) if args.codes else {row["code"] for row in rows}
            if not wanted <= {row["code"] for row in rows}:
                raise ValueError("diagnostic stock missing from source")
            previous_path = source / "f40_stages/match_1" / f"date={day}/stock_audit.jsonl"
            previous = {}
            if previous_path.exists():
                for line in previous_path.read_text().splitlines():
                    row = json.loads(line)
                    previous[row["code"]] = row
            checks = ("episodes", "candidates", "retained_candidates", "matches", "simple_path_edges", "nonzero_orders", "matching_sha256")
            day_started = time.perf_counter()
            count = compared = 0
            by_stock = {}
            with local_f40_sources(path, manifest) as local, ProcessPoolExecutor(max_workers=args.workers) as pool, (hot / f"audit-{day}.jsonl").open("w") as audit:
                tasks = [(str(local / row["file"]), row, "match", asdict(params), 1.) for row in rows if row["code"] in wanted]
                futures = [pool.submit(_collect_f40_stage_with_resources, task) for task in tasks]
                for future in as_completed(futures):
                    _, code, supports, measured = future.result()
                    by_stock[code] = supports
                    if code in previous:
                        differences = {name: [previous[code].get(name), measured.get(name)] for name in checks if previous[code].get(name) != measured.get(name)}
                        if differences:
                            raise ValueError(f"matching differs for {day}/{code}: {differences}")
                        compared += 1
                    audit.write(json.dumps({"date": day, "code": code, **measured}, sort_keys=True)+"\n")
                    audit.flush()
                    count += 1
                    atomic_write_json(output / "progress.json", {"date": day, "completed_stocks": count, "total_stocks": len(tasks), "updated_unix": time.time()})
            support_comparison = None
            prior_support = previous_path.with_name("supports.npz")
            if not args.codes and prior_support.is_file() and previous_path.with_name("receipt.json").is_file():
                prior_receipt = json.loads(previous_path.with_name("receipt.json").read_text())
                if file_sha256(prior_support) != prior_receipt["support_sha256"]:
                    raise ValueError("reference day support hash mismatch")
                with np.load(prior_support, allow_pickle=False) as reference:
                    for name in next(iter(by_stock.values())):
                        combined = merge_equal_stock_days([by_stock[code][name] for code in sorted(by_stock)])
                        for suffix, values in (("_values", combined.values), ("_weights", combined.weights)):
                            np.testing.assert_array_equal(values.view(np.uint64), reference[name+suffix].view(np.uint64))
                support_comparison = True
            result["days"].append({"support_bitwise_comparison": support_comparison, "date": day, "completed_stocks": count, "compared_stocks": compared,
                "wall_seconds": time.perf_counter()-day_started, "source_manifest_sha256": file_sha256(path)})
        result["passed"] = True
    except Exception as exc:
        result.update(error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        stop.set()
        sampler.join(timeout=5.)
        result["wall_seconds"] = time.perf_counter()-started
        samples = [json.loads(line) for line in (hot / "resources.jsonl").read_text().splitlines()]
        peak = max((sample.get("memory.peak", sample.get("memory.current", 0)) for sample in samples), default=0)
        result["sampled_scope_peak_bytes"] = peak
        result["memory_target_passed"] = 0 < peak <= args.memory_target_gib * 1024**3
        result["passed"] = result["passed"] and result["memory_target_passed"]
        atomic_write_json(hot / "result.json", result)
        for path in hot.rglob("*"):
            if path.is_file():
                target = output / path.relative_to(hot)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
        atomic_write_json(output / "result.json", result)
    if not result["passed"]:
        raise RuntimeError("F40 matching diagnostic did not meet its acceptance criteria")


if __name__ == "__main__":
    main()
