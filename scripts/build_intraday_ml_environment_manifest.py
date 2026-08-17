#!/usr/bin/env python3
"""Freeze the shared server CPU/GPU environment identity without creating a study."""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from typing import Any


ROOT = Path(__file__).resolve().parents[1]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run(argv: list[str]) -> str:
    result = subprocess.run(argv, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"environment identity command failed: {argv}: {result.stderr}")
    return result.stdout


def _write_new(path: Path, text: str) -> None:
    if path.exists():
        raise RuntimeError(f"immutable environment artifact already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _distribution_identities() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for distribution in importlib.metadata.distributions():
        name = str(distribution.metadata.get("Name", "")).strip()
        if not name:
            continue
        identity_files: dict[str, dict[str, Any]] = {}
        for item in distribution.files or ():
            basename = Path(str(item)).name
            if basename not in {"METADATA", "WHEEL", "RECORD"}:
                continue
            path = Path(distribution.locate_file(item))
            if path.is_file():
                identity_files[basename] = {
                    "path": str(path.resolve()), "size": path.stat().st_size,
                    "sha256": _sha256(path),
                }
        rows.append({
            "name": name, "normalized_name": name.lower().replace("_", "-"),
            "version": distribution.version, "identity_files": identity_files,
        })
    return sorted(rows, key=lambda item: item["normalized_name"])


def _cgroup_boundaries() -> dict[str, Any]:
    count = os.cpu_count() or 1
    memory_high: int | None = None
    memory_max: int | None = None
    relative = next(
        line.split("::", 1)[1] for line in Path("/proc/self/cgroup").read_text(encoding="ascii").splitlines()
        if "::" in line
    )
    root = Path("/sys/fs/cgroup")
    current = root / relative.lstrip("/")
    observed: list[dict[str, Any]] = []
    while current == root or root in current.parents:
        row: dict[str, Any] = {"path": str(current)}
        cpu_path = current / "cpu.max"
        if cpu_path.is_file():
            quota, period = cpu_path.read_text(encoding="ascii").split()[:2]
            row["cpu_max"] = f"{quota} {period}"
            if quota != "max":
                count = min(count, max(1, (int(quota) + int(period) - 1) // int(period)))
        for name in ("memory.high", "memory.max"):
            path = current / name
            if path.is_file():
                raw = path.read_text(encoding="ascii").strip()
                row[name.replace(".", "_")] = raw
                if raw != "max":
                    if name == "memory.high":
                        memory_high = int(raw) if memory_high is None else min(memory_high, int(raw))
                    else:
                        memory_max = int(raw) if memory_max is None else min(memory_max, int(raw))
        observed.append(row)
        if current == root:
            break
        current = current.parent
    return {
        "relative_path": relative, "effective_cpu_count": count,
        "effective_memory_high_bytes": memory_high,
        "effective_memory_max_bytes": memory_max, "ancestor_chain": observed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--uv", type=Path, required=True)
    parser.add_argument("--adaboost-native-build", type=Path, required=True)
    args = parser.parse_args()
    output_root = args.output_root.resolve()
    freeze_path = output_root / "UV_PIP_FREEZE.txt"
    inspect_path = output_root / "PIP_INSPECT.json"
    _write_new(freeze_path, _run([str(args.uv), "pip", "freeze", "--python", sys.executable]))
    _write_new(inspect_path, _run([sys.executable, "-m", "pip", "inspect"]))
    import numpy as np
    import scipy
    import sklearn
    import lightgbm
    import xgboost
    import torch
    from threadpoolctl import threadpool_info

    torch.use_deterministic_algorithms(True)
    gpu_values = [item.strip() for item in _run([
        "nvidia-smi", "--query-gpu=name,driver_version,memory.total,pci.bus_id,uuid",
        "--format=csv,noheader,nounits", "--id=0",
    ]).strip().splitlines()[0].split(",")]
    distributions = _distribution_identities()
    cuda_distributions = [
        item for item in distributions
        if item["normalized_name"].startswith(("nvidia-", "cuda-", "triton"))
    ]
    retained_wheels = sorted(
        str(path.resolve()) for root in (Path("/tmp"), output_root / "wheels")
        if root.exists() for path in root.glob("**/*.whl")
        if path.name.lower().startswith(("torch-", "nvidia-", "cuda-", "triton-"))
    )
    requirement_paths = [
        ROOT / "requirements/server-py314.in", ROOT / "requirements/server.in",
        ROOT / "requirements/intraday-ml-py314.in",
    ]
    cgroup = _cgroup_boundaries()
    native_build_path = args.adaboost_native_build.resolve()
    native_build = json.loads(native_build_path.read_text(encoding="utf-8"))
    native_source = Path(str(native_build.get("source", {}).get("path", "")))
    native_library = Path(str(native_build.get("library", {}).get("path", "")))
    native_log = Path(str(native_build.get("build_log", {}).get("path", "")))
    if (
        native_build.get("status") != "pass"
        or native_build.get("source_build_exception")
        != "adaboost_native_exact_presort"
        or native_build.get("fast_math") is not False
        or native_build.get("openmp") is not False
        or native_build.get("runtime_threads") != 1
        or any(not path.is_file() for path in (
            native_source, native_library, native_log,
        ))
        or _sha256(native_source) != native_build["source"]["sha256"]
        or _sha256(native_library) != native_build["library"]["sha256"]
        or _sha256(native_log) != native_build["build_log"]["sha256"]
    ):
        raise RuntimeError("native Ada build identity differs")
    manifest: dict[str, Any] = {
        "schema_version": "intraday_ml_environment_manifest_v1", "study_id": None,
        "repo_revision": _run(["git", "-C", str(ROOT), "rev-parse", "HEAD"]).strip(),
        "python": {"executable": sys.executable, "real_executable": str(Path(sys.executable).resolve()), "version": platform.python_version(), "build": platform.python_build()},
        "host": {"hostname": platform.node(), "platform": platform.platform(), "kernel": platform.release(), "machine": platform.machine(), "glibc": platform.libc_ver()},
        "cpu": {
            "processor": platform.processor(), "effective_cpu_count": cgroup["effective_cpu_count"],
            "proc_cpuinfo_model": next((
                line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines()
                if line.lower().startswith("model name")
            ), None),
        },
        "cgroup": cgroup,
        "versions": {"numpy": np.__version__, "scipy": scipy.__version__, "scikit_learn": sklearn.__version__, "lightgbm": lightgbm.__version__, "xgboost": xgboost.__version__, "torch": torch.__version__},
        "torch": {"compiled_cuda": torch.version.cuda, "cuda_available": torch.cuda.is_available(), "deterministic_algorithms": torch.are_deterministic_algorithms_enabled()},
        "gpu": {"name": gpu_values[0], "driver_version": gpu_values[1], "memory_total_mib": int(gpu_values[2]), "pci_bus_id": gpu_values[3], "uuid": gpu_values[4]},
        "threadpoolctl": threadpool_info(),
        "requirements": {str(path.relative_to(ROOT)): _sha256(path) for path in requirement_paths},
        "uv_pip_freeze": {"path": str(freeze_path), "sha256": _sha256(freeze_path)},
        "pip_inspect": {"path": str(inspect_path), "sha256": _sha256(inspect_path)},
        "distributions": distributions, "cuda_transitive_distributions": cuda_distributions,
        "retained_cuda_wheels": [{"path": value, "sha256": _sha256(Path(value))} for value in retained_wheels],
        "retained_wheel_absence_is_not_distribution_identity": not retained_wheels,
        "native_adaboost": {
            "build_manifest": {
                "path": str(native_build_path), "sha256": _sha256(native_build_path),
            },
            "source": native_build["source"],
            "library": native_build["library"],
            "build_log": native_build["build_log"],
            "compiler": native_build["compiler"],
            "compiler_version": native_build["compiler_version"],
            "compiler_flags": native_build["compiler_flags"],
            "fast_math": False, "openmp": False, "runtime_threads": 1,
        },
    }
    payload = json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
    manifest_path = output_root / "ENVIRONMENT_MANIFEST.json"
    _write_new(manifest_path, payload)
    print(json.dumps({
        "manifest": str(manifest_path), "sha256": _sha256(manifest_path),
        "distribution_count": len(distributions), "cuda_distribution_count": len(cuda_distributions),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
