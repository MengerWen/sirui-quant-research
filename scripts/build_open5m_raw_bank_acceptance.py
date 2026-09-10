#!/usr/bin/env python3
"""Validate completed raw-bank artifacts and report the independent 300s gate."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from algobench.formal_raw_bank_startup import file_identity
from algobench.ml.artifacts import atomic_write_json


def guard_acceptance(result, guard):
    events = [guard.get(name, {}).get("events_delta", {}) for name in ("scope", "parent_slice")]
    usage = guard.get("resource_usage", {})
    wall = usage.get("wall_seconds")
    peak = usage.get("memory_peak_bytes")
    correct = bool(result.get("passed") and guard.get("exit_code") == 0
        and guard.get("sentinel_exit_code") == 0 and not guard.get("killed_by_guard")
        and guard.get("memory_max") == "100G" and guard.get("lock_name") == "heavy_task"
        and not guard.get("watchdog", {}).get("triggered")
        and not guard.get("guard_error") and all(not event.get(key, 0) for event in events for key in ("oom", "oom_kill", "max"))
        and peak is not None and 0 < peak <= 100 * 1024**3
        and guard.get("git_revision") == result.get("business_revision"))
    cold = bool(result.get("full_factor_bank_benchmark") and not result.get("diagnostic_stock")
        and not result.get("labels_built") and not result.get("f40_reuse_roots")
        and not result.get("reused_dates") and result.get("runner_body_300s_pass"))
    return dict(business_correctness_passed=correct,
        performance_passed=bool(correct and cold and wall is not None and 0 < wall <= 300),
        business_wall_seconds=wall, memory_peak_bytes=peak,
        memory_headroom_bytes=100*1024**3-peak if peak is not None else None)


def build(root):
    root = Path(root).resolve()
    result = json.loads((root / "result.json").read_text())
    config = json.loads((root / "effective_config.json").read_text())
    guard_pointer = root / "guard_manifest.path"
    guard_path = Path(guard_pointer.read_text().strip())
    guard = json.loads(guard_path.read_text())
    acceptance = guard_acceptance(result, guard)
    acceptance.update(schema_version="open5m-raw-bank-post-exit-acceptance-v1",
        business_revision=result["business_revision"], dates=result["dates"],
        formal_column_count=config["registry"]["formal_column_count"],
        diagnostic_column_count=config["registry"]["diagnostic_column_count"],
        full_universe=not bool(result.get("diagnostic_stock")),
        guard_manifest=file_identity(guard_path),
        timing_scope="guard cgroup wall time including business process startup; cold process does not imply cold OS page cache")
    manifests = {m["date"]: m for m in result.get("factor_manifests", [])}
    files = result.get("output_files", [])
    if set(manifests) != set(result["dates"]) or len(files) != len(result["dates"]):
        raise ValueError("missing completed factor dates or shards")
    all_columns = config["registry"]["formal_columns"] + config["registry"]["diagnostic_columns"]
    accounting, stages = [], []
    for record in files:
        path = Path(record["path"])
        if file_identity(path)["file_sha256"] != record["sha256"]:
            raise ValueError(f"factor shard hash mismatch: {path}")
        frame = pq.read_table(path).to_pandas()
        days = frame["date"].astype(str).unique()
        if len(days) != 1 or days[0] not in manifests:
            raise ValueError("invalid shard date identity")
        manifest = manifests[days[0]]
        codes = sorted(frame["code"].astype(str).str.zfill(6))
        if codes != manifest["expected_codes"] or frame.duplicated(["date", "code"]).any():
            raise ValueError("factor stock-day universe is incomplete")
        if not set(all_columns).issubset(frame.columns):
            raise ValueError("factor shard lacks declared formal or diagnostic columns")
        values = frame[all_columns].to_numpy(float)
        if np.isinf(values).any() or (np.abs(values[np.isfinite(values)]) > 1 + 1e-12).any():
            raise ValueError("factor values violate the bounded bank contract")
        accounting.append(dict(date=days[0], expected_stocks=len(codes), actual_stocks=len(frame),
            no_evidence_stocks=manifest["no_evidence_stock_count"],
            finite_factor_values=int(np.isfinite(values).sum())))
        stages.extend(dict(date=days[0], stage=name, seconds=seconds)
            for name, seconds in manifest.get("timing_seconds", {}).items())
    complete = Path(result["complete_manifest_path"])
    if not complete.is_file():
        raise ValueError("complete multiwindow manifest is absent")
    acceptance["complete_manifest"] = file_identity(complete)
    acceptance["factor_files"] = files
    acceptance["passed"] = acceptance["business_correctness_passed"]
    pd.DataFrame(accounting).to_parquet(root / "universe_accounting.parquet", index=False)
    pd.DataFrame(stages).to_parquet(root / "stage_metrics.parquet", index=False)
    atomic_write_json(root / "FACTOR_BANK_RESULT.json", acceptance)
    return acceptance


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    print(json.dumps(build(parser.parse_args().run_root), ensure_ascii=False))
