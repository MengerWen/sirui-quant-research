#!/usr/bin/env python3
"""Coordinate a verified wangly-to-wenjie transfer over internal pinned HTTPS."""

from __future__ import annotations

import argparse
import json
from pathlib import PurePosixPath
import queue
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
from typing import IO, Sequence


SOURCE_ALIAS = "sirui-server-wangly"
TARGET_ALIAS = "sirui-server-wenjie"
SOURCE_ROOT = PurePosixPath("/home/wangly/hdd-store/outputs/sirui/published")
TARGET_ROOT = PurePosixPath("/home/wenjie/hdd-store/outputs/sirui/imported/wangly")
SOURCE_SCRIPTS = PurePosixPath("/home/wangly/lib/sirui-result-transfer/current/scripts")
TARGET_CONTRACT = PurePosixPath(
    "/home/wenjie/src/sirui-quant-research/scripts/result_transfer_contract.py"
)
PIN_PATTERN = re.compile(r"^sha256//[A-Za-z0-9+/]{43}=$")


class TransferError(RuntimeError):
    """Raised when no verified target copy can be established."""


def _validate_relative_run(raw_value: str) -> PurePosixPath:
    if (
        not raw_value
        or "\\" in raw_value
        or any(ord(character) < 32 or ord(character) == 127 for character in raw_value)
    ):
        raise TransferError(f"invalid relative run: {raw_value!r}")
    path = PurePosixPath(raw_value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise TransferError(f"unsafe relative run: {raw_value!r}")
    if path.as_posix() != raw_value or raw_value.endswith("/"):
        raise TransferError(f"non-canonical relative run: {raw_value!r}")
    return path


def _ssh_base(alias: str) -> list[str]:
    executable = shutil.which("ssh")
    if executable is None:
        raise TransferError("OpenSSH client 'ssh' was not found")
    return [executable, "-o", "BatchMode=yes", "-o", "RequestTTY=no", alias]


def _remote_command(arguments: Sequence[str]) -> str:
    return " ".join(shlex.quote(argument) for argument in arguments)


def _run_remote(alias: str, arguments: Sequence[str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [*_ssh_base(alias), _remote_command(arguments)],
        check=False,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "no remote error text").strip()
        raise TransferError(f"remote command failed on {alias}: {detail}")
    return result


def _verification_arguments(
    contract: PurePosixPath,
    run_root: PurePosixPath,
    run_id: str,
    expected_revision: str | None,
    *,
    write_marker: bool,
) -> list[str]:
    arguments = [
        "python3", str(contract), "verify", "--run-root", str(run_root),
        "--expected-producer", "wangly", "--expected-host", "dataserver-2",
        "--expected-run-id", run_id,
    ]
    if expected_revision:
        arguments.extend(["--expected-revision", expected_revision])
    if write_marker:
        arguments.append("--write-marker")
    return arguments


def _target_state(target: PurePosixPath) -> str:
    command = (
        f"if test -f {shlex.quote(str(target / '_IMPORT_VERIFIED'))}; then "
        "printf verified; "
        f"elif test -e {shlex.quote(str(target))}; then printf partial; "
        "else printf absent; fi"
    )
    result = subprocess.run(
        [*_ssh_base(TARGET_ALIAS), command],
        check=False,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )
    if result.returncode != 0 or result.stdout not in {"verified", "partial", "absent"}:
        raise TransferError(
            "could not determine target state: "
            + (result.stderr or result.stdout or "no remote error text").strip()
        )
    return result.stdout


def _readline_with_timeout(stream: IO[str], timeout: float) -> str:
    result: queue.Queue[str] = queue.Queue(maxsize=1)
    thread = threading.Thread(target=lambda: result.put(stream.readline()), daemon=True)
    thread.start()
    try:
        return result.get(timeout=timeout)
    except queue.Empty as exc:
        raise TransferError("timed out waiting for the internal HTTPS server") from exc


def _start_server(source: PurePosixPath, token: str) -> tuple[subprocess.Popen[str], dict[str, object]]:
    command = _remote_command(
        [str(SOURCE_SCRIPTS / "start_wangly_result_server.sh"), str(source), token]
    )
    process = subprocess.Popen(
        [*_ssh_base(SOURCE_ALIAS), command],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert process.stdout is not None
    line = _readline_with_timeout(process.stdout, 30)
    try:
        ready = json.loads(line)
    except json.JSONDecodeError as exc:
        process.kill()
        assert process.stderr is not None
        detail = process.stderr.read().strip()
        raise TransferError(f"invalid HTTPS readiness response: {line!r}; {detail}") from exc
    port = ready.get("port")
    pin = ready.get("spki_pin")
    if ready.get("status") != "ready" or not isinstance(port, int) or not 0 < port < 65536:
        process.kill()
        raise TransferError(f"invalid HTTPS readiness response: {ready!r}")
    if not isinstance(pin, str) or PIN_PATTERN.fullmatch(pin) is None:
        process.kill()
        raise TransferError("internal HTTPS server returned an invalid public-key pin")
    return process, ready


def _download_to_target(
    target: PurePosixPath,
    *,
    port: int,
    pin: str,
    token: str,
) -> float:
    url = f"https://192.168.209.22:{port}/result.tar"
    command = (
        "set -euo pipefail; "
        f"mkdir -p -- {shlex.quote(str(target))}; "
        "curl --fail --silent --show-error --connect-timeout 10 --max-time 86400 "
        "--insecure "
        "--proto '=https' --tlsv1.2 "
        f"--pinnedpubkey {shlex.quote(pin)} "
        f"--header {shlex.quote('Authorization: Bearer ' + token)} "
        f"{shlex.quote(url)} | "
        f"tar -xf - --no-same-owner --no-same-permissions -C {shlex.quote(str(target))}"
    )
    started = time.monotonic()
    result = subprocess.run(
        [*_ssh_base(TARGET_ALIAS), command],
        check=False,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )
    elapsed = time.monotonic() - started
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "no remote error text").strip()
        raise TransferError(f"internal HTTPS download failed: {detail}")
    return elapsed


def transfer(
    relative_run: str,
    *,
    expected_revision: str | None = None,
    restart_partial: bool = False,
) -> dict[str, object]:
    relative = _validate_relative_run(relative_run)
    source = SOURCE_ROOT / relative
    target = TARGET_ROOT / relative
    run_id = relative.name
    source_contract = SOURCE_SCRIPTS / "result_transfer_contract.py"

    source_result = json.loads(
        _run_remote(
            SOURCE_ALIAS,
            _verification_arguments(
                source_contract, source, run_id, expected_revision, write_marker=False
            ),
        ).stdout
    )
    state = _target_state(target)
    if state == "verified":
        target_result = json.loads(
            _run_remote(
                TARGET_ALIAS,
                _verification_arguments(
                    TARGET_CONTRACT, target, run_id, expected_revision, write_marker=False
                ),
            ).stdout
        )
        return {
            "status": "already_verified", "relative_run": relative.as_posix(),
            "source": source_result, "target": target_result,
        }
    if state == "partial":
        if not restart_partial:
            raise TransferError(
                "an unverified target directory already exists; inspect it or rerun with "
                "--restart-partial to replace only this exact import directory"
            )
        _run_remote(TARGET_ALIAS, ["rm", "-rf", "--", str(target)])

    token = secrets.token_urlsafe(32)
    server_process, ready = _start_server(source, token)
    try:
        transfer_seconds = _download_to_target(
            target,
            port=int(ready["port"]),
            pin=str(ready["spki_pin"]),
            token=token,
        )
        try:
            server_stdout, server_stderr = server_process.communicate(timeout=30)
        except subprocess.TimeoutExpired as exc:
            server_process.kill()
            raise TransferError("internal HTTPS server did not exit after transfer") from exc
        if server_process.returncode != 0:
            raise TransferError(
                "internal HTTPS server failed: " + (server_stderr or server_stdout).strip()
            )
        server_result = json.loads(server_stdout.strip())
    except BaseException:
        server_process.kill()
        raise

    target_result = json.loads(
        _run_remote(
            TARGET_ALIAS,
            _verification_arguments(
                TARGET_CONTRACT, target, run_id, expected_revision, write_marker=True
            ),
        ).stdout
    )
    stream_bytes = int(server_result["stream_bytes"])
    return {
        "status": "transferred_and_verified",
        "relative_run": relative.as_posix(),
        "source": source_result,
        "stream": {
            **server_result,
            "end_to_end_transfer_seconds": round(transfer_seconds, 6),
            "end_to_end_mib_per_second": round(
                stream_bytes / (1024 * 1024) / transfer_seconds, 3
            ),
        },
        "target": target_result,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("relative_run")
    parser.add_argument("expected_git_revision", nargs="?")
    parser.add_argument(
        "--restart-partial", action="store_true",
        help="remove and retransmit only the exact unverified target directory",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = transfer(
            args.relative_run,
            expected_revision=args.expected_git_revision,
            restart_partial=args.restart_partial,
        )
    except (TransferError, json.JSONDecodeError, KeyError, ValueError) as exc:
        print(f"result transfer failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
