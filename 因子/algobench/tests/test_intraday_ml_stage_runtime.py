from __future__ import annotations

from typing import Any
from pathlib import Path

import pytest

from algobench.ml import stage_runtime
from algobench.ml.contracts import ContractError, load_contract_bundle
from algobench.ml.runtime_resources import runtime_compute_from_evidence


CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs"


def test_cpu_only_torch_stage_hides_cuda_before_torch_import(monkeypatch) -> None:
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")

    visibility = stage_runtime.configure_torch_device_visibility(
        {"gpu_workers": 0, "gpu_device": "cpu"}, stage="autoencoder",
    )

    assert visibility == ""
    assert stage_runtime.os.environ["CUDA_VISIBLE_DEVICES"] == ""


def test_gpu_torch_stage_preserves_admin_device_mapping(monkeypatch) -> None:
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "2")

    visibility = stage_runtime.configure_torch_device_visibility(
        {"gpu_workers": 1, "gpu_device": "cuda:0"}, stage="autoencoder",
    )

    assert visibility == "2"
    assert stage_runtime.os.environ["CUDA_VISIBLE_DEVICES"] == "2"


def test_every_runtime_compute_leaf_has_one_executable_consumer_path() -> None:
    runtime = load_contract_bundle(CONFIG_DIR).stages["runtime_compute"]
    leaves = {
        f"{section}.{key}"
        for section, values in runtime.items()
        for key in values
    }
    assert leaves == set(stage_runtime.RUNTIME_COMPUTE_CONSUMPTION_PATHS)
    normalized = stage_runtime.resolve_runtime_compute({"runtime_compute": runtime})
    assert normalized["dispatch_slots"] == 12
    assert normalized["dispatch_budget_bytes"] == 72 * 1024**3
    assert normalized["gpu_workers"] == 1
    assert normalized["gpu_allowed_families"] == (
        "xgboost", "lightgbm", "ae_ridge", "raw_plus_ae_ridge",
    )
    assert normalized["gpu_device"] == "cuda:0"
    assert normalized["scheduler_backend"] == "process"


def test_real_evidence_overrides_legacy_runtime_compute() -> None:
    families = {
        family: {"backend": backend}
        for family, backend in {
            "raw_ridge": "cpu", "raw_lasso": "cpu",
            "raw_elastic_net": "cpu", "adaptive_lasso": "cpu",
            "sparse_group_lasso": "cpu", "pcr_ridge": "cpu",
            "weighted_pls": "cpu", "regression_tree": "cpu",
            "pspline_gam": "cpu", "adaboost": "native_cpu",
            "hist_gbrt": "cpu", "ae_ridge": "cuda:0",
            "raw_plus_ae_ridge": "cuda:0", "lightgbm": "cuda",
            "xgboost": "cuda",
        }.items()
    }
    runtime = runtime_compute_from_evidence({
        "schema_version": "intraday_ml_resource_calibration_v2",
        "status": "pass", "synthetic_or_sampled_data_used": False,
        "selected_dispatch_slots": 16,
        "families": {family: {} for family in families},
    }, {
        "schema_version": "intraday_ml_backend_freeze_v1",
        "status": "pass", "families": families,
    })
    normalized = stage_runtime.resolve_runtime_compute({"runtime_compute": runtime})
    assert normalized["scope_quota_cores"] == 16
    assert normalized["dispatch_slots"] == 16
    assert normalized["gpu_workers"] == 1
    assert normalized["gpu_allowed_families"] == (
        "ae_ridge", "lightgbm", "raw_plus_ae_ridge", "xgboost",
    )


def test_progress_uses_static_total_and_tracks_active_resource_fields(monkeypatch) -> None:
    writes: list[dict[str, Any]] = []
    monkeypatch.setattr(
        stage_runtime,
        "atomic_write_json",
        lambda _path, payload: writes.append(dict(payload)),
    )
    progress = stage_runtime.Progress(
        {"run_id": "canary", "stage": "nonlinear"}, total_units=1,
        unit_costs={"task-001": 16.0},
    )
    unit = {
        "task_id": "task-001", "family": "pspline_gam", "fold": "outer_1:inner_1",
        "candidate": "pspline-k8-h60", "seed": 20260804,
    }

    progress.start_unit(unit)
    active = writes[-1]["active_units"]
    assert writes[-1]["total_units"] == 1
    assert writes[-1]["completed_units"] == 0
    assert len(active) == 1
    assert active[0]["task_id"] == "task-001"
    assert active[0]["pid"] > 0
    assert active[0]["rss_bytes"] >= 0
    assert active[0]["wall_seconds"] >= 0.0
    assert active[0]["cpu_seconds"] >= 0.0
    assert writes[-1]["total_cost"] == 16.0

    progress.finish_unit("task-001")
    assert writes[-1]["active_units"] == []
    assert writes[-1]["completed_units"] == 1
    assert writes[-1]["total_units"] == 1
    assert writes[-1]["cost_weighted_completion"] == 1.0
    assert writes[-1]["eta_seconds"] == 0.0


def test_progress_cost_weighting_heartbeat_and_total_never_change(monkeypatch) -> None:
    writes: list[dict[str, Any]] = []
    monkeypatch.setattr(
        stage_runtime, "atomic_write_json",
        lambda _path, payload: writes.append(dict(payload)),
    )
    progress = stage_runtime.Progress(
        {"run_id": "weighted", "stage": "nonlinear"}, total_units=2,
        unit_costs={"expensive": 9.0, "cheap": 1.0},
    )
    progress.start_unit({
        "task_id": "expensive", "family": "pspline_gam", "fold": "outer_1",
        "candidate": "c1", "seed": 20260804,
    })
    progress.heartbeat()
    assert writes[-1]["progress_seq"] > writes[-2]["progress_seq"]
    assert writes[-1]["total_units"] == 2
    progress.finish_unit("expensive")
    assert writes[-1]["cost_weighted_completion"] == 0.9
    assert writes[-1]["eta_seconds"] is not None
    progress.start_unit({
        "task_id": "cheap", "family": "raw_ridge", "fold": "outer_2",
        "candidate": "c2", "seed": 20260804,
    })
    with pytest.raises(ContractError, match="static cost inventory"):
        progress.start_unit({
            "task_id": "extra", "family": "raw_ridge", "fold": "outer_3",
            "candidate": "c3", "seed": 20260804,
        })
    assert progress.total_units == 2


def test_progress_supports_persistent_canary_paths(tmp_path: Path) -> None:
    path = tmp_path / "run/progress/scheduler.json"
    output_root = tmp_path / "output"
    output_root.mkdir()
    (output_root / "artifact.bin").write_bytes(b"canary")
    progress = stage_runtime.Progress(
        {"run_id": "persistent", "stage": "scheduler_core_canary"},
        total_units=0, path=path, output_root=output_root,
    )
    progress.update(status="complete", completed_units=0)
    assert path.is_file()
    import json

    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["status"] == "complete"
    assert payload["output_bytes"] == len(b"canary")
