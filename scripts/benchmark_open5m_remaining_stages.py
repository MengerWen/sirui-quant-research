#!/usr/bin/env python3
"""比较同一份正式事实的后续计算；性能样本不发布运行参数。"""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def worker(args):
    sys.path.insert(0, str(args.code_root / "scripts"))
    sys.path.insert(0, str(args.code_root / "因子/algobench/src"))
    import numpy as np
    import calibrate_open5m_f40_stages as stages
    import build_open5m_selected_date_calibration_result as builder
    from algobench.formal_f40_stages import (
        PREPARED_SCHEMA, ValidatedF40SourceCache, local_f40_sources)
    from benchmark_open5m_f40_components import frozen_parameters
    from algobench.ml.artifacts import atomic_write_json

    root = args.output_root
    root.mkdir(parents=True, exist_ok=False)
    params = replace(frozen_parameters(json.loads(args.r19_runtime.read_text())),
        **json.loads(args.parameter_receipt.read_text())["parameters"])
    sources = stages._load_sources(args.source_root, args.date, args.source_revision)
    day = args.date[0]
    source_path, source = sources[day]
    identity = {"schema": PREPARED_SCHEMA, "facts": source["sources"],
        "episode_wall_seconds": params.f40_episode_wall_seconds,
        "episode_event_gap": params.f40_episode_event_gap,
        "universe_hash": source["universe_hash"]}
    cache_key = hashlib.sha256(stages._canonical(identity)).hexdigest()
    prepared_path = args.source_root / "f40_episode_cache" / f"date={day}" / cache_key / "manifest.json"
    prepared = json.loads(prepared_path.read_text())
    if prepared["identity_sha256"] != cache_key:
        raise ValueError("benchmark requires the completed formal episode cache")
    (root / "f40_episode_cache").symlink_to(args.source_root / "f40_episode_cache", target_is_directory=True)
    cache = ValidatedF40SourceCache(root / "extracted")
    started = time.perf_counter()
    with stages._matching_pool(12, 1) as pool:
        _, receipt = stages._day_stage(root=root, day=day, source_path=source_path,
            source=source, stage="cost", parameters=params, theta_length=1., pool=pool,
            progress_path=args.progress_path, input_cache=cache)
    measurements = {"cost": {"wall_seconds": time.perf_counter()-started,
        "completed_stocks": receipt["completed_stocks"], "receipt": receipt}}
    atomic_write_json(root / "measurements.json", measurements)

    started = time.perf_counter()
    selected = [row for row in prepared["sources"] if row["code"] in args.match_code]
    if {row["code"] for row in selected} != set(args.match_code):
        raise ValueError("matching sample stock is missing")
    arrays, audits = {}, {}
    with local_f40_sources(prepared_path, prepared, cache=cache) as local:
        tasks = [(str(local / row["file"]), row, "match", asdict(params), 1.) for row in selected]
        with stages._matching_pool(2, 1) as pool:
            for _, code, supports, audit in stages._bounded_map(pool, tasks):
                audits[code] = audit
                for name, run in supports.items():
                    arrays[code+"_"+name+"_values"] = run.values
                    arrays[code+"_"+name+"_weights"] = run.weights
                    audits[code]["eligible_"+name] = run.eligible_observations
    np.savez(root / "matching.npz", **arrays)
    measurements["matching"] = {"wall_seconds": time.perf_counter()-started,
        "codes": args.match_code, "audits": audits, "lambda40": params.lambda40}
    atomic_write_json(root / "measurements.json", measurements)
    cache.trim_to(0)

    original = json.loads((args.source_root / "daily_supports/manifest.json").read_text())
    by_date = {row["date"]: row for row in original["files"]}
    rows = [{**by_date[day], "immutable_source_root": str(args.source_root),
        "source_business_revision": source["business_revision"],
        "compatible_for_business_revision": args.code_revision} for day in args.date]
    publication = root / "publication"
    atomic_write_json(publication / "daily_supports/manifest.json", {**original,
        "dates": args.date, "files": rows, "immutable_source_root": str(args.source_root)})
    started = time.perf_counter()
    _, validated = builder.validate_daily_manifest(publication, expected_dates=args.date,
        expected_revision=args.code_revision, expected_dates_sha256=original["selected_dates_sha256"])
    measurements["publication_validation"] = {"wall_seconds": time.perf_counter()-started,
        "validated_dates": args.date}
    started = time.perf_counter()
    depth = builder._depth_statistics(validated, builder.F85_SUPPORT, include_stock_scales=False)
    measurements["parameter_merge"] = {"wall_seconds": time.perf_counter()-started,
        "scientific_sha256": digest(depth)}
    atomic_write_json(root / "measurements.json", measurements)
    atomic_write_json(root / "identity.json", {"code_revision": args.code_revision,
        "dates": args.date, "parameters": asdict(params), "matching_codes": args.match_code,
        "prepared_identity_sha256": cache_key, "source_root": str(args.source_root),
        "runtime_parameters_published": False})


def run(args):
    from benchmark_open5m_f40_resource_pipeline import compare_stage
    from algobench.formal_calibration_quantiles import WeightedSupportRun
    from algobench.ml.artifacts import atomic_write_json
    import numpy as np
    current_root = Path(__file__).resolve().parents[1]
    if subprocess.check_output(["git", "-C", str(current_root), "rev-parse", "HEAD"], text=True).strip() != args.code_revision:
        raise ValueError("benchmark checkout differs from its pinned revision")
    args.output_root.mkdir(parents=True, exist_ok=False)
    results = {}
    implementations = [("baseline", args.baseline_root, args.source_revision),
        ("candidate", current_root, args.code_revision)]
    if args.candidate_first:
        implementations.reverse()
    for label, code_root, revision in implementations:
        command = [sys.executable, str(Path(__file__).resolve()), "--worker",
            "--code-root", str(code_root), "--code-revision", revision,
            "--source-root", str(args.source_root), "--source-revision", args.source_revision,
            "--r19-runtime", str(args.r19_runtime), "--parameter-receipt", str(args.parameter_receipt),
            "--output-root", str(args.output_root / label), "--progress-path", str(args.progress_path)]
        for day in args.date:
            command.extend(("--date", day))
        for code in args.match_code:
            command.extend(("--match-code", code))
        env = {**os.environ, "SIRUI_REPO_ROOT": str(code_root),
            "PYTHONPYCACHEPREFIX": str((args.bytecode_root or args.output_root / "pycache") / label)}
        subprocess.run(command, env=env, check=True)
        results[label] = json.loads((args.output_root / label / "measurements.json").read_text())
        atomic_write_json(args.output_root / "measurements.json", results)

    day = args.date[0]
    def cost(label):
        root = args.output_root / label / "f40_stages/cost" / f"date={day}"
        receipt = json.loads((root / "receipt.json").read_text())
        with np.load(root / "supports.npz", allow_pickle=False) as archive:
            runs = {name: WeightedSupportRun(archive[name+"_values"], archive[name+"_weights"], count)
                for name, count in receipt["eligible"].items()}
        return runs, root / "stock_audit.jsonl", receipt
    correctness = {"cost": compare_stage(cost("baseline"), cost("candidate"))}
    with np.load(args.output_root / "baseline/matching.npz", allow_pickle=False) as before, \
        np.load(args.output_root / "candidate/matching.npz", allow_pickle=False) as after:
        if set(before.files) != set(after.files) or any(not np.array_equal(before[name].view(np.uint64),
            after[name].view(np.uint64)) for name in before.files):
            raise ValueError("matching support arrays differ")
    if results["baseline"]["matching"]["audits"] != results["candidate"]["matching"]["audits"]:
        raise ValueError("exact matching scientific audits differ")
    if results["baseline"]["parameter_merge"]["scientific_sha256"] != results["candidate"]["parameter_merge"]["scientific_sha256"]:
        raise ValueError("parameter merge scientific results differ")
    correctness.update(matching_bitwise_equal=True, matching_audits_equal=True, parameter_merge_equal=True)
    atomic_write_json(args.output_root / "result.json", {"passed": True, "correctness": correctness,
        "measurements": results, "business_revision": args.code_revision,
        "implementation_order": [entry[0] for entry in implementations],
        "boundary": "one complete cost date; selected stocks for exact matching; cached facts only",
        "runtime_parameters_published": False})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--candidate-first", action="store_true")
    parser.add_argument("--bytecode-root", type=Path)
    parser.add_argument("--baseline-root", type=Path)
    parser.add_argument("--code-root", type=Path)
    parser.add_argument("--code-revision", required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--r19-runtime", type=Path, required=True)
    parser.add_argument("--parameter-receipt", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    parser.add_argument("--date", action="append", required=True)
    parser.add_argument("--match-code", action="append", required=True)
    args = parser.parse_args()
    if len(args.date) != 2 or len(set(args.date)) != 2 or len(set(args.match_code)) != len(args.match_code):
        parser.error("requires two distinct cached dates and unique matching sample codes")
    (worker if args.worker else run)(args)


if __name__ == "__main__":
    main()
