#!/usr/bin/env python3
"""Keep a transient systemd scope alive long enough to collect final cgroup data."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time
from typing import Mapping, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lv2_snapshot_workspace/src"))
from sirui_trading_window import active_monotonic


_DEFAULT_QUOTA_THREAD_VARS = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
)


def _child_environ(
    base_env: Mapping[str, str] | None = None,
    *,
    home: Path | None = None,
) -> dict[str, str]:
    """Build child env with soft 16-core thread defaults and optional ptracer preload."""
    env = dict(os.environ if base_env is None else base_env)
    if not sys.platform.startswith("linux"):
        return env
    if env.get("SIRUI_GUARD_THREAD_DEFAULTS", "1") != "0":
        env.setdefault("OMP_WAIT_POLICY", "PASSIVE")
        for var in _DEFAULT_QUOTA_THREAD_VARS:
            env.setdefault(var, "16")
    if env.get("SIRUI_GUARD_PTRACER", "1") == "0":
        return env
    override = env.get("SIRUI_CHRONON_PTRACER_LIB")
    candidate = (
        Path(override)
        if override
        else (Path.home() if home is None else home)
        / ".local/share/chronon-profiler/libchronon_ptracer.so"
    )
    try:
        st = os.lstat(candidate)
    except OSError:
        return env
    if not stat.S_ISREG(st.st_mode):
        return env
    if st.st_uid != os.getuid():
        return env
    if st.st_mode & 0o002:
        return env
    if (st.st_mode & 0o020) and st.st_gid != os.getgid():
        return env
    preload = env.get("LD_PRELOAD", "")
    parts = [p for p in preload.split(":") if p]
    lib_str = str(candidate)
    if lib_str not in parts:
        parts.append(lib_str)
        env["LD_PRELOAD"] = ":".join(parts)
    return env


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
    parser.add_argument("--command-timing-file", type=Path)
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
    command_start = active_monotonic()
    raw_start, start_epoch = time.monotonic(), time.time()
    completed = subprocess.run(
        _oom_preferred_command(command),
        check=False,
        env=_child_environ(),
    )
    raw_end, end_epoch = time.monotonic(), time.time()
    command_end = active_monotonic()
    returncode = _normalise_returncode(completed.returncode)
    if args.command_timing_file:
        _atomic_write(args.command_timing_file, json.dumps(dict(
            schema_version="guard-business-command-timing-v1", command=command, exit_code=returncode,
            start_epoch=start_epoch, end_epoch=end_epoch, raw_wall_seconds=raw_end-raw_start,
            active_wall_seconds=command_end-command_start,
            boundary="before child process creation through command exit; active clock excludes confirmed trading freezes")) + "\n")
    _atomic_write(args.exit_code_file, f"{returncode}\n")

    deadline = active_monotonic() + args.timeout
    while not args.release_file.exists() and active_monotonic() < deadline:
        if args.guard_pid and os.name == "posix" and not Path(f"/proc/{args.guard_pid}").exists():
            break
        time.sleep(0.1)
    return returncode


if __name__ == "__main__":
    raise SystemExit(main())
