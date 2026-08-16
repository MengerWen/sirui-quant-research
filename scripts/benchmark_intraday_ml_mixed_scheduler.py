#!/usr/bin/env python3
"""Study-free mixed CPU/memory scheduler canary for resource contract V2."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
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


def _ae_cpu_worker(input_path: str, output_path: str) -> dict[str, Any]:
    import benchmark_intraday_ml_ae_gpu as ae

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    code = ae.worker(argparse.Namespace(
        input=Path(input_path), output=output, device="cpu",
        latent_dimension=20, seed=20260804, batch_size=8192,
    ))
    if code != 0:
        raise RuntimeError(f"CPU AE canary worker returned {code}")
    result = json.loads(output.read_text(encoding="utf-8"))
    return {
        "result_hash": f"{result['state_sha256']}:{result['prediction_sha256']}",
        "peak_rss_bytes": result["peak_rss_kib"] * 1024,
        "peak_cuda_allocated_bytes": result["peak_cuda_allocated_bytes"],
        "gpu_utilization_mean_percent": result["gpu_utilization_mean_percent"],
        "gpu_utilization_peak_percent": result["gpu_utilization_peak_percent"],
        "nvidia_smi_peak_memory_mib": result["nvidia_smi_peak_memory_mib"],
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


def _freeze_no_rf_task_inventory(source: Path, target: Path) -> Path:
    manifest = json.loads(source.read_text(encoding="utf-8"))
    by_family: dict[str, list[Path]] = {"pspline_gam": [], "xgboost": []}
    source_family_counts: dict[str, int] = {}
    for item in manifest["tasks"]:
        task_path = Path(item["path"])
        task = json.loads(task_path.read_text(encoding="utf-8"))
        family = str(task["family"])
        source_family_counts[family] = source_family_counts.get(family, 0) + 1
        if family in by_family:
            by_family[family].append(task_path)
    selected_paths = [*by_family["pspline_gam"][:1], *by_family["xgboost"][:4]]
    selected = [{
        "path": str(path), "sha256": _sha256(path),
        "family": str(json.loads(path.read_text(encoding="utf-8"))["family"]),
    } for path in selected_paths]
    if [row["family"] for row in selected] != ["pspline_gam", *("xgboost",) * 4]:
        raise RuntimeError("no-RF mixed canary selected task inventory differs")
    frozen = {
        "schema_version": "intraday_ml_no_rf_mixed_task_inventory_v1",
        "source_manifest_path": str(source.resolve()),
        "source_manifest_sha256": _sha256(source),
        "source_family_counts": source_family_counts,
        "source_random_forest_records_rejected": source_family_counts.get("random_forest", 0),
        "tasks": selected,
        "task_count": len(selected),
        "random_forest_task_inventory_count": 0,
        "random_forest_ready_queue_count": 0,
        "random_forest_dispatch_allowed": False,
    }
    _write_new(target, frozen)
    return target


def _tasks(
    manifest_path: Path, ae_input: Path, output_root: Path,
):
    from algobench.ml.execution_contracts import family_resource_policy
    from algobench.ml.resource_scheduler import ScheduledTask

    pspline, xgboost = _selected_task_paths(manifest_path)
    tasks = [ScheduledTask(
        "mixed-pspline", "pspline_gam", family_resource_policy("pspline_gam").request,
        _compute_worker, (str(pspline), str(output_root / "pspline.json")),
    )]
    tasks.extend(
        ScheduledTask(
            f"mixed-xgboost-{index}", "xgboost", family_resource_policy("xgboost").request,
            _compute_worker, (str(path), str(output_root / f"xgboost_{index}.json")),
        )
        for index, path in enumerate(xgboost)
    )
    tasks.append(ScheduledTask(
        "mixed-ae-cpu", "ae_ridge", family_resource_policy("ae_ridge").request,
        _ae_cpu_worker, (str(ae_input), str(output_root / "ae_cpu.json")),
    ))
    return tuple(tasks)


def main() -> int:
    from algobench.ml.contracts import load_no_rf_contract_bundle
    from algobench.ml.resource_scheduler import ResourceScheduler

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-manifest", type=Path, required=True)
    parser.add_argument("--ae-input", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    status = subprocess.check_output(
        ["git", "status", "--porcelain=v1"], cwd=ROOT, text=True,
    ).strip()
    if revision != args.expected_revision or status:
        raise RuntimeError("mixed canary checkout differs or is not clean")
    if args.output_root.exists():
        raise RuntimeError("mixed canary output root must be absent")
    args.output_root.mkdir(parents=True)
    no_rf_task_manifest = _freeze_no_rf_task_inventory(
        args.task_manifest, args.output_root / "NO_RF_MIXED_TASK_INVENTORY.json",
    )
    bundle = load_no_rf_contract_bundle(ROOT / "因子/algobench/configs")
    runtime = bundle.stages["runtime_compute"]
    summaries = []
    for label, slots in (("serial", 1), ("parallel", 12)):
        contract = copy.deepcopy(runtime)
        contract["cpu"]["dispatch_slots"] = slots
        scheduler = ResourceScheduler({
            "runtime_compute": contract,
            "family_policy": bundle.stages["family_policy"],
        })
        started = time.perf_counter()
        timeline: dict[str, dict[str, float]] = {}

        def callback(event, task, detail):
            if event in {"start", "complete"}:
                timeline.setdefault(task.task_id, {})[event] = time.perf_counter() - started

        results = scheduler.run(
            _tasks(no_rf_task_manifest, args.ae_input, args.output_root / label),
            event_callback=callback,
        )
        summaries.append({
            "label": label, "dispatch_slots": slots,
            "wall_seconds": time.perf_counter() - started,
            "result_hashes": {item.task_id: item.value["result_hash"] for item in results},
            "scheduler_contract": scheduler.contract_record(),
            "results": {item.task_id: item.value for item in results},
            "timeline": timeline,
            "scheduler_events": list(scheduler.events),
        })
    parallel_timeline = summaries[1]["timeline"]
    ae_window = parallel_timeline.get("mixed-ae-cpu", {})
    overlap_task_ids = [
        task_id for task_id, window in parallel_timeline.items()
        if task_id != "mixed-ae-cpu"
        and {"start", "complete"}.issubset(window)
        and {"start", "complete"}.issubset(ae_window)
        and max(window["start"], ae_window["start"])
        < min(window["complete"], ae_window["complete"])
    ]
    hashes_equal = summaries[0]["result_hashes"] == summaries[1]["result_hashes"]
    ae_result = summaries[1]["results"]["mixed-ae-cpu"]
    cpu_only_verified = bool(
        ae_result["peak_cuda_allocated_bytes"] == 0
        and summaries[1]["scheduler_contract"]["gpu_token_limit"] == 0
    )
    passed = bool(hashes_equal and overlap_task_ids and cpu_only_verified)
    comparison = {
        "schema_version": "intraday_ml_mixed_scheduler_comparison_v2",
        "status": "pass" if passed else "fail",
        "business_run_revision": args.expected_revision,
        "observational_comparison_only": True,
        "study_id": None,
        "source_task_manifest_sha256": _sha256(args.task_manifest),
        "no_rf_task_manifest_path": str(no_rf_task_manifest.resolve()),
        "no_rf_task_manifest_sha256": _sha256(no_rf_task_manifest),
        "ae_input_sha256": _sha256(args.ae_input),
        "serial": summaries[0], "parallel": summaries[1],
        "serial_parallel_hashes_equal": hashes_equal,
        "speedup": summaries[0]["wall_seconds"] / summaries[1]["wall_seconds"],
        "cpu_ae_overlap_observed": bool(overlap_task_ids),
        "overlap_cpu_task_ids": overlap_task_ids,
        "ae_cpu_only_route_verified": cpu_only_verified,
        "gpu_route_rejected_by_numerical_contract": True,
        "restricted_label_roles_opened": [], "formal_research_run_started": False,
        "random_forest_task_inventory_count": 0,
        "random_forest_ready_queue_count": 0,
        "random_forest_dispatched_count": 0,
        "random_forest_completed_count": 0,
        "random_forest_artifact_count": 0,
    }
    comparison_path = args.output_root / "MIXED_SCHEDULER_COMPARISON.json"
    _write_new(comparison_path, comparison)
    ae_mixed_path = args.output_root / "AE_CPU_MIXED_COMPARISON.json"
    _write_new(ae_mixed_path, {
        "schema_version": "intraday_ml_ae_cpu_mixed_comparison_v2",
        "status": "pass" if passed else "fail",
        "business_run_revision": args.expected_revision,
        "serial_parallel_hashes_equal": hashes_equal,
        "cpu_ae_overlap_observed": bool(overlap_task_ids),
        "overlap_cpu_task_ids": overlap_task_ids,
        "serial_ae": summaries[0]["results"]["mixed-ae-cpu"],
        "parallel_ae": ae_result,
        "restricted_label_roles_opened": [],
        "formal_research_run_started": False,
    })
    result_path = args.output_root / "MIXED_SCHEDULER_RESULT.json"
    _write_new(result_path, {
        "schema_version": "intraday_ml_mixed_scheduler_result_v2",
        "status": "complete" if passed else "failed",
        "business_run_revision": args.expected_revision,
        "comparison_path": str(comparison_path.resolve()),
        "comparison_sha256": _sha256(comparison_path),
        "ae_cpu_comparison_path": str(ae_mixed_path.resolve()),
        "ae_cpu_comparison_sha256": _sha256(ae_mixed_path),
        "restricted_label_roles_opened": [],
        "eligible_as_parent": False,
        "parent_eligibility": "canary_not_parent",
    })
    print(json.dumps({
        "status": "pass" if passed else "fail",
        "hashes_equal": hashes_equal, "speedup": comparison["speedup"],
        "cpu_ae_overlap_observed": bool(overlap_task_ids),
        "serial_wall": summaries[0]["wall_seconds"], "parallel_wall": summaries[1]["wall_seconds"],
    }, sort_keys=True))
    return 0 if passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
