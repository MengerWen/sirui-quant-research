#!/usr/bin/env python3
"""Build and hash-freeze the controlled native AdaBoost CPU kernel."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shlex
import subprocess
import tempfile


FROZEN_FLAGS = (
    "-O3", "-std=c++20", "-fPIC", "-shared", "-Wall", "-Wextra", "-Werror",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run(argv: list[str]) -> str:
    return subprocess.check_output(
        argv, text=True, stderr=subprocess.STDOUT,
    ).strip()


def _write_new(path: Path, text: str) -> None:
    if path.exists():
        raise RuntimeError(f"immutable native Ada build artifact exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--compiler", default="g++")
    parser.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    source = args.source.resolve()
    if not source.is_file():
        raise RuntimeError(f"native Ada source is absent: {source}")
    output_root = args.output_root.resolve()
    library = output_root / "libalgobench_adaboost_presort.so"
    manifest = output_root / "NATIVE_ADABOOST_BUILD.json"
    build_log = output_root / "NATIVE_ADABOOST_BUILD.log"
    if any(path.exists() for path in (library, manifest, build_log)):
        raise RuntimeError("native Ada build output root is not empty")
    output_root.mkdir(parents=True, exist_ok=True)
    compiler_version = _run([args.compiler, "--version"])
    command = [args.compiler, *FROZEN_FLAGS, "-o", str(library), str(source)]
    with tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8") as handle:
        process = subprocess.run(
            command, text=True, stdout=handle, stderr=subprocess.STDOUT,
            check=False,
        )
        handle.seek(0)
        compiler_output = handle.read()
    log_text = "\n".join((
        f"command={shlex.join(command)}",
        f"compiler_version={compiler_version}",
        f"returncode={process.returncode}",
        "compiler_output_begin", compiler_output.rstrip(),
        "compiler_output_end", "",
    ))
    _write_new(build_log, log_text)
    if process.returncode != 0 or not library.is_file():
        raise RuntimeError(f"native Ada build failed; see {build_log}")
    linked = _run(["ldd", str(library)])
    payload = {
        "schema_version": "intraday_ml_native_adaboost_build_v1",
        "status": "pass",
        "source_build_exception": "adaboost_native_exact_presort",
        "source": {"path": str(source), "sha256": _sha256(source)},
        "library": {"path": str(library), "sha256": _sha256(library)},
        "build_log": {"path": str(build_log), "sha256": _sha256(build_log)},
        "compiler": args.compiler, "compiler_version": compiler_version,
        "compiler_flags": list(FROZEN_FLAGS),
        "fast_math": False, "openmp": False, "runtime_threads": 1,
        "linked_libraries": linked.splitlines(),
        "platform": platform.platform(),
        "runtime_network_build_allowed": False,
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    _write_new(
        manifest,
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    print(json.dumps({
        "status": "pass", "manifest": str(manifest),
        "manifest_sha256": _sha256(manifest), "library": str(library),
        "library_sha256": _sha256(library),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
