"""Run frozen selected dates with one imported L2 engine and durable daily progress."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import time

from _grouped_calibration_execution import require_execution_checkout

ROOT = Path(__file__).resolve().parents[1]
NORMAL = "2025-04-02"
EXTREME = "2024-12-30"


def phase_dates(phase, selected, gate=None):
    if phase == "normal":
        return [NORMAL]
    if phase == "extreme":
        if not gate or gate.get("normal_passed") is not True:
            raise ValueError("ordinary-day timing gate must pass before the extreme day")
        return [EXTREME]
    if phase == "remaining":
        required = ["normal_passed", "extreme_passed", "l2_extrapolation_passed", "rq_extrapolation_passed",
                    "analysis_extrapolation_passed", "canary_correctness_passed"]
        if not gate or any(gate.get(k) is not True for k in required):
            raise ValueError("all canary gates must pass before remaining dates")
        return [day for day in selected if day not in [NORMAL, EXTREME]]
    raise ValueError("unknown phase")


def atomic_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def validate_saved_day(run_root, day, revision, config_hash, row):
    path = run_root / "l2/completed_dates" / f"date={day}.json"
    raw = path.read_bytes()
    receipt = json.loads(raw)
    if (receipt.get("status"), receipt.get("date"), receipt.get("revision"), receipt.get("config_hash")) != (
            "complete", day, revision, config_hash):
        raise ValueError("saved L2 date identity mismatch: " + day)
    if receipt.get("candidate_retention_policy") != "none" or receipt.get("archive_retained") is not False:
        raise ValueError("saved L2 retention mismatch: " + day)
    if hashlib.sha256(raw).hexdigest() != row["receipt_sha256"]:
        raise ValueError("saved L2 receipt hash mismatch: " + day)
    for name in ("summary", "date_median"):
        if hashlib.sha256(Path(receipt[name + "_path"]).read_bytes()).hexdigest() != receipt[name + "_sha256"]:
            raise ValueError("saved L2 artifact hash mismatch: " + day)
    return receipt


def execute_days(days, call, run_root, revision, runtime, *, resume=False, config_hash=None):
    perf_path = run_root / "performance/l2_stage.json"
    performance = json.loads(perf_path.read_text()) if perf_path.exists() else {"revision": revision, "runtime": runtime, "days": []}
    if performance["revision"] != revision or performance["runtime"] != runtime:
        raise ValueError("L2 revision or runtime drift")
    saved = {row["date"]: row for row in performance["days"]}
    if len(saved) != len(performance["days"]):
        raise ValueError("duplicated saved L2 timing dates")
    if resume:
        if not config_hash:
            raise ValueError("resume requires the frozen L2 configuration identity")
        for day, row in saved.items():
            validate_saved_day(run_root, day, revision, config_hash, row)
        atomic_json(run_root / "performance/l2-resume-validation.json", {
            "revision": revision, "config_hash": config_hash,
            "validated_dates": sorted(saved), "validated_date_count": len(saved),
            "timing_records_preserved": True,
            "validated_at": datetime.now(timezone.utc).isoformat()})
    for day in days:
        if resume and day in saved:
            continue
        started = datetime.now(timezone.utc).isoformat()
        before = time.perf_counter()
        code = call(day)
        if code not in [None, 0]:
            raise RuntimeError(f"L2 failed for {day}: {code}")
        receipt_path = run_root / "l2/completed_dates" / f"date={day}.json"
        receipt = json.loads(receipt_path.read_text())
        if receipt.get("status") != "complete" or receipt.get("revision") != revision:
            raise ValueError("invalid completed-date receipt")
        progress = json.loads((run_root / "l2/progress.json").read_text())
        performance["days"] = [row for row in performance["days"] if row["date"] != day]
        performance["days"].append({"date": day, "started_at": started,
            "finished_at": datetime.now(timezone.utc).isoformat(), "business_call_wall_seconds": time.perf_counter() - before,
            "runner_wall_seconds": progress["end_to_end_wall_seconds"], "stage_wall_seconds": progress["stage_wall_seconds"],
            "stage_cpu_seconds": progress["stage_cpu_seconds"], "workload": progress["workload"],
            "receipt_sha256": hashlib.sha256(receipt_path.read_bytes()).hexdigest()})
        atomic_json(perf_path, performance)
        complete = sorted(row["date"] for row in performance["days"])
        atomic_json(run_root / "progress.json", {"stage": "l2", "completed_date_count": len(complete),
                    "completed_dates": complete, "updated_at": datetime.now(timezone.utc).isoformat()})
        print(json.dumps({"date": day, "completed_dates": len(complete), "seconds": performance["days"][-1]["business_call_wall_seconds"]}), flush=True)
    return performance


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--run-root", type=Path, required=True)
    p.add_argument("--scratch-root", type=Path, required=True)
    p.add_argument("--reference-root", type=Path, required=True)
    p.add_argument("--revision", required=True)
    p.add_argument("--checkout-revision")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--phase", choices=["normal", "extreme", "remaining"], required=True)
    p.add_argument("--parser-threads", type=int, default=8)
    args = p.parse_args()
    execution = require_execution_checkout(ROOT, args.revision, args.checkout_revision)
    revision = args.revision
    manifest = json.loads((args.run_root / "run_manifest.json").read_text())
    if manifest["revision"] != revision:
        raise ValueError("run manifest revision mismatch")
    gate_path = args.run_root / "performance/timing_gate.json"
    gate = json.loads(gate_path.read_text()) if gate_path.exists() else None
    if gate and gate.get("revision") != revision:
        raise ValueError("timing gate revision mismatch")
    selected = manifest["selected_dates"]
    date_file = ROOT / manifest.get("dates_path", "因子/algobench/configs/open5m_calibration_dates_l1_regime_2024_2026q2_v1.txt")
    if hashlib.sha256(date_file.read_bytes()).hexdigest() != manifest["date_sha256"]:
        raise ValueError("frozen selected-date hash mismatch")
    if selected != date_file.read_text(encoding="utf-8").splitlines() or len(selected) != manifest.get("date_count", 200):
        raise ValueError("selected-date manifest mismatch")
    if selected != sorted(set(selected)):
        raise ValueError("selected dates must be ascending and unique")
    frozen = json.loads((ROOT / "reports/2026-08/2026-08-31-旧因子时间尺度定标证据.json").read_text(encoding="utf-8"))
    if not set(selected).issubset({row["date"] for row in frozen["daily_values"]}):
        raise ValueError("selected dates are outside the frozen 601-day period")
    days = phase_dates(args.phase, selected, gate)
    runtime = {"extract_workers": int(os.environ.get("SIRUI_EXTRACT_WORKERS", "2")),
               "compute_workers": int(os.environ.get("SIRUI_COMPUTE_WORKERS", "16")),
               "compute_queue_depth": int(os.environ.get("SIRUI_COMPUTE_QUEUE_DEPTH", "32")),
               "parser_threads": args.parser_threads,
               "materialized_day_limit": int(os.environ.get("SIRUI_MATERIALIZED_DAY_LIMIT", "2")),
               "candidate_retention": "none", "python_pycache_prefix": os.environ.get("PYTHONPYCACHEPREFIX")}
    if gate and gate.get("runtime") != runtime:
        raise ValueError("timing gate runtime mismatch")
    path = ROOT / "scripts/run_open5m_kernel_calibration_szse_history.py"
    spec = importlib.util.spec_from_file_location("precheck_l2_engine", path)
    engine = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = engine
    spec.loader.exec_module(engine)
    def call(day):
        return engine.main(["--config", str(ROOT / "因子/algobench/configs/formal_kernel_calibration_open5m_2024_2026q2_v1.yaml"),
            "--start-date", day, "--end-date", day, "--output-root", str(args.run_root / "l2"),
            "--scratch-root", str(args.scratch_root / "l2"), "--reference-root", str(args.reference_root),
            "--revision", revision, "--candidate-retention", "none", "--parser-threads", str(args.parser_threads),
            "--extract-workers", str(runtime["extract_workers"]), "--compute-workers", str(runtime["compute_workers"]),
            "--compute-queue-depth", str(runtime["compute_queue_depth"]), "--materialized-day-limit", str(runtime["materialized_day_limit"])])
    args.run_root.joinpath("performance").mkdir(exist_ok=True)
    atomic_json(args.run_root / "performance/l2-execution-identity.json", execution)
    execute_days(days, call, args.run_root, revision, runtime, resume=args.resume,
                 config_hash=manifest.get("l2_config_hash"))


if __name__ == "__main__":
    main()
