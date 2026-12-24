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
from typing import IO, Sequence, NamedTuple


SOURCE_ALIAS = "sirui-server-wangly"
TARGET_ALIAS = "sirui-server-wenjie"
SOURCE_ROOT = PurePosixPath("/home/wangly/hdd-store/outputs/sirui/published")
TARGET_ROOT = PurePosixPath("/home/wenjie/hdd-store/outputs/sirui/imported/wangly")
SOURCE_SCRIPTS = PurePosixPath("/home/wangly/lib/sirui-result-transfer/current/scripts")
TARGET_CONTRACT = PurePosixPath(
    "/home/wenjie/src/sirui-quant-research/scripts/result_transfer_contract.py"
)
PIN_PATTERN = re.compile(r"^sha256//[A-Za-z0-9+/]{43}=$")
LOW_PRIORITY = ["nice", "-n", "19", "ionice", "-c3"]


class TransferError(RuntimeError):
    """Raised when no verified target copy can be established."""


class TransferRoute(NamedTuple):
    direction: str
    producer: str
    source_alias: str
    target_alias: str
    source_root: PurePosixPath
    target_root: PurePosixPath
    source_scripts: PurePosixPath
    target_contract: PurePosixPath
    source_ip: str
    producer_host: str


def _validate_source_root(raw_value: str) -> PurePosixPath:
    if (
        not raw_value
        or "\\" in raw_value
        or any(ord(character) < 32 or ord(character) == 127 for character in raw_value)
    ):
        raise TransferError(f"invalid source root: {raw_value!r}")
    stripped = raw_value.rstrip("/")
    if not stripped:
        raise TransferError(f"unsafe source root: {raw_value!r}")
    path = PurePosixPath(stripped)
    if (
        not path.is_absolute()
        or len(path.parts) < 2
        or any(part in {"", ".", ".."} for part in path.parts[1:])
    ):
        raise TransferError(f"unsafe source root: {raw_value!r}")
    if path.as_posix() != stripped:
        raise TransferError(f"non-canonical source root: {raw_value!r}")
    return path


def transfer_route(
    direction: str = "wangly-to-wenjie",
    *,
    producer_host: str | None = None,
    source_root: str | PurePosixPath | None = None,
) -> TransferRoute:
    custom_source = _validate_source_root(str(source_root)) if source_root is not None else None
    if direction == "wangly-to-wenjie":
        return TransferRoute(
            direction,
            "wangly",
            SOURCE_ALIAS,
            TARGET_ALIAS,
            custom_source if custom_source is not None else SOURCE_ROOT,
            TARGET_ROOT,
            SOURCE_SCRIPTS,
            TARGET_CONTRACT,
            "192.168.209.22",
            producer_host or "dataserver-2",
        )
    if direction != "wenjie-to-wangly":
        raise TransferError("unknown transfer direction")
    if not producer_host or any(c.isspace() for c in producer_host):
        raise TransferError("reverse transfer requires the actual source hostname")
    default_reverse_source = PurePosixPath("/home/wenjie/hdd-store/outputs/sirui/published")
    return TransferRoute(
        direction,
        "wenjie",
        "sirui-server-wenjie",
        "sirui-server-wangly",
        custom_source if custom_source is not None else default_reverse_source,
        PurePosixPath("/home/wangly/hdd-store/outputs/sirui/imported/wenjie"),
        PurePosixPath("/home/wenjie/lib/sirui-result-transfer/current/scripts"),
        PurePosixPath("/home/wangly/lib/sirui-result-transfer/current/scripts/result_transfer_contract.py"),
        "192.168.209.21",
        producer_host,
    )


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
    route: TransferRoute | None = None,
) -> list[str]:
    route = route or transfer_route()
    arguments = [
        *LOW_PRIORITY, "python3", str(contract), "verify", "--run-root", str(run_root),
        "--expected-producer", route.producer, "--expected-host", route.producer_host,
        "--expected-run-id", run_id,
    ]
    if expected_revision:
        arguments.extend(["--expected-revision", expected_revision])
    if write_marker:
        arguments.append("--write-marker")
    return arguments


def _target_state(target: PurePosixPath, *, route: TransferRoute | None = None) -> str:
    route = route or transfer_route()
    command = (
        f"if test -f {shlex.quote(str(target / '_IMPORT_VERIFIED'))}; then "
        "printf verified; "
        f"elif test -e {shlex.quote(str(target))}; then printf partial; "
        "else printf absent; fi"
    )
    result = subprocess.run(
        [*_ssh_base(route.target_alias), command],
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


def _assert_matching_contracts(source: dict, target: dict) -> None:
    for key in ("manifest_sha256", "file_count", "directory_count", "total_bytes", "run_id",
                "producer", "producer_host", "git_revision"):
        if key not in source or source[key] != target.get(key):
            raise TransferError(f"source and target contract differ: {key}")


def _start_server(source: PurePosixPath, token: str, *, route: TransferRoute | None = None) -> tuple[subprocess.Popen[str], dict[str, object]]:
    route = route or transfer_route()
    command = _remote_command(
        [*LOW_PRIORITY, "bash", str(route.source_scripts / "start_wangly_result_server.sh"), str(source),
         "--direction", route.direction]
    )
    process = subprocess.Popen(
        [*_ssh_base(route.source_alias), command],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert process.stdout is not None and process.stdin is not None
    try:
        process.stdin.write(token + "\n")
        process.stdin.close()
        process.stdin = None  # communicate() must not flush an already closed stream.
        line = _readline_with_timeout(process.stdout, 30)
    except BaseException:
        process.kill()
        raise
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
    route: TransferRoute | None = None,
) -> float:
    route = route or transfer_route()
    if re.fullmatch(r"[A-Za-z0-9_-]+", token) is None:
        raise TransferError("invalid bearer token format")
    url = f"https://{route.source_ip}:{port}/result.tar"
    command = (
        "set -euo pipefail; "
        f"mkdir -p -- {shlex.quote(str(target))}; "
        "curl --disable --fail --silent --show-error --connect-timeout 10 --max-time 86400 "
        "--insecure "
        "--proto '=https' --tlsv1.2 "
        f"--pinnedpubkey {shlex.quote(pin)} "
        "--config - "
        f"{shlex.quote(url)} | "
        f"tar -xf - --no-same-owner --no-same-permissions -C {shlex.quote(str(target))}"
    )
    command = _remote_command([*LOW_PRIORITY, "bash", "-c", command])
    started = time.monotonic()
    result = subprocess.run(
        [*_ssh_base(route.target_alias), command],
        input=f'header = "Authorization: Bearer {token}"\n',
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
    direction: str = "wangly-to-wenjie",
    producer_host: str | None = None,
    source_root: str | PurePosixPath | None = None,
) -> dict[str, object]:
    if direction == "wenjie-to-wangly" and producer_host is None:
        producer_host = _run_remote("sirui-server-wenjie", ["hostname"]).stdout.strip()
    route = transfer_route(direction, producer_host=producer_host, source_root=source_root)
    relative = _validate_relative_run(relative_run)
    source = route.source_root / relative
    target = route.target_root / relative
    run_id = relative.name
    source_contract = route.source_scripts / "result_transfer_contract.py"

    source_result = json.loads(
        _run_remote(
            route.source_alias,
            _verification_arguments(
                source_contract, source, run_id, expected_revision, write_marker=False, route=route
            ),
        ).stdout
    )
    state = _target_state(target, route=route)
    if state == "verified":
        target_result = json.loads(
            _run_remote(
                route.target_alias,
                _verification_arguments(
                    route.target_contract, target, run_id, expected_revision, write_marker=False, route=route
                ),
            ).stdout
        )
        _assert_matching_contracts(source_result, target_result)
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
        _run_remote(route.target_alias, ["rm", "-rf", "--", str(target)])

    token = secrets.token_urlsafe(32)
    server_process, ready = _start_server(source, token, route=route)
    try:
        transfer_seconds = _download_to_target(
            target,
            port=int(ready["port"]),
            pin=str(ready["spki_pin"]),
            token=token,
            route=route,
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
            route.target_alias,
            _verification_arguments(
                route.target_contract, target, run_id, expected_revision, write_marker=True, route=route
            ),
        ).stdout
    )
    _assert_matching_contracts(source_result, target_result)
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
    parser.add_argument("--direction", choices=("wangly-to-wenjie", "wenjie-to-wangly"), default="wangly-to-wenjie")
    parser.add_argument("--producer-host")
    parser.add_argument(
        "--source-root",
        default=None,
        help="optional absolute POSIX source root override (defaults to the route's published root)",
    )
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
            direction=args.direction,
            producer_host=args.producer_host,
            source_root=args.source_root,
        )
    except (TransferError, json.JSONDecodeError, KeyError, ValueError) as exc:
        print(f"result transfer failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
