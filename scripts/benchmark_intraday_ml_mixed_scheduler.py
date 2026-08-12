#!/usr/bin/env python3
"""Study-free mixed CPU/memory/GPU scheduler canary."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
sys.path.insert(0, str(ROOT / "scripts"))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_new(path: Path, payload: dict[str, Any]) -> None:
    if path.exists():
        raise RuntimeError(f"immutable mixed canary artifact exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _compute_worker(task_path: str, output_path: str) -> dict[str, Any]:
    import benchmark_intraday_ml_compute as compute

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    code = compute.worker(argparse.Namespace(task=Path(task_path), output=output))
    if code != 0:
        raise RuntimeError(f"compute canary worker returned {code}")
    result = json.loads(output.read_text(encoding="utf-8"))
    return {
        "result_hash": result["result_logical_sha256"],
        "peak_rss_bytes": result["peak_rss_bytes"], "family": result["family"],
    }


def _gpu_worker(input_path: str, output_path: str) -> dict[str, Any]:
    import benchmark_intraday_ml_ae_gpu as ae

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    code = ae.worker(argparse.Namespace(
        input=Path(input_path), output=output, device="cuda:0",
        latent_dimension=20, seed=20260804, batch_size=8192,
    ))
    if code != 0:
        raise RuntimeError(f"GPU canary worker returned {code}")
    result = json.loads(output.read_text(encoding="utf-8"))
    return {
        "result_hash": f"{result['state_sha256']}:{result['prediction_sha256']}",
        "peak_rss_bytes": result["peak_rss_kib"] * 1024,
        "peak_cuda_allocated_bytes": result["peak_cuda_allocated_bytes"],
        "gpu_utilization_mean_percent": result["gpu_utilization_mean_percent"],
        "family": "ae_ridge",
    }


def _selected_task_paths(manifest_path: Path) -> tuple[Path, list[Path]]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    by_family: dict[str, list[Path]] = {"pspline_gam": [], "xgboost": []}
    for item in manifest["tasks"]:
        path = Path(item["path"])
        family = json.loads(path.read_text(encoding="utf-8"))["family"]
        if family in by_family:
            by_family[family].append(path)
    if not by_family["pspline_gam"] or not by_family["xgboost"]:
        raise RuntimeError("mixed canary task manifest is incomplete")
    return by_family["pspline_gam"][0], by_family["xgboost"][:4]


def _tasks(
    manifest_path: Path, ae_input: Path, output_root: Path,
):
    from algobench.ml.resource_scheduler import ResourceRequest, ScheduledTask

    pspline, xgboost = _selected_task_paths(manifest_path)
    tasks = [ScheduledTask(
        "mixed-pspline", "pspline_gam", ResourceRequest(1, 16 * 1024**3),
        _compute_worker, (str(pspline), str(output_root / "pspline.json")),
    )]
    tasks.extend(
        ScheduledTask(
            f"mixed-xgboost-{index}", "xgboost", ResourceRequest(1, 2 * 1024**3),
            _compute_worker, (str(path), str(output_root / f"xgboost_{index}.json")),
        )
        for index, path in enumerate(xgboost)
    )
    tasks.append(ScheduledTask(
        "mixed-ae-gpu", "ae_ridge", ResourceRequest(1, 3 * 1024**3, 1),
        _gpu_worker, (str(ae_input), str(output_root / "ae_gpu.json")),
    ))
    return tuple(tasks)


def main() -> int:
    from algobench.ml.contracts import load_contract_bundle
    from algobench.ml.resource_scheduler import ResourceScheduler

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-manifest", type=Path, required=True)
    parser.add_argument("--ae-input", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    runtime = load_contract_bundle(ROOT / "因子/algobench/configs").stages["runtime_compute"]
    summaries = []
    for label, slots in (("serial", 1), ("parallel", 12)):
        contract = copy.deepcopy(runtime)
        contract["cpu"]["dispatch_slots"] = slots
        scheduler = ResourceScheduler({"runtime_compute": contract})
        started = time.perf_counter()
        results = scheduler.run(_tasks(args.task_manifest, args.ae_input, args.output_root / label))
        summaries.append({
            "label": label, "dispatch_slots": slots,
            "wall_seconds": time.perf_counter() - started,
            "result_hashes": {item.task_id: item.value["result_hash"] for item in results},
            "scheduler_contract": scheduler.contract_record(),
            "results": {item.task_id: item.value for item in results},
        })
    payload = {
        "schema_version": "intraday_ml_mixed_scheduler_canary_v1", "study_id": None,
        "task_manifest_sha256": _sha256(args.task_manifest), "ae_input_sha256": _sha256(args.ae_input),
        "serial": summaries[0], "parallel": summaries[1],
        "serial_parallel_hashes_equal": summaries[0]["result_hashes"] == summaries[1]["result_hashes"],
        "speedup": summaries[0]["wall_seconds"] / summaries[1]["wall_seconds"],
        "restricted_label_roles_opened": [], "formal_research_run_started": False,
    }
    _write_new(args.output_root / "MIXED_CANARY.json", payload)
    print(json.dumps({
        "hashes_equal": payload["serial_parallel_hashes_equal"], "speedup": payload["speedup"],
        "serial_wall": summaries[0]["wall_seconds"], "parallel_wall": summaries[1]["wall_seconds"],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
