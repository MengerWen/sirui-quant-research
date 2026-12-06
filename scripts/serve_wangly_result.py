#!/usr/bin/env python3
"""Serve one sealed result exactly once over a pinned internal HTTPS channel."""

from __future__ import annotations

import argparse
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import re
import ssl
import subprocess
import sys
import time
from typing import Sequence


class TransferServer(HTTPServer):
    expected_client: str
    token: str
    run_root: Path
    completed: bool = False
    stream_bytes: int = 0
    stream_seconds: float = 0.0


class ResultHandler(BaseHTTPRequestHandler):
    server: TransferServer
    protocol_version = "HTTP/1.1"

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def _reject(self, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        if self.client_address[0] != self.server.expected_client:
            self._reject(403)
            return
        supplied = self.headers.get("Authorization", "")
        if not hmac.compare_digest(supplied, f"Bearer {self.server.token}"):
            self._reject(401)
            return
        if self.path != "/result.tar" or self.server.completed:
            self._reject(404)
            return

        process = subprocess.Popen(
            ["tar", "-C", str(self.server.run_root), "-cf", "-", "."],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert process.stdout is not None
        assert process.stderr is not None
        self.send_response(200)
        self.send_header("Content-Type", "application/x-tar")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        started = time.monotonic()
        streamed = 0
        try:
            for chunk in iter(lambda: process.stdout.read(8 * 1024 * 1024), b""):
                self.wfile.write(f"{len(chunk):X}\r\n".encode("ascii"))
                self.wfile.write(chunk)
                self.wfile.write(b"\r\n")
                streamed += len(chunk)
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            process.kill()
        finally:
            process.stdout.close()
        returncode = process.wait()
        error = process.stderr.read().decode("utf-8", "replace").strip()
        process.stderr.close()
        if returncode != 0:
            print(f"source tar failed: {error}", file=sys.stderr, flush=True)
            return
        self.server.completed = True
        self.server.stream_bytes = streamed
        self.server.stream_seconds = time.monotonic() - started


def serve(
    *,
    run_root: Path,
    certificate: Path,
    private_key: Path,
    spki_pin: str,
    token: str,
    bind: str,
    expected_client: str,
    timeout_seconds: int,
) -> dict[str, object]:
    root = run_root.resolve(strict=True)
    if not root.is_dir() or not (root / "_SUCCESS").is_file():
        raise RuntimeError("run root is not a sealed result directory")
    server = TransferServer((bind, 0), ResultHandler)
    server.expected_client = expected_client
    server.token = token
    server.run_root = root
    server.timeout = 5
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=certificate, keyfile=private_key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    print(
        json.dumps(
            {"status": "ready", "port": server.server_port, "spki_pin": spki_pin},
            sort_keys=True,
        ),
        flush=True,
    )

    deadline = time.monotonic() + timeout_seconds
    while not server.completed and time.monotonic() < deadline:
        server.handle_request()
    server.server_close()
    if not server.completed:
        raise RuntimeError("no authorized transfer completed before timeout")
    return {
        "status": "served",
        "stream_bytes": server.stream_bytes,
        "stream_wall_seconds": round(server.stream_seconds, 6),
        "stream_mib_per_second": round(
            server.stream_bytes / (1024 * 1024) / server.stream_seconds
            if server.stream_seconds
            else 0.0,
            3,
        ),
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", required=True, type=Path)
    parser.add_argument("--certificate", required=True, type=Path)
    parser.add_argument("--private-key", required=True, type=Path)
    parser.add_argument("--spki-pin", required=True)
    parser.add_argument("--token-stdin", required=True, action="store_true",
                        help="read the one-time 256-bit bearer token from stdin")
    parser.add_argument("--bind", default="192.168.209.22")
    parser.add_argument("--expected-client", default="192.168.209.21")
    parser.add_argument("--timeout-seconds", type=int, default=3600)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        token = sys.stdin.readline(128).rstrip("\r\n")
        if re.fullmatch(r"[A-Za-z0-9_-]{43}", token) is None:
            raise ValueError("invalid bearer token received on stdin")
        result = serve(
            run_root=args.run_root,
            certificate=args.certificate,
            private_key=args.private_key,
            spki_pin=args.spki_pin,
            token=token,
            bind=args.bind,
            expected_client=args.expected_client,
            timeout_seconds=args.timeout_seconds,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"result server failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
