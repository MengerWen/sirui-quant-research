#!/usr/bin/env python3
"""Compute buy/sell phase panels against the accepted total date/universe contract."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, as_completed
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import time

import numpy as np
import pandas as pd
from run_open5m_cancel_phase_panel import (
    ROOT, atomic_json, cancel_phase_columns, cancel_phase_registry_hash, commit_day,
    day_identity, digest, file_hash, iter_source, validate_dates, validate_day,
)
from algobench.cancel_phase_panel import compute_cancel_phase_directions_stock_day

DIRECTIONS = ("buy", "sell")
CONTRACT = {
    "schema": "cancel-phase-directions-v1", "directions": list(DIRECTIONS),
    "side_source": "eligible lifecycle original order side B/S",
    "all_order_denominator": "all eligible new orders within the selected side",
    "base_registry_hash": cancel_phase_registry_hash(), "core_changed": False,
}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def compute_factor_only_day(day, codes, settings, scratch, *, directions=DIRECTIONS, scheduler_factory=None,
                            source_gap_registry=None, replay_options=None):
    """Accept controller-selected dates without producing Total or labels."""
    from algobench.formal_cancel_source import compute_direction_day
    return compute_direction_day(day, codes, settings, scratch, directions=directions, scheduler_factory=scheduler_factory,
        source_gap_registry=source_gap_registry, **({"replay_options": replay_options} if replay_options is not None else {}))


def check_direction_day(root, direction, revision, config_hash, baseline_identity):
    manifest = validate_day(root)
    identity = manifest["identity"]
    for key, value in {
        "direction": direction, "direction_contract": CONTRACT,
        "revision": revision, "config_hash": config_hash,
        "date": baseline_identity["date"], "codes": baseline_identity["codes"],
        "input_identity": baseline_identity["input_identity"],
    }.items():
        if identity.get(key) != value:
            raise ValueError(f"direction shard identity mismatch: {key}")
    return manifest


def compare_total(actual, expected):
    pd.testing.assert_frame_equal(actual[["date", "code"]], expected[["date", "code"]])
    a = actual[list(cancel_phase_columns())].to_numpy(dtype=float)
    b = expected[list(cancel_phase_columns())].to_numpy(dtype=float)
    np.testing.assert_array_equal(np.isnan(a), np.isnan(b))
    np.testing.assert_allclose(a, b, rtol=1e-12, atol=1e-12, equal_nan=True)
    finite = np.isfinite(a) & np.isfinite(b)
    return {"rows": len(actual), "columns": 24, "nan_masks_equal": True,
            "max_absolute_error": float(np.max(np.abs(a[finite] - b[finite]))) if finite.any() else 0.0,
            "rtol": 1e-12, "atol": 1e-12}


def run(*, baseline, output, scratch, revision, workers=14, resume=False):
    from evaluate_open5m_cancel_phase_2026h1 import evaluate_run
    started = time.perf_counter()
    baseline, output, scratch = map(lambda p: Path(p).resolve(), (baseline, output, scratch))
    if any(a == b or a in b.parents or b in a.parents
           for a, b in ((baseline, output), (baseline, scratch), (output, scratch))):
        raise ValueError("baseline, output and scratch must be independent")
    if not 1 <= workers <= int(os.environ.get("SIRUI_CPU_QUOTA", "16")) - 2:
        raise ValueError("leave two CPUs for the source/parser/coordinator")
    if (output / "RUN_SEAL.json").exists():
        raise ValueError("sealed output cannot be modified")
    if not (baseline / "RUN_SEAL.json").is_file():
        raise ValueError("baseline must have an accepted seal")
    base_run = read_json(baseline / "panel/run_manifest.json")
    dates = validate_dates(base_run["dates"], full_history=True)
    if base_run["status"] != "complete":
        raise ValueError("baseline panel is incomplete")
    base_hash = file_hash(baseline / "panel/run_manifest.json")
    config_hash = digest({"contract": CONTRACT, "baseline_manifest_sha256": base_hash,
                          "workers": workers, "worker_internal_threads": 1})
    output.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    if any(scratch.iterdir()):
        raise ValueError("scratch must be empty")
    identity = {"revision": revision, "config_hash": config_hash, "baseline": str(baseline),
                "baseline_manifest_sha256": base_hash, "contract": CONTRACT,
                "workers": workers, "worker_internal_threads": 1, "scratch": str(scratch)}
    identity_path = output / "direction_run_identity.json"
    if identity_path.exists():
        if not resume or read_json(identity_path) != identity:
            raise ValueError("existing direction run is not compatible")
    elif resume:
        raise ValueError("resume requires a direction identity")
    atomic_json(identity_path, identity)
    progress = output / "progress.json"
    atomic_json(progress, {"stage": "validate_baseline", "completed_days": 0})
    baseline_days = {}
    for index, day in enumerate(dates):
        baseline_days[day] = validate_day(baseline / "panel/days" / day)
        if index % 50 == 0:
            atomic_json(progress, {"stage": "validate_baseline", "validated_days": index + 1})
    manifests = {}
    for side in DIRECTIONS:
        manifests[side] = {"schema_version": "cancel-phase-direction-panel-v1",
            **identity, "direction": side, "registry_hash": cancel_phase_registry_hash(),
            "dates": list(dates), "dates_hash": digest(list(dates)), "full_history": True,
            "benchmark": False, "status": "running", "days": [], "reused_days": []}
    sequence = ("2026-06-30",) + tuple(d for d in dates if d != "2026-06-30")
    columns = list(cancel_phase_columns())
    computed_days, reused_days, day_timings = [], [], []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for day in sequence:
            day_started = time.perf_counter()
            base_identity = baseline_days[day]["identity"]
            codes = tuple(base_identity["codes"])
            code_set = set(codes)
            paths = {side: output / side / "panel/days" / day for side in DIRECTIONS}
            existing = [side for side in DIRECTIONS if paths[side].exists()]
            for side in existing:
                if not resume:
                    raise FileExistsError(paths[side])
                check_direction_day(paths[side], side, revision, config_hash, base_identity)
            if len(existing) == 2:
                if day == "2026-06-30" and not (output / "total_comparison.json").is_file():
                    raise ValueError("canary comparison evidence is missing")
                reused_days.append(day)
                for side in DIRECTIONS:
                    manifests[side]["reused_days"].append(day)
                    manifests[side]["days"].append(str(paths[side]))
                continue
            sides = ("total", *DIRECTIONS) if day == "2026-06-30" else DIRECTIONS
            rows = {side: [] for side in sides}
            diagnostics = {side: [] for side in sides}
            pending, observed, telemetry = {}, set(), {}
            last_progress = 0.0
            atomic_json(progress, {"stage": "factor_computation", "date": day,
                                  "completed_days": len(computed_days) + len(reused_days),
                                  "day_completed_stocks": 0, "day_total_stocks": len(codes)})
            def consume():
                nonlocal last_progress
                future = next(as_completed(pending))
                pending.pop(future)
                result = future.result()
                for side in sides:
                    row, diag, _ = result[side]
                    rows[side].append(row)
                    diagnostics[side].append(diag)
                if time.monotonic() - last_progress >= 5:
                    atomic_json(progress, {"stage": "factor_computation", "date": day,
                        "completed_days": len(computed_days) + len(reused_days),
                        "day_completed_stocks": len(rows["buy"]), "day_total_stocks": len(codes)})
                    last_progress = time.monotonic()
            with closing(iter_source(day, codes, telemetry)) as source:
                for code, frame in source:
                    if code not in code_set or code in observed:
                        raise ValueError("source stock inventory mismatch")
                    observed.add(code)
                    while len(pending) >= workers * 2:
                        consume()
                    pending[pool.submit(compute_cancel_phase_directions_stock_day, frame,
                                        day=day, code=code, directions=sides)] = code
            empty = pd.DataFrame(columns=["code", "channel_no", "seq", "ts", "qty", "etype", "side",
                                          "price_tick", "order_id", "bid_id", "ask_id", "ord_type"])
            for code in sorted(code_set - observed):
                while len(pending) >= workers * 2:
                    consume()
                pending[pool.submit(compute_cancel_phase_directions_stock_day, empty,
                                    day=day, code=code, directions=sides)] = code
            while pending:
                consume()
            source_identity = telemetry.pop("input_identity")
            if source_identity != base_identity["input_identity"]:
                atomic_json(output / f"source_mismatch_{day}.json",
                            {"expected": base_identity["input_identity"], "actual": source_identity})
                raise ValueError(f"source differs from accepted total input on {day}")
            panels = {side: pd.DataFrame(rows[side]).sort_values("code").reset_index(drop=True) for side in sides}
            diags = {side: pd.DataFrame(diagnostics[side]).sort_values("code").reset_index(drop=True) for side in sides}
            if "total" in sides:
                comparison = compare_total(panels["total"], pd.read_parquet(baseline / "panel/days" / day / "factors.parquet"))
                for field in ("eligible_orders", "cancel_events", "cancel_orders"):
                    np.testing.assert_array_equal(diags["buy"][field] + diags["sell"][field], diags["total"][field])
                comparison.update(date=day, direction_counts_partition_total=True, revision=revision,
                                  source_identity_equal=True)
                atomic_json(output / "total_comparison.json", comparison)
            for side in DIRECTIONS:
                if side not in existing:
                    shard_identity = {**day_identity(day, codes, revision, config_hash, source_identity),
                                      "direction": side, "direction_contract": CONTRACT}
                    commit_day(paths[side], shard_identity, panels[side], diags[side],
                               {**telemetry, "direction": side, "shared_day_wall_seconds": time.perf_counter() - day_started})
                check_direction_day(paths[side], side, revision, config_hash, base_identity)
                manifests[side]["days"].append(str(paths[side]))
                atomic_json(output / side / "panel/run_manifest.json", manifests[side])
            elapsed = time.perf_counter() - day_started
            computed_days.append(day)
            day_timings.append({"date": day, "stocks": len(codes), "wall_seconds": elapsed})
            atomic_json(output / "factor_progress.json", {"computed_days": computed_days, "reused_days": reused_days,
                                                        "day_timings": day_timings})
            print(json.dumps({"stage": "day_complete", "date": day, "days": len(computed_days) + len(reused_days),
                              "stocks": len(codes), "seconds": round(elapsed, 3)}), flush=True)
    factor_wall = time.perf_counter() - started
    for side in DIRECTIONS:
        manifests[side].update(status="complete", days=[str(output / side / "panel/days" / d) for d in dates],
                               shared_factor_wall_seconds=factor_wall)
        atomic_json(output / side / "panel/run_manifest.json", manifests[side])
    label_root = baseline / "labels/intraday_labels/intraday_vwap_0944_0945_from_0935_v1/shards"
    evaluations = {}
    for side in DIRECTIONS:
        atomic_json(progress, {"stage": "evaluation", "direction": side, "completed_days": len(dates)})
        evaluation_started = time.perf_counter()
        ev = output / side / "evaluation"
        if ev.exists() and any(ev.iterdir()):
            raise FileExistsError("evaluation output exists; preserve and inspect before resuming")
        evaluate_run(output / side / "panel", label_root, ev, evaluation_revision=revision)
        em = read_json(ev / "evaluation_manifest.json")
        em.update(direction=side, direction_contract=CONTRACT)
        atomic_json(ev / "evaluation_manifest.json", em)
        daily, summary = pd.read_parquet(ev / "daily_ic.parquet"), pd.read_parquet(ev / "period_summary.parquet")
        if len(daily) != 601 * 24 or len(summary) != 45 * 24:
            raise ValueError("evaluation inventory mismatch")
        evaluations[side] = {"daily_records": len(daily), "summary_records": len(summary),
                             "wall_seconds": time.perf_counter() - evaluation_started}
        print(json.dumps({"stage": "evaluation_complete", "direction": side, **evaluations[side]}), flush=True)
    result = {"status": "complete", **identity, "dates": list(dates), "day_count": len(dates),
              "factor_count_per_direction": 24, "stock_days_per_direction": sum(m["rows"] for m in baseline_days.values()),
              "computed_days": computed_days, "reused_days": reused_days,
              "factor_wall_seconds": factor_wall, "evaluations": evaluations,
              "business_wall_seconds": time.perf_counter() - started,
              "total_comparison": read_json(output / "total_comparison.json"),
              "baseline_seal_sha256": file_hash(baseline / "RUN_SEAL.json"),
              "scratch_orphans": [str(p) for p in scratch.iterdir()],
              "finished_at": datetime.now(timezone.utc).isoformat()}
    atomic_json(output / "DIRECTION_RESULT.json", result)
    atomic_json(progress, {"stage": "complete", "completed_days": len(dates)})
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "output", "scratch", "revision"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--workers", type=int, default=14)
    p.add_argument("--resume", action="store_true")
    args = vars(p.parse_args())
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip() != args["revision"]:
        raise ValueError("business checkout differs from requested revision")
    run(**args)
