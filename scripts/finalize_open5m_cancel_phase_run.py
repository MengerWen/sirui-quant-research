#!/usr/bin/env python3
"""Seal completed phase runs after their launcher has exited."""
import argparse
import json
import os
from pathlib import Path
import psutil
from run_open5m_cancel_phase_panel import atomic_json, file_hash
from build_open5m_cancel_phase_result import build_result


def finalize(run_root, *, mode, revision):
    root = Path(run_root).resolve()
    if (root / "RUN_SEAL.json").exists():
        raise FileExistsError("sealed run is immutable")
    pid = int((root / "launcher.pid").read_text())
    if psutil.pid_exists(pid):
        process = psutil.Process(pid)
        if process.status() != psutil.STATUS_ZOMBIE and str(root / "launcher.sh") in process.cmdline():
            raise ValueError("launcher is still running")
    result = build_result(root, mode=mode, revision=revision)
    evaluation_mode = mode in ("h1_evaluation", "full_history_evaluation")
    if evaluation_mode:
        project = "open5m-cancel-phase-2024-2026q2" if mode == "full_history_evaluation" else "open5m-cancel-phase-2026h1"
        if result["status"] != "accepted" or root.parent != Path("/home/wangly/hdd-store/outputs/sirui/published") / project:
            raise ValueError("only accepted published H1 runs may be sealed")
        if mode == "full_history_evaluation":
            completion_pid = int((root / "completion/launcher.pid").read_text())
            if psutil.pid_exists(completion_pid):
                proc = psutil.Process(completion_pid)
                if proc.status() != psutil.STATUS_ZOMBIE and str(root / "completion/launcher.sh") in proc.cmdline():
                    raise ValueError("completion launcher is still running")
        result_name = "CANCEL_PHASE_2024_2026Q2_RESULT.json" if mode == "full_history_evaluation" else "CANCEL_PHASE_2026H1_RESULT.json"
        result["sealed"] = True
        atomic_json(root / result_name, result)
        atomic_json(root / "RUN_SEAL.json", {"schema_version": "cancel-phase-run-seal-v1", "revision": revision,
                    "evaluation_revision": result.get("evaluation_revision"),
                    "result_sha256": file_hash(root / result_name),
                    "status": "sealed", "sync_to_wenjie": "not_requested"})
    evidence = root / "evidence"
    evidence.mkdir(exist_ok=True)
    paths = [p for p in sorted(root.rglob("*")) if p.is_file() and p != evidence / "SHA256SUMS"]
    lines = [f"{file_hash(p)}  {p.relative_to(root).as_posix()}" for p in paths]
    (evidence / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    for line in lines:
        expected, relative = line.split("  ", 1)
        if file_hash(root / relative) != expected:
            raise ValueError("final evidence hash verification failed")
    if evaluation_mode:
        destination = Path("/home/wangly/hdd-store/outputs/sirui/formal-results") / root.name
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists() or destination.is_symlink():
            raise FileExistsError("formal result entry already exists")
        destination.symlink_to(root, target_is_directory=True)
    return evidence / "SHA256SUMS"


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for key in ("run-root", "mode", "revision"):
        p.add_argument("--" + key, required=True)
    a = vars(p.parse_args())
    print(finalize(**a))
