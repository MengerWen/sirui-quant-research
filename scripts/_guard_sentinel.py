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
    parser.add_argument("--release-file", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = list(args.command)
    if command and command[0] == "--":
        command.pop(0)
    if not command:
        parser.error("a command is required after --")
    if args.timeout < 0:
        parser.error("--timeout must be non-negative")

    completed = subprocess.run(command, check=False)
    returncode = _normalise_returncode(completed.returncode)
    _atomic_write(args.exit_code_file, f"{returncode}\n")

    deadline = time.monotonic() + args.timeout
    while not args.release_file.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    return returncode


if __name__ == "__main__":
    raise SystemExit(main())
