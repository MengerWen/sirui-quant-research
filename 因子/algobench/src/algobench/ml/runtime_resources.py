"""Build the executable runtime contract from frozen real-data evidence."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .contracts import ContractError


GPU_BACKENDS = frozenset({"cuda", "cuda:0"})
EXPECTED_GPU_FAMILIES = frozenset({
    "ae_ridge", "raw_plus_ae_ridge", "lightgbm", "xgboost",
})
GIB = 1024**3
MEMORY_TOKEN_BYTES = 64 * 1024**2
PARENT_HEADROOM_RESERVE_BYTES = 8 * GIB
PARENT_HEADROOM_NUMERATOR = 3
PARENT_HEADROOM_DENOMINATOR = 4


def runtime_compute_from_evidence(
    calibration: Mapping[str, Any], backend_freeze: Mapping[str, Any],
) -> dict[str, Any]:
    """Translate immutable calibration/backend evidence into stage runtime leaves."""

    if (
        calibration.get("schema_version") != "intraday_ml_resource_calibration_v2"
        or calibration.get("status") != "pass"
        or calibration.get("synthetic_or_sampled_data_used") is not False
        or backend_freeze.get("schema_version") != "intraday_ml_backend_freeze_v1"
        or backend_freeze.get("status") != "pass"
    ):
        raise ContractError("formal runtime evidence is not passing")
    try:
        slots = int(calibration["selected_dispatch_slots"])
        calibrated_families = calibration["families"]
        structural = calibration["structural_diagnosis"]
        structural_fixed = {
            key: int(structural[key]) for key in (
                "cpu_tokens", "gpu_tokens", "cpu_workers", "max_concurrency",
            )
        }
        structural_memory = int(structural["memory_token_bytes"])
        frozen_families = backend_freeze["families"]
        allowed_gpu = tuple(sorted(
            str(family) for family, row in frozen_families.items()
            if str(row["backend"]) in GPU_BACKENDS
        ))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ContractError("formal runtime evidence fields differ") from exc
    if (
        not 0 < slots <= 16
        or not isinstance(calibrated_families, Mapping)
        or not isinstance(frozen_families, Mapping)
        or set(calibrated_families) != set(frozen_families)
        or set(allowed_gpu) != EXPECTED_GPU_FAMILIES
        or not isinstance(structural, Mapping)
        or structural_fixed != {
            "cpu_tokens": 8, "gpu_tokens": 1,
            "cpu_workers": 8, "max_concurrency": 1,
        }
        or structural_memory <= 0
    ):
        raise ContractError("formal runtime family/slot evidence differs")
    return {
        "cpu": {
            "scope_quota_cores": 14, "dispatch_slots": slots,
            "per_model_library_threads": 1, "torch_num_threads": 1,
            "torch_num_interop_threads": 1, "torch_dataloader_workers": 0,
        },
        "memory": {
            "dispatch_budget": "72G", "memory_high": "92G",
            "memory_max": "100G", "swap_max": 0,
        },
        "gpu": {
            "allowed_families": list(allowed_gpu), "workers": 1,
            "device": "cuda:0", "memory_budget": "40G",
            "exclusive_lock": "gpu0",
        },
        "scheduler": {
            "backend": "process",
            "gpu_executor": "dedicated_fresh_process_per_gpu_task",
            "gpu_worker_process_affinity": (
                "one_task_per_process_with_family_executor_isolation"
            ),
            "upward_adaptation": "forbidden_after_freeze",
            "safety_down_throttle": "allowed_and_logged",
        },
        "structural_diagnosis": {
            key: int(calibration["structural_diagnosis"][key])
            for key in (
                "cpu_tokens", "gpu_tokens", "memory_token_bytes",
                "cpu_workers", "max_concurrency",
            )
        },
    }


def runtime_memory_down_throttle(
    calibration: Mapping[str, Any], *, frozen_capacity_bytes: int,
    cgroup_root: Path = Path("/sys/fs/cgroup"),
    proc_cgroup_path: Path = Path("/proc/self/cgroup"),
) -> dict[str, Any]:
    """Bound dispatch memory by live ancestor-cgroup headroom, downward only."""

    try:
        families = calibration["families"]
        largest_task_bytes = max(
            int(row["memory_token_bytes"]) for row in families.values()
        )
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ContractError("resource calibration memory tokens are invalid") from exc
    if (
        calibration.get("schema_version") != "intraday_ml_resource_calibration_v2"
        or calibration.get("status") != "pass"
        or not isinstance(families, Mapping)
        or not 0 < largest_task_bytes <= frozen_capacity_bytes
        or frozen_capacity_bytes % MEMORY_TOKEN_BYTES
    ):
        raise ContractError("resource calibration cannot drive memory adaptation")

    unified = None
    for line in proc_cgroup_path.read_text(encoding="ascii").splitlines():
        fields = line.split(":", 2)
        if len(fields) == 3 and fields[0] == "0" and fields[1] == "":
            unified = fields[2]
            break
    if unified is None or not unified.startswith("/"):
        raise ContractError("unified cgroup path is absent")

    current = cgroup_root / unified.lstrip("/")
    observations: list[dict[str, Any]] = []
    while current == cgroup_root or cgroup_root in current.parents:
        current_path = current / "memory.current"
        if current_path.is_file():
            observed_current = int(current_path.read_text(encoding="ascii").strip())
            for kind in ("high", "max"):
                limit_path = current / f"memory.{kind}"
                if not limit_path.is_file():
                    continue
                raw_limit = limit_path.read_text(encoding="ascii").strip()
                if raw_limit == "max":
                    continue
                limit = int(raw_limit)
                observations.append({
                    "cgroup_path": (
                        "/" if current == cgroup_root else
                        "/" + str(current.relative_to(cgroup_root)).replace("\\", "/")
                    ),
                    "limit_kind": f"memory.{kind}",
                    "memory_current_bytes": observed_current,
                    "memory_limit_bytes": limit,
                    "headroom_bytes": max(0, limit - observed_current),
                })
        if current == cgroup_root:
            break
        current = current.parent

    binding = min(
        observations,
        key=lambda row: (int(row["headroom_bytes"]), str(row["cgroup_path"]), str(row["limit_kind"])),
        default=None,
    )
    if binding is None:
        effective = frozen_capacity_bytes
        mode = "frozen_no_finite_ancestor_limit"
    else:
        headroom = int(binding["headroom_bytes"])
        safe_headroom = min(
            max(0, headroom - PARENT_HEADROOM_RESERVE_BYTES),
            headroom * PARENT_HEADROOM_NUMERATOR // PARENT_HEADROOM_DENOMINATOR,
        )
        effective = min(frozen_capacity_bytes, safe_headroom)
        effective -= effective % MEMORY_TOKEN_BYTES
        mode = "down_throttle" if effective < frozen_capacity_bytes else "frozen"
    if effective < largest_task_bytes:
        raise ContractError(
            "ancestor cgroup headroom cannot admit the largest calibrated task"
        )
    return {
        "schema_version": "intraday_ml_runtime_resource_adaptation_v1",
        "status": "pass",
        "mode": mode,
        "frozen_capacity_bytes": frozen_capacity_bytes,
        "effective_capacity_bytes": effective,
        "largest_task_memory_bytes": largest_task_bytes,
        "memory_token_bytes": MEMORY_TOKEN_BYTES,
        "parent_headroom_reserve_bytes": PARENT_HEADROOM_RESERVE_BYTES,
        "parent_headroom_fraction": {
            "numerator": PARENT_HEADROOM_NUMERATOR,
            "denominator": PARENT_HEADROOM_DENOMINATOR,
        },
        "binding_constraint": binding,
        "observations": observations,
        "upward_adaptation": False,
        "numerical_identity_change": False,
    }
