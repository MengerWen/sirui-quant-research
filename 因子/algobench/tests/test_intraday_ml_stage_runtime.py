from __future__ import annotations

from typing import Any

from algobench.ml import stage_runtime


def test_progress_tracks_real_discovered_tasks_and_active_resource_fields(monkeypatch) -> None:
    writes: list[dict[str, Any]] = []
    monkeypatch.setattr(
        stage_runtime,
        "atomic_write_json",
        lambda _path, payload: writes.append(dict(payload)),
    )
    progress = stage_runtime.Progress(
        {"run_id": "canary", "stage": "nonlinear"}, total_units=0,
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

    progress.finish_unit("task-001")
    assert writes[-1]["active_units"] == []
    assert writes[-1]["completed_units"] == 1
    assert writes[-1]["total_units"] == 1

