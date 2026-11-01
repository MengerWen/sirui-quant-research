"""Complete-process performance receipts and exact four-source comparisons."""
import json
from dataclasses import asdict
import math
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import pandas as pd
import numpy as np

from .formal_model328_manifest import content_hash
from .formal_factor_run_schedule import SOURCES
from .ml.artifacts import sha256_file


def business_code_identity(root, resources=None):
    paths = subprocess.check_output(["git", "ls-files", "-z", "--", "*.py", "*.sh"], cwd=root).decode().split("\0")
    files = [{"path": name, "sha256": sha256_file(Path(root) / name)} for name in paths if name and
             not any(part in {"tests", "reports", ".artifacts"} for part in Path(name).parts)]
    from .formal_factor_native_execution import native_factor_identity
    native = native_factor_identity(resources or {})
    from .formal_array_native import array_native_identity
    arrays = array_native_identity(resources or {})
    if arrays is not None:
        payload = dict(files=files, native_array_engine=arrays)
        if native is not None:
            payload['native_pair_engine'] = native
        return dict(**payload, sha256=content_hash(payload))
    if native is None:
        return dict(files=files, sha256=content_hash(files))
    return dict(files=files, native_pair_engine=native, sha256=content_hash(dict(files=files, native_pair_engine=native)))


def guard_business_acceptance(guard, identity):
    timing = guard.get("business_command_timing") or {}
    resources = guard.get("resource_usage", {})
    seconds, raw = timing.get("active_wall_seconds"), timing.get("raw_wall_seconds")
    if (guard.get("git_revision") != identity["revision"] or guard.get("mode") != "systemd" or
            guard.get("exit_code") != 0 or guard.get("sentinel_exit_code") != 0 or guard.get("guard_error") or
            guard.get("killed_by_guard") or guard.get("termination_reason") or
            guard.get("memory_max") != "100G" or guard.get("memory_swap_max") != "0" or
            guard.get("cpu_quota") != "1600%" or guard.get("watchdog", {}).get("triggered") or
            timing.get("schema_version") != "guard-business-command-timing-v1" or timing.get("exit_code") != 0 or
            timing.get("command") != guard.get("argv") or not isinstance(seconds, (int, float)) or
            not math.isfinite(seconds) or not isinstance(raw, (int, float)) or not 0 < seconds <= raw + .001 or
            not 0 < resources.get("memory_peak_bytes", 0) <= 100*1024**3 or resources.get("swap_peak_bytes") != 0):
        raise ValueError("complete guarded factor command timing/resource/exit acceptance differs")
    for group in ("scope", "parent_slice"):
        if any(guard.get(group, {}).get("events_delta", {}).get(name) != 0 for name in ("oom", "oom_kill", "max")):
            raise ValueError("factor command has unresolved scope/account resource events")
    for field in ("memory_peak_bytes", "swap_peak_bytes", "cpu_usage_seconds", "wall_seconds"):
        if guard.get("resource_evidence", {}).get(field, {}).get("status") != "observed":
            raise ValueError("factor command resource evidence is unavailable")
    return seconds


def complete_process_sample(store, day, header, guard, *, guard_path):
    merged = store.load(day, "model328")
    command = guard.get("argv", ())
    profile_command = any(command[index] == "-m" and command[index + 1] in {"cProfile", "profile", "trace"}
                          for index in range(len(command) - 1))
    if (merged is None or not merged.get("complete_business_timing") or not header.get("fresh_process") or
            header.get("dates") != [day] or header.get("identity") != store.identity or
            header.get("profile_instrumented") is not False or not header.get("cache_identity") or
            header.get("source_reuse") or header.get("precomputed_inputs") or profile_command):
        raise ValueError("performance sample requires a fresh complete four-source day")
    seconds = guard_business_acceptance(guard, store.identity)
    history = store.read_json("resource_history.json")
    if (history is None or history.get("violation") or not 0 <= history.get("hot_staging_peak_bytes", -1) <=
            history.get("hot_staging_limit_bytes", 0) <= 8*1024**3 or not history.get("samples")):
        raise ValueError("performance sample hot staging resource evidence differs")
    pressure = day in store.identity["priority_dates"]
    return dict(schema_version="szse-model328-complete-process-sample-v1", date=day, source="model328",
        date_class="pressure" if pressure else "ordinary", columns=store.identity["model_columns"],
        identity=store.identity, attempt=header["attempt"], role=header["role"], fresh_process=True,
        complete_business_timing=True, profile_instrumented=False, business_correctness_passed=True,
        resource_passed=True, performance_passed=pressure or seconds <= 300., business_wall_seconds=seconds,
        raw_business_wall_seconds=guard["business_command_timing"]["raw_wall_seconds"],
        complete_guard_wall_seconds=guard["resource_usage"]["wall_seconds"],
        source_receipts=merged["source_receipts"], merged_receipt_sha256=store.receipt_hash(day, "model328"),
        artifacts=merged["artifacts"], output_root=str(store.root), hot_root=str(store.hot_root),
        process_pid=header["process_pid"], cache_identity=header["cache_identity"],
        guard=dict(path=str(guard_path), sha256=store._hash(guard_path)), resources=guard["resource_usage"],
        resource_history=history, resource_history_sha256=store._hash(store.root / "resource_history.json"),
        **({"object_publication": asdict(store.publisher)} if store.publisher else {}))


def compare_complete_days(left, right, *, old_evidence):
    for key in ("date", "columns"):
        if left[key] != right[key]: raise ValueError("complete factor comparison scope differs")
    panels = []
    for sample in (left, right):
        artifact = next(item for item in sample["artifacts"] if item["role"] == "panel")
        if sample.get("object_publication"):
            from .artifact_io import ObjectPublication
            publisher = ObjectPublication(**sample["object_publication"])
            with TemporaryDirectory(prefix="complete-panel-comparison-") as temporary:
                path = Path(temporary) / "panel.parquet"
                publisher.stage_verified(artifact["path"], path, expected_sha256=artifact["sha256"], maximum_bytes=64 * 1024**2)
                panels.append(pd.read_parquet(path))
        else:
            panels.append(pd.read_parquet(artifact["path"]))
    pd.testing.assert_frame_equal(*panels, check_exact=True)
    values=[frame[left['columns']].to_numpy(dtype=np.float64,na_value=np.nan) for frame in panels]
    if (not np.array_equal(np.isnan(values[0]),np.isnan(values[1]))
            or not np.array_equal(values[0][np.isfinite(values[0])].view(np.uint64),
                values[1][np.isfinite(values[1])].view(np.uint64))):
        raise ValueError('complete factor comparison floating bits or NaN positions differ')
    evidence = [old_evidence(sample) for sample in (left, right)]
    if not evidence[0].get("exactness") or evidence[0] != evidence[1]:
        raise ValueError("old256 candidate/order/shared scientific identities differ")
    return dict(status="accepted", date=left["date"], compared_columns=len(left["columns"]), rows=len(panels[0]),
                values_exact=True, nan_positions_exact=True, old_scientific_evidence_sha256=content_hash(evidence[0]))
