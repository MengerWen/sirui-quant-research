#!/usr/bin/env python3
"""从已核验紧凑事实生成F40搜索门、成本和两轮路径尺度。"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import asdict, replace
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import time

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "因子/algobench/src"))
from algobench.formal_f40_stages import STAGE_SCHEMA, collect_f40_stage, file_sha256, local_f40_sources
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench.formal_calibration_quantiles import WeightedSupportRun, merge_equal_stock_days, merge_equal_dates, right_continuous_quantiles
from algobench.ml.artifacts import atomic_write_json


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _bounded_map(pool, tasks):
    pending = set()
    iterator = iter(tasks)
    for _ in range(32):
        try:
            pending.add(pool.submit(collect_f40_stage, next(iterator)))
        except StopIteration:
            break
    while pending:
        completed, pending = wait(pending, return_when=FIRST_COMPLETED)
        for future in completed:
            result = future.result()
            try:
                pending.add(pool.submit(collect_f40_stage, next(iterator)))
            except StopIteration:
                pass
            yield result


def _load_sources(root, dates, revision):
    manifests = {}
    for day in dates:
        day_root = root / "daily_supports" / f"date={day}"
        path = day_root / "f40_sources.json"
        source = json.loads(path.read_text(encoding="utf-8"))
        receipt = json.loads((day_root / "receipt.json").read_text(encoding="utf-8"))
        if receipt.get("f40_sources_sha256") != file_sha256(path):
            raise ValueError(f"F40 source manifest is not bound to day receipt: {day}")
        if source["business_revision"] != revision or source["date"] != day or source["universe_hash"] != receipt["universe_hash"]:
            raise ValueError(f"F40 source date/revision/universe mismatch: {day}")
        codes = [row["code"] for row in source["sources"]]
        absent = source["no_evidence_codes"]
        if len(codes) != len(set(codes)) or set(codes) & set(absent) or len(codes)+len(absent) != source["expected_stock_days"]:
            raise ValueError(f"F40 source universe is incomplete: {day}")
        manifests[day] = (path, source)
    return manifests


def _day_stage(*, root, day, source_path, source, stage, parameters, theta_length, pool, progress_path):
    stage_root = root / "f40_stages" / stage / f"date={day}"
    stage_root.mkdir(parents=True, exist_ok=True)
    identity = {"schema_version": STAGE_SCHEMA, "stage": stage, "source_manifest_sha256": file_sha256(source_path),
                "parameters": asdict(parameters), "theta40_L_input": theta_length}
    identity_sha = hashlib.sha256(_canonical(identity)).hexdigest()
    receipt_path, support_path = stage_root / "receipt.json", stage_root / "supports.npz"
    if receipt_path.exists() and support_path.exists() and (stage_root / "stock_audit.jsonl").exists():
        receipt = json.loads(receipt_path.read_text())
        if receipt.get("identity_sha256") == identity_sha and receipt.get("support_sha256") == file_sha256(support_path) and receipt.get("audit_sha256") == file_sha256(stage_root / "stock_audit.jsonl"):
            with np.load(support_path, allow_pickle=False) as arrays:
                return {name: WeightedSupportRun(arrays[name+"_values"], arrays[name+"_weights"], receipt["eligible"][name]) for name in receipt["eligible"]}, receipt
    business_stage = "match" if stage.startswith("match_") else "cost" if stage == "cost_2" else stage
    with local_f40_sources(source_path, source) as local_root:
        tasks = [(str(local_root / row["file"]), row, business_stage, asdict(parameters), theta_length) for row in source["sources"]]
        runs = {}
        audits = {}
        counts = {}
        start = time.perf_counter()
        with (stage_root / "stock_audit.jsonl").open("w", encoding="utf-8") as audit:
            for completed, (_, code, supports, telemetry) in enumerate(_bounded_map(pool, tasks), start=1):
                for name, support in supports.items():
                    runs.setdefault(name, {})[code] = support
                for key in ("episodes", "candidates", "matches", "simple_path_edges", "nonzero_orders"):
                    counts[key] = counts.get(key, 0) + int(telemetry.get(key, 0))
                audits[code] = {"date": day, "code": code, **telemetry}
                audit.write(json.dumps(audits[code], sort_keys=True) + "\n")
                if completed % 16 == 0:
                    atomic_write_json(progress_path, {"phase": "f40_staged_calibration", "stage": stage, "date": day, "completed_stocks": completed, "total_stocks": len(tasks), "updated_unix": time.time()})
    with (stage_root / "stock_audit.jsonl").open("w", encoding="utf-8") as audit:
        for code in sorted(audits):
            audit.write(json.dumps(audits[code], sort_keys=True) + "\n")
    combined = {name: merge_equal_stock_days([values[code] for code in sorted(values)]) for name, values in runs.items()}
    arrays = {}
    for name, run in combined.items():
        arrays[name+"_values"], arrays[name+"_weights"] = run.values, run.weights
    temporary = support_path.with_suffix(".pending")
    with temporary.open("wb") as handle:
        np.savez(handle, **arrays)
    temporary.replace(support_path)
    receipt = {**identity, "identity_sha256": identity_sha, "support_sha256": file_sha256(support_path),
               "audit_sha256": file_sha256(stage_root / "stock_audit.jsonl"), "eligible": {name: run.eligible_observations for name, run in combined.items()},
               "counts": counts, "completed_stocks": len(tasks), "wall_seconds": time.perf_counter()-start}
    atomic_write_json(receipt_path, receipt)
    return combined, receipt


def calibrate_f40_stages(*, output_root: Path, dates, revision: str, dates_sha256: str, workers: int = 16, progress_path: Path | None = None, source_root: Path | None = None, source_revision: str | None = None):
    root = output_root.resolve()
    progress = progress_path or root / "progress.json"
    source_root = (source_root or root).resolve()
    source_revision = source_revision or revision
    manifests = _load_sources(source_root, dates, source_revision)
    parameters = StructuralCalibrationParameters()
    rounds = []
    stages = []
    theta_length = 1/math.log(2)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for stage, probability in (("episode", .99), ("anchor", .999), ("cost", .05), ("match_1", .5), ("cost_2", .05), ("match_2", .5)):
            # 第二轮重新构造候选和成本；阶段名保留独立证据目录。
            source_stage = "cost" if stage == "cost_2" else stage
            by_name = {}
            receipts = {}
            for day, (path, source) in manifests.items():
                combined, receipt = _day_stage(root=root, day=day, source_path=path, source=source, stage=stage,
                    parameters=parameters, theta_length=theta_length, pool=pool, progress_path=progress)
                for name, run in combined.items():
                    by_name.setdefault(name, []).append(run)
                receipts[day] = hashlib.sha256(_canonical(receipt)).hexdigest()
            quantiles = {}
            for name, runs in by_name.items():
                total = merge_equal_dates(runs)
                if total.eligible_observations <= 0:
                    raise ValueError(f"F40 {stage}/{name} has no positive observations")
                quantiles[name] = right_continuous_quantiles([total], [probability])[probability]
            stages.append({"stage": stage, "input_parameters": asdict(parameters), "theta40_L_input": theta_length, "quantiles": quantiles, "daily_receipt_hashes": receipts})
            if stage == "episode":
                parameters = replace(parameters, f40_episode_wall_seconds=math.ceil(quantiles["episode_wall_seconds"]*1e9)/1e9, f40_episode_event_gap=math.ceil(quantiles["episode_event_gate"]))
            elif stage == "anchor":
                parameters = replace(parameters, f40_search_wall_seconds=math.ceil(quantiles["search_wall_seconds"]*1e9)/1e9,
                    f40_search_event_gap=math.ceil(quantiles["search_event_gate"]), f40_price_upper_ticks=math.ceil(quantiles["price_upper_ticks"]))
            elif source_stage == "cost":
                parameters = replace(parameters, lambda40=quantiles["lambda40"])
            else:
                rounds.append({"round": len(rounds)+1, "theta40_L_input": theta_length, "theta40_L_output": quantiles["theta40_L"], "parameters": asdict(parameters), "daily_receipt_hashes": receipts})
                theta_length = quantiles["theta40_L"]
    result = {"schema_version": STAGE_SCHEMA, "business_revision": revision, "dates": list(dates), "selected_dates_sha256": dates_sha256,
              "source_root": str(source_root), "source_business_revision": source_revision,
              "parameters": asdict(parameters), "theta40_L": theta_length, "rounds": rounds, "stages": stages,
              "source_manifest_sha256_by_date": {day: file_sha256(path) for day, (path, _) in manifests.items()}}
    result["content_sha256"] = hashlib.sha256(_canonical(result)).hexdigest()
    atomic_write_json(root / "f40_stages.json", result)
    return result
