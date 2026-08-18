#!/usr/bin/env python3
"""Freeze one audited execution backend per no-RF Development family."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from typing import Any, Mapping
import zipfile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.tree_models import GPU_BOOSTER_HOST_THREADS


CPU_FAMILIES = (
    "raw_ridge", "raw_lasso", "raw_elastic_net", "adaptive_lasso",
    "sparse_group_lasso", "pcr_ridge", "weighted_pls", "regression_tree",
    "pspline_gam", "hist_gbrt",
)
GPU_FAMILIES = (
    "ae_ridge", "raw_plus_ae_ridge", "lightgbm", "xgboost",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read(path: Path) -> Mapping[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise RuntimeError(f"JSON root is not a mapping: {path}")
    return value


def _evidence(path: Path) -> dict[str, str]:
    return {"path": str(path.resolve()), "sha256": _sha256(path)}


def _require_real_repeat_gate(path: Path, *, backend: str) -> Mapping[str, Any]:
    row = _read(path)
    thread_grid = row.get("schema_version") == (
        "intraday_ml_real_gpu_host_thread_grid_v2"
    )
    repeatable = (
        row.get("same_backend_repeatability_bitwise") is True
        or (
            thread_grid
            and int(row.get("selected_host_threads", 0))
            == GPU_BOOSTER_HOST_THREADS
            and row.get(
                "same_backend_same_thread_seed_repeatability_bitwise"
            ) is True
        )
    )
    if (
        row.get("status") != "pass"
        or row.get("synthetic_or_sampled_data_used") is not False
        or not repeatable
        or (
            not thread_grid
            and row.get("cross_backend_equivalence_claimed") is not False
        )
        or row.get("backend") != backend
        or int(row.get("training_rows", row.get("runs", [{}])[0].get("training_rows", 0)))
        != 777_192
    ):
        raise RuntimeError(f"same-backend real-data gate is not admitted: {path}")
    return row


def _command(*argv: str) -> str:
    return subprocess.check_output(argv, text=True, stderr=subprocess.STDOUT).strip()


def _verify_lightgbm_source_patch(
    source_root: Path, patch_path: Path,
) -> dict[str, str]:
    """Require the one checked-in CUDA safety patch and no other source drift."""

    patch = patch_path.resolve()
    if not patch.is_file():
        raise RuntimeError(f"LightGBM source patch is absent: {patch}")
    target = "src/treelearner/cuda/cuda_gradient_discretizer.hpp"
    changed = _command(
        "git", "-C", str(source_root), "diff", "--name-only", "--",
    ).splitlines()
    untracked = _command(
        "git", "-C", str(source_root), "ls-files", "--others",
        "--exclude-standard",
    ).splitlines()
    if changed != [target] or untracked:
        raise RuntimeError(
            "LightGBM source differs outside the sole approved CUDA buffer patch"
        )
    subprocess.check_output(
        ["git", "-C", str(source_root), "apply", "--reverse", "--check", str(patch)],
        stderr=subprocess.STDOUT,
    )
    source_file = source_root / target
    return {
        "path": str(patch),
        "sha256": _sha256(patch),
        "target": target,
        "patched_target_sha256": _sha256(source_file),
        "reason": "fix_cuda_quantized_gradient_two_int16_values_per_row_allocation",
    }


def _lightgbm_submodules(source_root: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    tree = _command("git", "-C", str(source_root), "ls-tree", "-r", "HEAD")
    for line in tree.splitlines():
        metadata, path = line.split("\t", 1)
        mode, kind, expected = metadata.split()
        if mode != "160000" or kind != "commit":
            continue
        checkout = source_root / path
        actual = _command("git", "-C", str(checkout), "rev-parse", "HEAD")
        dirty = _command("git", "-C", str(checkout), "status", "--porcelain")
        if actual != expected or dirty:
            raise RuntimeError(
                f"LightGBM submodule is not an exact clean checkout: {path}"
            )
        rows.append({"path": path, "expected_commit": expected, "actual_commit": actual})
    if not rows:
        raise RuntimeError("LightGBM source has no audited submodule checkouts")
    return rows


def _wheel_library_sha256(wheel: Path) -> tuple[str, str]:
    with zipfile.ZipFile(wheel) as archive:
        names = [
            name for name in archive.namelist()
            if name.endswith("lightgbm/lib/lib_lightgbm.so")
        ]
        if len(names) != 1:
            raise RuntimeError("LightGBM wheel must contain exactly one runtime library")
        digest = hashlib.sha256()
        with archive.open(names[0]) as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return names[0], digest.hexdigest()


def _write_new(path: Path, payload: Mapping[str, Any]) -> None:
    if path.exists():
        raise RuntimeError(f"immutable backend freeze already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xgboost-gate", type=Path, required=True)
    for dimension in (5, 10, 20, 40):
        parser.add_argument(f"--autoencoder-k{dimension}-gate", type=Path, required=True)
    parser.add_argument("--lightgbm-gate", type=Path, required=True)
    parser.add_argument("--pspline-gate", type=Path, required=True)
    parser.add_argument("--hist-attribution-gate", type=Path, required=True)
    parser.add_argument("--hist-attribution-repeat-gate", type=Path, required=True)
    parser.add_argument("--lightgbm-wheel", type=Path, required=True)
    parser.add_argument("--lightgbm-source-root", type=Path, required=True)
    parser.add_argument("--lightgbm-source-patch", type=Path, required=True)
    parser.add_argument("--lightgbm-cmake-cache", type=Path, required=True)
    parser.add_argument("--lightgbm-build-log", type=Path, required=True)
    parser.add_argument("--lightgbm-compiled-library", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    xgb = _require_real_repeat_gate(args.xgboost_gate, backend="cuda")
    ae_gates = {
        dimension: _require_real_repeat_gate(
            getattr(args, f"autoencoder_k{dimension}_gate"), backend="cuda:0",
        )
        for dimension in (5, 10, 20, 40)
    }
    if any(
        any(int(run.get("latent_dimension", 0)) != dimension for run in gate["runs"])
        for dimension, gate in ae_gates.items()
    ):
        raise RuntimeError("autoencoder repeat gates do not cover exact frozen dimensions")
    lgb = _require_real_repeat_gate(args.lightgbm_gate, backend="cuda")
    pspline = _read(args.pspline_gate)
    if (
        pspline.get("status") != "pass"
        or pspline.get("synthetic_or_sampled_data_used") is not False
        or pspline.get("training_rows") != 777_192
        or not all(
            item.get("coefficient_close") is True
            and item.get("prediction_close") is True
            and item.get("daily_rankic_close") is True
            for item in pspline.get("comparisons", ())
        )
    ):
        raise RuntimeError("P-spline real-data equivalence gate is not admitted")
    hist_attribution = _read(args.hist_attribution_gate)
    hist_attribution_repeat = _read(args.hist_attribution_repeat_gate)
    if any(
        row.get("schema_version")
        != "intraday_ml_real_attribution_permutation_gate_v2"
        or row.get("status") != "pass"
        or row.get("synthetic_or_sampled_data_used") is not False
        or row.get("family") != "hist_gbrt"
        or int(row.get("training_rows", 0)) != 800_171
        or int(row.get("formal_group_prediction_workers", 0)) != 14
        or not row.get("formal_group_logical_hash")
        for row in (hist_attribution, hist_attribution_repeat)
    ) or hist_attribution["formal_group_logical_hash"] != (
        hist_attribution_repeat["formal_group_logical_hash"]
    ):
        raise RuntimeError("HistGBRT attribution thread repeat gate is not admitted")

    source_root = args.lightgbm_source_root.resolve()
    source_commit = _command("git", "-C", str(source_root), "rev-parse", "HEAD")
    source_tag = _command(
        "git", "-C", str(source_root), "describe", "--tags", "--exact-match", "HEAD",
    )
    submodules = _command(
        "git", "-C", str(source_root), "submodule", "status", "--recursive",
    ).splitlines()
    submodule_checkouts = _lightgbm_submodules(source_root)
    source_patch = _verify_lightgbm_source_patch(
        source_root, args.lightgbm_source_patch,
    )
    compiled_hash = _sha256(args.lightgbm_compiled_library)
    wheel_library_name, wheel_library_hash = _wheel_library_sha256(
        args.lightgbm_wheel
    )
    linked_libraries = _command("ldd", str(args.lightgbm_compiled_library))
    if "libnccl.so" not in linked_libraries:
        raise RuntimeError("reproduced LightGBM library is not linked to frozen NCCL")
    import lightgbm
    import numpy
    import sklearn
    import torch
    import xgboost

    nvidia_rows = _command(
        "nvidia-smi", "--query-gpu=name,uuid,driver_version,memory.total",
        "--format=csv,noheader,nounits",
    ).splitlines()
    if len(nvidia_rows) != 1:
        raise RuntimeError("backend freeze requires exactly one visible GPU")

    gates = {
        "xgboost": _evidence(args.xgboost_gate),
        "autoencoder": {
            str(dimension): _evidence(getattr(args, f"autoencoder_k{dimension}_gate"))
            for dimension in (5, 10, 20, 40)
        },
        "lightgbm": _evidence(args.lightgbm_gate),
        "pspline": _evidence(args.pspline_gate),
        "hist_gbrt_attribution": {
            "first": _evidence(args.hist_attribution_gate),
            "repeat": _evidence(args.hist_attribution_repeat_gate),
        },
    }
    families = {
        family: {
            "backend": "cpu",
            "thread_contract": "single_thread_v2",
            "reason": (
                "real_full_row_basis_and_statistics_dominate_small_dense_solve"
                if family == "pspline_gam" else "frozen_cpu_sufficient_statistics_or_sklearn_backend"
            ),
            **({"evidence": gates["pspline"]} if family == "pspline_gam" else {}),
        }
        for family in CPU_FAMILIES
    }
    families["hist_gbrt"]["thread_contract"] = (
        "single_thread_training_and_openmp14_attribution_inference_v2"
    )
    families["hist_gbrt"]["attribution_thread_evidence"] = gates[
        "hist_gbrt_attribution"
    ]
    for family, evidence_key in (
        ("ae_ridge", "autoencoder"),
        ("raw_plus_ae_ridge", "autoencoder"),
        ("lightgbm", "lightgbm"),
        ("xgboost", "xgboost"),
    ):
        families[family] = {
            "backend": "cuda:0" if family.startswith(("ae_", "raw_plus_")) else "cuda",
            "same_backend_repeatability": "bitwise_identical",
            "cross_cpu_gpu_equivalence": "not_required_and_not_claimed",
            "evidence": gates[evidence_key],
        }
        if family in {"lightgbm", "xgboost"}:
            families[family]["thread_contract"] = (
                f"gpu_booster_host_threads_{GPU_BOOSTER_HOST_THREADS}_v2"
            )
        if evidence_key == "autoencoder":
            families[family]["numerical_execution_contract"] = {
                "batch_size": 1048576,
                "optimizer": "AdamW",
                "cuda_fused_optimizer": True,
                "epochs": 100,
                "latent_dimensions": [5, 10, 20, 40],
                "ridge_head_statistics_backend": "cuda_float64",
                "ridge_head_statistics_layout": "one_combined_raw_plus_latent_gram",
                "ridge_head_path_reuse": "all_18_registered_heads",
                "all_dimensions_same_backend_bitwise_repeat_pass": True,
            }
    payload = {
        "schema_version": "intraday_ml_backend_freeze_v1",
        "status": "pass",
        "study_id": None,
        "synthetic_or_sampled_data_used": False,
        "cross_backend_equivalence_claimed": False,
        "family_inventory_complete": set(families) == set(CPU_FAMILIES) | set(GPU_FAMILIES),
        "families": families,
        "excluded_families": {
            "random_forest": "excluded_by_user_approved_contract",
            "adaboost": "excluded_by_user_approved_contract",
        },
        "real_data_gates": gates,
        "environment": {
            "hostname": platform.node(),
            "platform": platform.platform(),
            "python": sys.version,
            "gpu_csv": nvidia_rows[0],
            "libraries": {
                "numpy": numpy.__version__, "scikit_learn": sklearn.__version__,
                "torch": torch.__version__, "lightgbm": lightgbm.__version__,
                "xgboost": xgboost.__version__,
            },
            "thread_contract": {
                "OMP_NUM_THREADS": 1, "OPENBLAS_NUM_THREADS": 1,
                "MKL_NUM_THREADS": 1, "NUMEXPR_NUM_THREADS": 1,
                "torch_intraop_threads": 1, "torch_interop_threads": 1,
                "cpu_tree_library_threads_per_task": 1,
                "hist_gbrt_attribution_inference_threads": 14,
                "gpu_booster_host_threads_per_task": GPU_BOOSTER_HOST_THREADS,
                "gpu_booster_cpu_tokens": GPU_BOOSTER_HOST_THREADS,
            },
        },
        "lightgbm_cuda_source_build_exception": {
            "source_root": str(source_root),
            "source_commit": source_commit,
            "source_exact_tag": source_tag,
            "approved_source_patch": source_patch,
            "recursive_submodule_status": submodules,
            "verified_submodule_checkouts": submodule_checkouts,
            "cmake_flag": "-DUSE_CUDA=ON",
            "cmake_cache": _evidence(args.lightgbm_cmake_cache),
            "build_log": _evidence(args.lightgbm_build_log),
            "wheel": _evidence(args.lightgbm_wheel),
            "compiled_library": _evidence(args.lightgbm_compiled_library),
            "wheel_library_member": wheel_library_name,
            "wheel_library_sha256": wheel_library_hash,
            # Absolute source paths are compiled into LightGBM diagnostics, so
            # a clean-room build in a different directory is not expected to
            # be byte-identical.  The formal runtime binary remains the exact
            # wheel member above; repeatability is established by the real-data
            # same-backend gate, not by cross-build ELF identity.
            "compiled_library_matches_wheel_bitwise": (
                compiled_hash == wheel_library_hash
            ),
            "cross_build_binary_identity_required": False,
            "compiled_library_linked_libraries": linked_libraries.splitlines(),
            "runtime_network_build_allowed": False,
        },
        "formal_development_started": False,
        "bridge_freeze_final_authorized": False,
    }
    if not payload["family_inventory_complete"]:
        raise RuntimeError("backend freeze family inventory differs")
    _write_new(args.output, payload)
    print(json.dumps({
        "status": "pass", "output": str(args.output.resolve()),
        "sha256": _sha256(args.output),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
