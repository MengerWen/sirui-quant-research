#!/usr/bin/env python3
"""Run and verify an intentional small-quota cgroup OOM under run_guarded."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Sequence
import uuid


REPO_ROOT = Path(__file__).resolve().parents[1]
GUARD = REPO_ROOT / "scripts" / "run_guarded.py"
PID_INVENTORY_ROLES = (
    "workload_parent",
    "memory_worker_0",
    "memory_worker_1",
    "memory_worker_2",
)


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _process_identity(pid: int) -> dict[str, Any]:
    stat = Path("/proc") / str(pid) / "stat"
    start_ticks: str | None = None
    try:
        fields = stat.read_text(encoding="utf-8").split()
        start_ticks = fields[21]
    except (OSError, IndexError):
        pass
    return {
        "pid": pid,
        "start_ticks": start_ticks,
    }


def _validate_pid_inventory(
    identities: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    rows = list(identities)
    roles: list[str] = []
    pids: list[int] = []
    for line_number, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            raise RuntimeError(
                f"PID inventory line {line_number} is not a JSON object"
            )
        role = row.get("role")
        if not isinstance(role, str) or not role:
            raise RuntimeError(
                f"PID inventory line {line_number} has no valid role"
            )
        if role in roles:
            raise RuntimeError(f"PID inventory has duplicate role: {role}")
        roles.append(role)

        pid = row.get("pid")
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise RuntimeError(
                f"PID inventory role {role} has no valid PID"
            )
        if pid in pids:
            raise RuntimeError(f"PID inventory has duplicate PID: {pid}")
        pids.append(pid)

        start_ticks = row.get("start_ticks")
        if start_ticks is None or not str(start_ticks).strip():
            raise RuntimeError(
                f"PID inventory role {role} has no start_ticks"
            )

    if (
        len(roles) != len(PID_INVENTORY_ROLES)
        or set(roles) != set(PID_INVENTORY_ROLES)
    ):
        raise RuntimeError(
            "PID inventory roles must be exactly "
            + ", ".join(PID_INVENTORY_ROLES)
        )
    return rows


def _publish_pid_inventory(
    path: Path,
    identities: Sequence[dict[str, Any]],
) -> None:
    rows = _validate_pid_inventory(identities)
    if path.exists():
        raise RuntimeError(f"refusing to overwrite PID inventory: {path}")
    encoded = b"".join(
        (json.dumps(row, sort_keys=True) + "\n").encode("utf-8")
        for row in rows
    )
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    descriptor = os.open(
        temporary,
        os.O_CREAT | os.O_EXCL | os.O_WRONLY,
        0o600,
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = -1
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        if path.exists():
            raise RuntimeError(f"refusing to overwrite PID inventory: {path}")
        os.replace(temporary, path)
    except BaseException:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)
        raise


def _read_pid_inventory(path: Path) -> list[dict[str, Any]]:
    raw = path.read_bytes()
    if b"\x00" in raw:
        raise RuntimeError("PID inventory contains a NUL byte")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RuntimeError("PID inventory is not valid UTF-8") from exc
    if raw and not raw.endswith(b"\n"):
        raise RuntimeError("PID inventory has a partial final line")

    identities: list[dict[str, Any]] = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"PID inventory line {line_number} has malformed JSON"
            ) from exc
        identities.append(row)
    return _validate_pid_inventory(identities)


def _memory_worker(start_gate: Any, worker_index: int) -> None:
    start_gate.wait()
    allocations: list[bytearray] = []
    while True:
        block = bytearray(64 * 1024 * 1024)
        for offset in range(0, len(block), 4096):
            block[offset] = 1
        allocations.append(block)
        print(
            f"oom-worker index={worker_index} "
            f"allocated_mib={len(allocations) * 64}",
            flush=True,
        )
        time.sleep(0.02)


def _workload(pid_file: Path) -> int:
    context = multiprocessing.get_context("forkserver")
    start_gate = context.Event()
    workers = [
        context.Process(
            target=_memory_worker,
            args=(start_gate, index),
            name=f"guard-oom-worker-{index}",
        )
        for index in range(3)
    ]
    started_workers = []
    try:
        for worker in workers:
            worker.start()
            started_workers.append(worker)
        identities = [
            {
                "role": "workload_parent",
                **_process_identity(os.getpid()),
            },
            *[
                {
                    "role": f"memory_worker_{index}",
                    **_process_identity(int(worker.pid)),
                }
                for index, worker in enumerate(workers)
            ],
        ]
        _publish_pid_inventory(pid_file, identities)
        start_gate.set()
    except BaseException:
        for worker in started_workers:
            worker.terminate()
        for worker in started_workers:
            worker.join()
        raise
    for worker in workers:
        worker.join()
    return 125


def _same_process_exists(identity: dict[str, Any]) -> bool:
    pid = int(identity["pid"])
    stat = Path("/proc") / str(pid) / "stat"
    if not stat.is_file():
        return False
    expected = identity.get("start_ticks")
    if expected is None:
        return True
    try:
        actual = stat.read_text(encoding="utf-8").split()[21]
    except (OSError, IndexError):
        return False
    return str(actual) == str(expected)


def _wait_identities_gone(
    identities: Sequence[dict[str, Any]],
    timeout: float,
) -> list[dict[str, Any]]:
    deadline = time.monotonic() + timeout
    remaining = [
        identity for identity in identities if _same_process_exists(identity)
    ]
    while remaining and time.monotonic() < deadline:
        time.sleep(0.1)
        remaining = [
            identity for identity in remaining if _same_process_exists(identity)
        ]
    return remaining


def _cleanup_named_scopes(name: str) -> None:
    completed = subprocess.run(
        [
            "systemctl",
            "--user",
            "list-units",
            "--type=scope",
            "--all",
            "--no-legend",
            "--plain",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        check=False,
    )
    for line in completed.stdout.splitlines():
        unit = line.split(maxsplit=1)[0] if line.strip() else ""
        if unit.startswith(f"guard-{name}-") and unit.endswith(".scope"):
            subprocess.run(
                ["systemctl", "--user", "stop", unit],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def _run_test(args: argparse.Namespace) -> int:
    if os.name != "posix" or not Path("/sys/fs/cgroup/cgroup.controllers").is_file():
        raise RuntimeError("Linux cgroup v2 is required")
    if subprocess.run(
        ["systemctl", "--user", "show-environment"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    ).returncode:
        raise RuntimeError("a working systemd user manager is required")

    evidence = args.evidence_dir.expanduser().resolve()
    if evidence.exists():
        raise RuntimeError(f"refusing to reuse evidence directory: {evidence}")
    evidence.mkdir(parents=True)
    output_root = evidence / "output"
    scratch_root = evidence / "scratch"
    output_root.mkdir()
    scratch_root.mkdir()
    pid_file = evidence / "workload_pids.jsonl"
    manifest_pointer = evidence / "guard.manifest_path"
    guard_log = evidence / "guard.log"
    name = f"step7a-oom-it-{uuid.uuid4().hex[:8]}"
    command = [
        sys.executable,
        str(GUARD),
        "--name",
        name,
        "--memory-max",
        args.memory_max,
        "--manifest-pointer", "--manifest-out",
        str(manifest_pointer),
        "--log",
        str(guard_log),
        "--poll-interval",
        "0.05",
        "--watchdog-timeout",
        "60",
        "--watchdog-check-interval",
        "1",
        "--",
        sys.executable,
        "-u",
        str(Path(__file__).resolve()),
        "--workload",
        "--pid-file",
        str(pid_file),
    ]
    environment = os.environ.copy()
    environment.update(
        {
            "SIRUI_REPO_ROOT": str(REPO_ROOT),
            "SIRUI_OUTPUT_ROOT": str(output_root),
            "SIRUI_SCRATCH_ROOT": str(scratch_root),
        }
    )
    started = time.monotonic()
    try:
        completed = subprocess.run(
            command,
            env=environment,
            timeout=args.timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        _cleanup_named_scopes(name)
        raise RuntimeError(
            f"guard did not return within {args.timeout:.1f}s"
        )
    elapsed = time.monotonic() - started

    _require(completed.returncode == 4, f"guard rc={completed.returncode}, expected 4")
    _require(manifest_pointer.is_file(), "guard manifest pointer was not published")
    manifest_path = Path(
        manifest_pointer.read_text(encoding="utf-8").strip()
    )
    _require(manifest_path.is_file(), f"guard manifest missing: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    scope_delta = manifest["scope"]["events_delta"]
    _require(manifest["exit_code"] == 137, "OOM workload exit_code must be 137")
    _require(
        manifest["sentinel_exit_code"] in (None, 137),
        "sentinel exit code must be absent or 137 after OOM",
    )
    _require(manifest["killed_by_guard"] is False, "kernel OOM is not guard kill")
    _require(
        manifest["termination_reason"] == "cgroup_oom",
        "termination_reason must be cgroup_oom",
    )
    _require(
        manifest["scope"]["events_source"] == "memory.events",
        "scope event source mismatch",
    )
    _require(int(scope_delta.get("oom", 0)) > 0, "scope oom did not increase")
    _require(
        int(scope_delta.get("oom_kill", 0)) > 0,
        "scope oom_kill did not increase",
    )
    _require(
        manifest["scope_cleanup_by_guard"] is True,
        "guard did not record scope cleanup",
    )
    _require(
        manifest["scope_empty_after_cleanup"] is True,
        "scope was not empty after cleanup",
    )
    _require(bool(manifest["scope_unit"]), "scope unit was not recorded")
    _require(elapsed <= args.timeout, "guard exceeded integration timeout")

    identities = _read_pid_inventory(pid_file)
    remaining = _wait_identities_gone(identities, timeout=10.0)
    _require(not remaining, f"recorded workload processes survived: {remaining}")

    result = {
        "passed": True,
        "utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "memory_max": args.memory_max,
        "guard_returncode": completed.returncode,
        "elapsed_seconds": elapsed,
        "manifest_path": str(manifest_path),
        "manifest_sha256": _sha256(manifest_path),
        "scope_unit": manifest["scope_unit"],
        "scope_events_delta": scope_delta,
        "scope_empty_after_cleanup": manifest["scope_empty_after_cleanup"],
        "recorded_processes": identities,
        "remaining_processes": remaining,
    }
    result_path = evidence / "integration_result.json"
    _atomic_json(result_path, result)
    print(
        "GUARD_OOM_INTEGRATION=PASS "
        f"manifest={manifest_path} result={result_path}",
        flush=True,
    )
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workload", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--pid-file", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--memory-max",
        default="512M",
        help="small integration-test cgroup limit (default: 512M)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="maximum seconds for automatic guard return",
    )
    parser.add_argument(
        "--evidence-dir",
        type=Path,
        help="new non-existing directory for immutable test evidence",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.workload:
        if args.pid_file is None:
            raise RuntimeError("--pid-file is required with --workload")
        return _workload(args.pid_file)
    if args.evidence_dir is None:
        raise RuntimeError("--evidence-dir is required")
    return _run_test(args)


if __name__ == "__main__":
    raise SystemExit(main())
