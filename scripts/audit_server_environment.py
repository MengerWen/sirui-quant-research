#!/usr/bin/env python3
"""Audit the shared Sirui server runtime and emit machine-readable evidence."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.metadata
import json
from pathlib import Path
import platform
import subprocess
import sys
from typing import Any
from urllib.parse import unquote, urlparse


REQUIRED_IMPORTS = {
    "tabulate": "tabulate",
    "IPython": "ipython",
    "ipykernel": "ipykernel",
    "joblib": "joblib",
    "lightgbm": "lightgbm",
    "matplotlib": "matplotlib",
    "nbclient": "nbclient",
    "nbformat": "nbformat",
    "numba": "numba",
    "numpy": "numpy",
    "pandas": "pandas",
    "psutil": "psutil",
    "pyarrow": "pyarrow",
    "pytest": "pytest",
    "rqdatac": "rqdatac",
    "scipy": "scipy",
    "seaborn": "seaborn",
    "setuptools": "setuptools",
    "shap": "shap",
    "sklearn": "scikit-learn",
    "statsmodels": "statsmodels",
    "threadpoolctl": "threadpoolctl",
    "torch": "torch",
    "tqdm": "tqdm",
    "umap": "umap-learn",
    "wheel": "wheel",
    "xgboost": "xgboost-cpu",
    "yaml": "PyYAML",
}

EDITABLE_PROJECTS = {
    "algobench": "因子/algobench",
    "clusterlob": "因子/clusterlob",
    "factor-lab": "因子/factor_lab",
    "lowlat": "因子/lowlat",
    "lv2-snapshot-workspace": "lv2_snapshot_workspace",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _editable_location(distribution_name: str) -> Path | None:
    distribution = importlib.metadata.distribution(distribution_name)
    text = distribution.read_text("direct_url.json")
    if text is None:
        return None
    payload = json.loads(text)
    if not payload.get("dir_info", {}).get("editable"):
        return None
    parsed = urlparse(str(payload.get("url", "")))
    if parsed.scheme != "file":
        return None
    return Path(unquote(parsed.path)).resolve()


def audit(repo_root: Path, *, expected_index_url: str) -> dict[str, Any]:
    repo_root = repo_root.resolve()
    imports: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    for module_name, distribution_name in REQUIRED_IMPORTS.items():
        try:
            importlib.import_module(module_name)
            imports[module_name] = {
                "distribution": distribution_name,
                "version": importlib.metadata.version(distribution_name),
                "status": "pass",
            }
        except Exception as exc:  # environment audit must preserve every failure
            imports[module_name] = {
                "distribution": distribution_name,
                "status": "fail",
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
            errors.append(f"import:{module_name}")

    editable: dict[str, dict[str, Any]] = {}
    for distribution_name, relative_path in EDITABLE_PROJECTS.items():
        expected = (repo_root / relative_path).resolve()
        try:
            observed = _editable_location(distribution_name)
            passed = observed == expected
            editable[distribution_name] = {
                "expected": str(expected),
                "observed": None if observed is None else str(observed),
                "status": "pass" if passed else "fail",
            }
            if not passed:
                errors.append(f"editable:{distribution_name}")
        except Exception as exc:
            editable[distribution_name] = {
                "expected": str(expected),
                "status": "fail",
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
            errors.append(f"editable:{distribution_name}")

    pip_check = subprocess.run(
        [sys.executable, "-m", "pip", "check"], capture_output=True, text=True, check=False,
    )
    if pip_check.returncode != 0:
        errors.append("pip_check")

    torch_runtime: dict[str, Any] = {}
    try:
        import torch

        torch.use_deterministic_algorithms(True)
        torch.set_num_threads(1)
        cpu_value = float((torch.arange(8, dtype=torch.float32) ** 2).sum().item())
        torch_runtime = {
            "version": torch.__version__,
            "compiled_cuda": torch.version.cuda,
            "cuda_available": bool(torch.cuda.is_available()),
            "cuda_device_count": int(torch.cuda.device_count()),
            "deterministic_algorithms": bool(torch.are_deterministic_algorithms_enabled()),
            "cpu_smoke_value": cpu_value,
            "status": "pass" if cpu_value == 140.0 else "fail",
        }
        if torch_runtime["status"] != "pass":
            errors.append("torch_cpu_smoke")
    except Exception as exc:
        torch_runtime = {
            "status": "fail", "error_type": type(exc).__name__, "error": str(exc),
        }
        errors.append("torch_runtime")

    requirement_paths = [
        repo_root / "requirements/server-py314.lock",
        repo_root / "requirements/server-py314.in",
        repo_root / "requirements/server.in",
        repo_root / "requirements/intraday-ml-py314.in",
    ]
    requirement_hashes = {
        str(path.relative_to(repo_root)): _sha256(path) for path in requirement_paths
    }
    return {
        "schema_version": "sirui_shared_server_environment_audit_v1",
        "status": "pass" if not errors else "failed",
        "errors": errors,
        "repo_root": str(repo_root),
        "python": {
            "executable": sys.executable,
            "real_executable": str(Path(sys.executable).resolve()),
            "prefix": sys.prefix,
            "version": platform.python_version(),
            "implementation": platform.python_implementation(),
            "platform": platform.platform(),
        },
        "package_index": expected_index_url,
        "requirements_sha256": requirement_hashes,
        "imports": imports,
        "editable_projects": editable,
        "torch_runtime": torch_runtime,
        "pip_check": {
            "returncode": pip_check.returncode,
            "stdout": pip_check.stdout.strip(),
            "stderr": pip_check.stderr.strip(),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--expected-index-url",
        default="https://pypi.tuna.tsinghua.edu.cn/simple",
    )
    args = parser.parse_args()
    payload = audit(args.repo_root, expected_index_url=args.expected_index_url)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(args.output)
    print(json.dumps({
        "status": payload["status"],
        "error_count": len(payload["errors"]),
        "output": str(args.output),
    }, sort_keys=True))
    return 0 if payload["status"] == "pass" else 2


if __name__ == "__main__":
    raise SystemExit(main())
