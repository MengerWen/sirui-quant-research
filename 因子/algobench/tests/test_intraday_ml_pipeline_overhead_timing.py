from __future__ import annotations

import importlib.util
from pathlib import Path


REPO = Path(__file__).resolve().parents[3]


def _module():
    path = REPO / "scripts/build_intraday_ml_pipeline_overhead_timing_v3.py"
    spec = importlib.util.spec_from_file_location("pipeline_overhead_v3", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_attribution_gate_uses_overlapped_cpu_gpu_wall_clock() -> None:
    module = _module()
    assert "lightgbm" not in module.GPU_ATTRIBUTION_FAMILIES
    outers = []
    fit_rows: dict[str, int] = {}
    for index in range(1, 6):
        train = f"train_{index}"
        fit_rows[train] = 100_000 + index
        outers.append({
            "fold_id": f"outer_{index:02d}",
            "train_dates": [train],
            "validation_dates": [f"v{index}_{day}" for day in range(20)],
        })
    fit_rows.update({"largest_a": 400_000, "largest_b": 400_171})
    outers.append({
        "fold_id": "outer_06",
        "train_dates": ["largest_a", "largest_b"],
        "validation_dates": [f"v6_{day}" for day in range(12)],
    })
    group = {
        name: {
            "formal_group_inventory_measured": True,
            "attribution_sample_rows": 1_536,
            "training_rows": 800_171,
            "formal_group_seconds": 1.0,
            "shap_seconds": 0.0,
            "formal_group_logical_hash": name,
        }
        for name in {
            "affine", *module.GROUP_EVIDENCE_FAMILIES,
        }
    }
    lofo = {
        family: {
            "formal_lofo_measured": True,
            "training_rows": 800_171,
            "formal_lofo_group_count": 1,
            "formal_lofo_seconds": 1.0,
        }
        for family in module.LOFO_FAMILIES
    }

    gating, detail = module._attribution_projection(
        folds={"outer_folds": outers}, fit_row_count=fit_rows,
        group=group, lofo=lofo,
    )

    assert detail["cpu_gpu_overlap_credited"] is True
    assert detail["unit_scheduler"] == (
        "deterministic_cpu_and_single_gpu_process_lanes"
    )
    assert detail["merge_order"] == "original_frozen_unit_order"
    assert detail["serial_sensitivity_seconds"] == (
        detail["cpu_lane_seconds"] + detail["gpu_lane_seconds"]
    )
    assert gating == max(
        detail["cpu_lane_seconds"], detail["gpu_lane_seconds"],
    )
    assert detail["gating_seconds"] == gating
    assert gating < detail["serial_sensitivity_seconds"]
