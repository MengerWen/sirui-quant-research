#!/usr/bin/env python3
"""Seal the safe calibration boundary before terminating the stopped old shell."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import time
from typing import Sequence


SCHEMA_VERSION = "formal-scope-change-boundary-v1"
REASON = "scope_narrowed_to_intraday_only_without_interrupting_calibration"


def file_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _load_json(path: Path) -> dict[str, object]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"JSON object required: {path}")
    return value


def _proc(pid: int) -> dict[str, object]:
    root = Path("/proc") / str(pid)
    status = (root / "status").read_text(encoding="utf-8")
    values = {
        line.split(":", 1)[0]: line.split(":", 1)[1].strip()
        for line in status.splitlines()
        if ":" in line
    }
    cmdline = (root / "cmdline").read_bytes().replace(b"\0", b" ").decode(
        "utf-8", errors="replace"
    ).strip()
    return {
        "pid": pid,
        "ppid": int(values["PPid"]),
        "state": values["State"],
        "cmdline": cmdline,
    }


def record_boundary(
    *,
    source_output_root: str | Path,
    source_run_id: str,
    source_revision: str,
    orchestrator_pid: int,
    launcher_pid: int,
    calibration_guard_pid: int,
    output_path: str | Path,
) -> dict[str, object]:
    source_root = Path(source_output_root).expanduser().resolve()
    run_dir = source_root / "reports" / "study_runs" / source_run_id
    pointer = (
        run_dir
        / "guards"
        / f"q2_calibration_panel_{source_revision[:8]}.manifest_path"
    )
    manifest_path = Path(pointer.read_text(encoding="utf-8").strip()).resolve()
    guard = _load_json(manifest_path)
    if (
        guard.get("git_revision") != source_revision
        or guard.get("exit_code") != 0
        or guard.get("termination_reason") is not None
        or guard.get("guard_error") not in (None, "")
    ):
        raise ValueError("calibration guard did not finish naturally")
    orchestrator = _proc(orchestrator_pid)
    launcher = _proc(launcher_pid)
    if (
        orchestrator["ppid"] != launcher_pid
        or launcher["ppid"] != 1
        or "scripts/run_2026q2_logic_study.sh"
        not in str(orchestrator["cmdline"])
        or ".launcher.sh" not in str(launcher["cmdline"])
        or not str(orchestrator["state"]).startswith("T")
    ):
        raise ValueError("old orchestration process identity/state mismatch")
    remaining_children: list[int] = []
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            status_lines = (path / "status").read_text(
                encoding="utf-8", errors="ignore"
            ).splitlines()
            ppid = int(
                next(
                    line.split(":", 1)[1]
                    for line in status_lines
                    if line.startswith("PPid:")
                )
            )
        except (FileNotFoundError, StopIteration, ValueError):
            continue
        if ppid == orchestrator_pid:
            remaining_children.append(int(path.name))
    active_children = [
        pid
        for pid in remaining_children
        if not str(_proc(pid)["state"]).startswith("Z")
    ]
    if active_children or set(remaining_children).difference(
        {calibration_guard_pid}
    ):
        raise ValueError(
            "active or unexpected children still attached to orchestrator: "
            f"{remaining_children}"
        )
    if calibration_guard_pid in remaining_children and not str(
        _proc(calibration_guard_pid)["state"]
    ).startswith("Z"):
        raise ValueError("calibration guard child has not exited")
    forbidden_process_tokens = (
        "scripts/run_formal_panel.py",
        "scripts/run_guarded.py",
        "scripts/_guard_sentinel.py",
        "multiprocessing.forkserver",
    )
    remaining_calibration_processes: list[dict[str, object]] = []
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            process = _proc(int(path.name))
        except (FileNotFoundError, KeyError, ValueError):
            continue
        cmdline = str(process["cmdline"])
        if source_run_id in cmdline and any(
            token in cmdline for token in forbidden_process_tokens
        ):
            remaining_calibration_processes.append(process)
    if remaining_calibration_processes:
        raise ValueError(
            "calibration process tree has not fully exited: "
            f"{remaining_calibration_processes}"
        )
    payload = {
        "schema_version": SCHEMA_VERSION,
        "status": "boundary_verified",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "reason": REASON,
        "source_run_id": source_run_id,
        "source_output_root": str(source_root),
        "source_revision": source_revision,
        "calibration_natural_completion": True,
        "calibration_guard": {
            "pointer": str(pointer),
            "pointer_sha256": file_sha256(pointer),
            "manifest": str(manifest_path),
            "manifest_sha256": file_sha256(manifest_path),
        },
        "old_orchestration": {
            "launcher": launcher,
            "orchestrator": orchestrator,
            "calibration_guard_pid": calibration_guard_pid,
            "remaining_children_before_boundary": remaining_children,
            "remaining_active_calibration_children": [],
            "remaining_calibration_processes": [],
            "next_stage_started": False,
        },
        "calibration_execution_scope": "dual_window_already_in_progress",
        "formal_result_scope": "intraday_only",
        "interday_calibration_artifacts": {
            "status": "excluded",
            "reason": "not_selected_by_final_study_scope",
            "deleted": False,
        },
    }
    target = Path(output_path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    os.kill(orchestrator_pid, signal.SIGKILL)
    final_process_state = "absent"
    for _ in range(100):
        process_root = Path("/proc") / str(orchestrator_pid)
        if not process_root.exists():
            break
        try:
            current = _proc(orchestrator_pid)
        except FileNotFoundError:
            break
        if str(current["state"]).startswith("Z"):
            final_process_state = str(current["state"])
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("old stopped orchestrator did not exit")
    payload["status"] = "complete"
    payload["old_orchestration"]["orchestrator_terminated_at_boundary"] = True
    payload["old_orchestration"]["termination_signal"] = "SIGKILL"
    payload["old_orchestration"]["post_signal_state"] = final_process_state
    payload["old_orchestration"]["next_stage_started"] = False
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, target)
    return payload


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-output-root", type=Path, required=True)
    parser.add_argument("--source-run-id", required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--orchestrator-pid", type=int, required=True)
    parser.add_argument("--launcher-pid", type=int, required=True)
    parser.add_argument("--calibration-guard-pid", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    payload = record_boundary(
        source_output_root=args.source_output_root,
        source_run_id=args.source_run_id,
        source_revision=args.source_revision,
        orchestrator_pid=args.orchestrator_pid,
        launcher_pid=args.launcher_pid,
        calibration_guard_pid=args.calibration_guard_pid,
        output_path=args.output,
    )
    print(json.dumps(payload, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
