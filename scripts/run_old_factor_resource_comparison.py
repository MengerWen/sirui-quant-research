#!/usr/bin/env python3
"""顺序运行迁移与审计资源诊断，逐阶段发布证据；不启动清理或生产。"""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.ml.artifacts import atomic_write_json
from algobench.prescreen_runtime import ObjectPublication
from benchmark_old_factor_resources import _publish


def command(args, kind, dates):
    stage = args.work / kind
    return [sys.executable, str(ROOT / "scripts/run_guarded.py"),
            "--name", f"resource-{kind}-{args.work.name[-20:]}", "--memory-max", "100G",
            "--memory-swap-max", "0", "--cpu-quota", "1600%", "--lock-name", "heavy_task",
            "--watchdog-timeout", "600", "--watchdog-cpu-progress",
            "--manifest-out", str(stage / "guard.path"), "--evidence-root", str(stage / "guard-evidence"),
            "--log", str(stage / "guard.log"), "--", sys.executable,
            str(ROOT / "scripts/benchmark_old_factor_resources.py"), "--kind", kind,
            "--run-root", str(args.run_root), "--source-outbox", str(args.source_outbox),
            "--work", str(stage / "trials"), "--destination", str(args.destination / kind),
            "--repeats", str(args.repeats), "--dates", *dates,
            "--object-publication-mount", args.object_publication_mount,
            "--object-publication-prefix", args.object_publication_prefix]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--source-outbox", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--legacy-dates", nargs="+", required=True)
    parser.add_argument("--audit-dates", nargs="+", required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--object-publication-mount", required=True)
    parser.add_argument("--object-publication-prefix", required=True)
    args = parser.parse_args()
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip():
        raise RuntimeError("resource comparison requires a clean deployed checkout")
    args.work.mkdir(parents=True, exist_ok=False)
    publication = ObjectPublication(args.object_publication_mount, args.object_publication_prefix)
    state = {"status": "running", "current_stage": None, "completed": [], "starts_production": False}
    status_path = args.work / "queue.json"
    try:
        for kind, dates in (("legacy", args.legacy_dates), ("audit", args.audit_dates)):
            stage = args.work / kind
            stage.mkdir()
            argv = command(args, kind, dates)
            state.update(current_stage=kind, command=argv)
            atomic_write_json(status_path, state)
            _publish(status_path, args.destination, publication)
            env = os.environ.copy()
            env.update(TMPDIR=str(stage), SIRUI_GUARD_RUNTIME_ROOT=str(stage / "guard-runtime"),
                       PYTHONDONTWRITEBYTECODE="1", GOMAXPROCS="1")
            completed = subprocess.run(argv, cwd=ROOT, env=env)
            for path in (stage / "guard.path", stage / "guard.log"):
                if path.is_file():
                    _publish(path, args.destination / kind / "guard", publication)
            pointer = stage / "guard.path"
            if pointer.exists():
                evidence = Path(pointer.read_text().strip())
                _publish(evidence, args.destination / kind / "guard", publication)
            if completed.returncode:
                raise RuntimeError(f"{kind} comparison failed: exit={completed.returncode}")
            result = json.loads((stage / "trials/status.json").read_text())
            if result["status"] != "diagnostic_comparison_complete":
                raise ValueError("resource comparison did not reach its scientific terminal state")
            state["completed"].append(kind)
        state.update(status="diagnostic_comparison_complete", current_stage=None)
    except Exception as exc:
        state.update(status="failed", error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        atomic_write_json(status_path, state)
        _publish(status_path, args.destination, publication)


if __name__ == "__main__":
    main()
