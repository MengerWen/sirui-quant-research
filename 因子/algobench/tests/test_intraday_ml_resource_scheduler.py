from __future__ import annotations

from pathlib import Path
import os

from algobench.ml.contracts import load_contract_bundle
from algobench.ml.resource_scheduler import ResourceRequest, ResourceScheduler, ScheduledTask
from algobench.ml.development import _predictive_family_cohorts, _predictive_resource_request


CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs"


def _square(value: int) -> int:
    return value * value


def _fail_once(marker: str, value: int) -> int:
    path = Path(marker)
    if not path.exists():
        path.write_text("failed-once\n", encoding="ascii")
        raise RuntimeError("injected recoverable failure")
    return value


def _contract():
    return {"runtime_compute": load_contract_bundle(CONFIG_DIR).stages["runtime_compute"]}


def test_production_cohorts_preserve_ae_reuse_and_resource_classes() -> None:
    assert _predictive_family_cohorts("autoencoder") == (("ae_ridge", "raw_plus_ae_ridge"),)
    assert _predictive_resource_request(("ae_ridge", "raw_plus_ae_ridge")) == (1, 8 * 1024**3, 1)
    assert _predictive_resource_request(("pspline_gam",)) == (1, 16 * 1024**3, 0)
    assert len(_predictive_family_cohorts("nonlinear")) == 7


def test_three_token_scheduler_preserves_input_order_and_exact_task_identity() -> None:
    scheduler = ResourceScheduler(_contract(), memory_reader=lambda: 0)
    events = []
    tasks = tuple(
        ScheduledTask(
            f"task-{value}", "xgboost", ResourceRequest(1, 1024**2),
            _square, (value,),
        )
        for value in range(8)
    )
    results = scheduler.run(tasks, event_callback=lambda *item: events.append(item))
    assert [item.task_id for item in results] == [item.task_id for item in tasks]
    assert [item.value for item in results] == [value * value for value in range(8)]
    record = scheduler.contract_record()
    assert record["cpu_token_limit"] == 12
    assert record["memory_token_limit_bytes"] == 72 * 1024**3
    assert record["gpu_token_limit"] == 1
    starts = {task.task_id: detail["pid"] for event, task, detail in events if event == "start"}
    assert set(starts) == {item.task_id for item in tasks}
    assert all(isinstance(pid, int) and pid != os.getpid() for pid in starts.values())


def test_worker_failure_retries_same_task_without_losing_completed_work(tmp_path: Path) -> None:
    marker = tmp_path / "failed.marker"
    scheduler = ResourceScheduler(_contract(), memory_reader=lambda: 0)
    result = scheduler.run((
        ScheduledTask("stable", "xgboost", ResourceRequest(1, 1024**2), _square, (3,)),
        ScheduledTask("retry", "xgboost", ResourceRequest(1, 1024**2), _fail_once, (str(marker), 7)),
    ))
    assert [(item.task_id, item.value) for item in result] == [("stable", 9), ("retry", 7)]
    assert result[1].attempts == 2
    assert any(item["event"] == "retry" and item["task_id"] == "retry" for item in scheduler.events)


def test_memory_down_throttle_only_changes_dispatch_timing() -> None:
    values = iter((81 * 1024**3, 71 * 1024**3, 0, 0, 0))
    scheduler = ResourceScheduler(
        _contract(), memory_reader=lambda: next(values, 0), poll_seconds=0.001,
    )
    task = ScheduledTask("immutable", "xgboost", ResourceRequest(1, 1024**2), _square, (5,))
    result = scheduler.run((task,))
    assert result[0].task_id == "immutable" and result[0].value == 25
    assert [item["event"] for item in scheduler.events[:2]] == ["down_throttle", "resume"]
    assert "task_id, seed, input hash" in scheduler.contract_record()["down_throttle_numeric_invariance"]
