"""Build the executable runtime contract from frozen real-data evidence."""

from __future__ import annotations

from typing import Any, Mapping

from .contracts import ContractError


GPU_BACKENDS = frozenset({"cuda", "cuda:0"})
EXPECTED_GPU_FAMILIES = frozenset({
    "ae_ridge", "raw_plus_ae_ridge", "lightgbm", "xgboost",
})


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
    ):
        raise ContractError("formal runtime family/slot evidence differs")
    return {
        "cpu": {
            "scope_quota_cores": slots, "dispatch_slots": slots,
            "per_model_library_threads": 1, "torch_num_threads": 1,
            "torch_num_interop_threads": 1, "torch_dataloader_workers": 0,
        },
        "memory": {
            "dispatch_budget": "72G", "memory_high": "80G",
            "memory_max": "96G", "swap_max": 0,
        },
        "gpu": {
            "allowed_families": list(allowed_gpu), "workers": 1,
            "device": "cuda:0", "memory_budget": "40G",
            "exclusive_lock": "gpu0",
        },
        "scheduler": {
            "backend": "process",
            "upward_adaptation": "forbidden_after_freeze",
            "safety_down_throttle": "allowed_and_logged",
        },
    }
