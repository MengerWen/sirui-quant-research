#!/usr/bin/env python3
"""Keep a transient systemd scope alive long enough to collect final cgroup data."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lv2_snapshot_workspace/src"))
from sirui_trading_window import active_monotonic


def _oom_preferred_command(command: list[str]) -> list[str]:
    if os.name != "posix":
        return command
    return [
        "/bin/sh",
        "-c",
        'printf 1000 > /proc/self/oom_score_adj || exit 125; exec "$@"',
        "sirui-guarded-child",
        *command,
    ]


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _normalise_returncode(returncode: int) -> int:
    return 128 + abs(returncode) if returncode < 0 else returncode


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exit-code-file", type=Path, required=True)
    parser.add_argument("--ready-file", type=Path, required=True)
    parser.add_argument("--start-file", type=Path, required=True)
    parser.add_argument("--release-file", type=Path, required=True)
    parser.add_argument("--start-timeout", type=float, default=30.0)
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--guard-pid", type=int)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = list(args.command)
    if command and command[0] == "--":
        command.pop(0)
    if not command:
        parser.error("a command is required after --")
    if args.start_timeout < 0 or args.timeout < 0:
        parser.error("timeouts must be non-negative")

    _atomic_write(args.ready_file, "")
    start_deadline = active_monotonic() + args.start_timeout
    while not args.start_file.exists() and active_monotonic() < start_deadline:
        time.sleep(0.01)
    if not args.start_file.exists():
        _atomic_write(args.exit_code_file, "125\n")
        return 125
    completed = subprocess.run(_oom_preferred_command(command), check=False)
    returncode = _normalise_returncode(completed.returncode)
    _atomic_write(args.exit_code_file, f"{returncode}\n")

    deadline = active_monotonic() + args.timeout
    while not args.release_file.exists() and active_monotonic() < deadline:
        if args.guard_pid and os.name == "posix" and not Path(f"/proc/{args.guard_pid}").exists():
            break
        time.sleep(0.1)
    return returncode


if __name__ == "__main__":
    raise SystemExit(main())
