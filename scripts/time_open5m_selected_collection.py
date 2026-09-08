#!/usr/bin/env python3
"""Measure a fresh selected-date collection process from spawn through exit."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time


def live_group_members(group: int) -> list[int]:
    members = []
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = path.read_text().rsplit(")", 1)[1].split()
            if int(fields[2]) == group and fields[0] != "Z":
                members.append(int(path.parent.name))
        except (OSError, ValueError, IndexError):
            continue
    return sorted(members)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--collection-only-date" not in argv:
        raise ValueError("timing entry requires --collection-only-date")
    root = Path(argv[argv.index("--output-root") + 1]).resolve()
    timing_path = root / "business_timing.json"
    if timing_path.exists():
        raise FileExistsError(timing_path)
    command = [sys.executable, str(Path(__file__).with_name("run_open5m_selected_date_calibration.py")), *argv]
    started = time.monotonic_ns()
    process = subprocess.Popen(command, start_new_session=True)
    code = process.wait()
    remaining = live_group_members(process.pid) if os.name == "posix" else []
    while remaining:
        time.sleep(0.01)
        remaining = live_group_members(process.pid)
    ended = time.monotonic_ns()
    root.mkdir(parents=True, exist_ok=True)
    timing_path.write_text(json.dumps({
        "schema_version": "open5m-selected-collection-timing-v1",
        "business_pid": process.pid, "business_exit_code": code,
        "started_monotonic_ns": started, "ended_monotonic_ns": ended,
        "business_wall_seconds": (ended - started) / 1_000_000_000,
        "live_computation_processes_at_end": remaining,
        "boundary": "before business Popen through business wait and all live process-group children exit",
        "command": command,
    }, indent=2) + "\n", encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
