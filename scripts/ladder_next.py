#!/usr/bin/env python3
"""Advance one workload's bounded worker ladder from a guard manifest."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from typing import Any, Sequence


GIB = 1024**3
WORKERS = {
    1: (1, 1),
    2: (1, 2),
    3: (2, 2),
    4: (2, 4),
    5: (4, 8),
}


class StopLadder(ValueError):
    """The manifest is unsafe or cannot be validated."""


def _level(value: str) -> int:
    parsed = int(value)
    if parsed not in WORKERS:
        raise argparse.ArgumentTypeError("level must be in 1..5")
    return parsed


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workload", choices=("panel", "labels"))
    parser.add_argument("--level", type=_level, required=True)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--ladder-log", type=Path)
    parser.add_argument("--print-workers", action="store_true")
    return parser


def _nested(document: dict[str, Any], *keys: str) -> Any:
    value: Any = document
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            raise StopLadder(f"manifest is missing {'.'.join(keys)}")
        value = value[key]
    return value


def _number(document: dict[str, Any], *keys: str) -> int:
    value = _nested(document, *keys)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StopLadder(f"manifest field {'.'.join(keys)} is not numeric")
    return int(value)


def _load_manifest(path: Path) -> tuple[dict[str, Any], str]:
    try:
        payload = path.read_bytes()
        document = json.loads(payload)
    except (OSError, json.JSONDecodeError) as exc:
        raise StopLadder(f"cannot read guard manifest: {path}") from exc
    if not isinstance(document, dict):
        raise StopLadder("guard manifest must contain a JSON object")
    return document, hashlib.sha256(payload).hexdigest()


def next_level(document: dict[str, Any], current_level: int) -> tuple[int, int]:
    exit_code = _number(document, "exit_code")
    killed_by_guard = _nested(document, "killed_by_guard")
    if not isinstance(killed_by_guard, bool):
        raise StopLadder("manifest field killed_by_guard is not boolean")
    stop = (
        exit_code != 0
        or killed_by_guard
        or _number(document, "scope", "events_delta", "oom_kill") > 0
        or _number(document, "scope", "events_delta", "max") > 0
        or _number(document, "parent_slice", "events_delta", "high") > 0
        or _number(document, "parent_slice", "events_delta", "oom_kill") > 0
    )
    if stop:
        raise StopLadder("guard manifest reports an unsafe run")
    peak = _number(document, "scope_memory_peak_bytes")
    if peak < 0:
        raise StopLadder("scope_memory_peak_bytes cannot be negative")
    if peak <= 45 * GIB:
        return min(current_level + 1, 5), peak
    if peak <= 80 * GIB:
        return current_level, peak
    return max(current_level - 1, 1), peak


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _append_locked(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    if os.name == "nt":
        import msvcrt

        lock_path = path.with_name(f".{path.name}.lock")
        with lock_path.open("a+b") as lock:
            if lock_path.stat().st_size == 0:
                lock.write(b"\0")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                with path.open("a", encoding="utf-8", newline="\n") as stream:
                    stream.write(line)
                    stream.flush()
                    os.fsync(stream.fileno())
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        return

    import fcntl

    with path.open("a", encoding="utf-8", newline="\n") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.print_workers:
        if args.workload is not None or args.manifest is not None or args.ladder_log is not None:
            parser.error(
                "--print-workers only accepts --level; do not pass workload, manifest, or log"
            )
        print(*WORKERS[args.level])
        return 0
    if args.workload is None or args.manifest is None or args.ladder_log is None:
        parser.error("--workload, --manifest, and --ladder-log are required")

    try:
        document, manifest_sha256 = _load_manifest(args.manifest)
        resolved_level, peak = next_level(document, args.level)
        _append_locked(
            args.ladder_log,
            {
                "utc": _utc_now(),
                "workload": args.workload,
                "prev_level": args.level,
                "next_level": resolved_level,
                "manifest_sha256": manifest_sha256,
                "scope_peak_bytes": peak,
            },
        )
    except StopLadder as exc:
        print("STOP")
        print(f"ladder stopped: {exc}", file=sys.stderr)
        return 1
    print(*WORKERS[resolved_level])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
