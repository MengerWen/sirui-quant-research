from __future__ import annotations

from pathlib import Path
from concurrent.futures import Future
import multiprocessing
import os
import json
import queue
import time

import pandas as pd
import pytest

from algobench.ml.contracts import load_contract_bundle
from algobench.ml.resource_scheduler import (
    GLOBAL_CPU_CAPACITY_ENV, GLOBAL_GPU_CAPACITY_ENV,
    GLOBAL_MEMORY_CAPACITY_ENV, GLOBAL_TOKEN_ROOT_ENV,
    ResourceRequest, ResourceScheduler, ScheduledResult, ScheduledTask,
    _GlobalGpuHostReservation, _GlobalTokenLease,
)
from algobench.ml.development import (
    PREDICTIVE_BATCH_FAMILIES, _predictive_family_cohorts, _predictive_resource_request,
    run_predictive_batch,
)
from algobench.ml.model_adapters import PredictiveCandidate


CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs"


def _square(value: int) -> int:
    return value * value


def _pid() -> int:
    return os.getpid()


_WORKER_INITIALIZED_VALUE = 0


def _initialize_worker_value(value: int) -> None:
    global _WORKER_INITIALIZED_VALUE
    _WORKER_INITIALIZED_VALUE = value


def _worker_value() -> int:
    return _WORKER_INITIALIZED_VALUE


def _liveness_probe_task() -> int:
    time.sleep(.8)
    return 7


def test_worker_liveness_is_a_read_only_process_query(monkeypatch) -> None:
    import algobench.ml.resource_scheduler as scheduler_module

    queried = []
    pid_exists = scheduler_module.psutil.pid_exists

    def query(pid):
        queried.append(pid)
        return pid_exists(pid)

    def forbidden_signal(pid, sig):
        raise AssertionError(f'process liveness must not send os.kill(pid={pid}, sig={sig})')
    if os.name == 'nt':
        monkeypatch.setattr(os, 'kill', forbidden_signal)
    monkeypatch.setattr(scheduler_module.psutil, 'pid_exists', query)
    scheduler = ResourceScheduler(_contract(), memory_reader=lambda: 0, poll_seconds=.01)
    result = scheduler.run((ScheduledTask(
        'liveness-probe', 'raw_ridge', ResourceRequest(1, 1024**2), _liveness_probe_task,
    ),))
    assert result[0].value == 7
    assert queried


def test_unresolved_dead_worker_releases_leases_after_grace(monkeypatch) -> None:
    import algobench.ml.resource_scheduler as scheduler_module

    future = Future()
    released = []

    class Executor:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def submit(self, function, task_function, args, kwargs, marker):
            Path(marker).write_text('12345', encoding='ascii')
            return future

    class Lease:
        def __init__(self, request):
            pass

        def try_acquire(self):
            return True

        def __exit__(self, *args):
            released.append(True)

    def forbidden_signal(pid, sig):
        raise AssertionError('process liveness must not send a signal')

    monkeypatch.setattr(os, 'kill', forbidden_signal)
    monkeypatch.setattr(scheduler_module, 'ProcessPoolExecutor', Executor)
    monkeypatch.setattr(scheduler_module, '_GlobalTokenLease', Lease)
    monkeypatch.setattr(scheduler_module.psutil, 'pid_exists', lambda pid: False)
    scheduler = ResourceScheduler(_contract(), memory_reader=lambda: 0, poll_seconds=.005)
    scheduler.worker_death_grace_seconds = .01
    with pytest.raises(scheduler_module.ContractError, match='native worker exited.*task_id=dead-worker'):
        scheduler.run((ScheduledTask(
            'dead-worker', 'raw_ridge', ResourceRequest(1, 1024**2), _square, (2,),
        ),))
    assert future.cancelled()
    assert released == [True]


def _fail_once(marker: str, value: int) -> int:
    path = Path(marker)
    if not path.exists():
        path.write_text("failed-once\n", encoding="ascii")
        raise RuntimeError("injected recoverable failure")
    return value


def _fail_once_with_timestamps(marker: str, value: int) -> int:
    path = Path(marker)
    timestamps = [] if not path.exists() else json.loads(path.read_text(encoding="ascii"))
    timestamps.append(time.monotonic())
    path.write_text(json.dumps(timestamps), encoding="ascii")
    if len(timestamps) == 1:
        raise OSError(5, "injected transient storage read failure")
    return value


def _acquire_global_lease(ready_queue, result_queue) -> None:
    ready_queue.put(True)
    started = time.monotonic()
    with _GlobalTokenLease(ResourceRequest(1, 64 * 1024**2, 1)):
        result_queue.put(time.monotonic() - started)


def _contract():
    return {"runtime_compute": load_contract_bundle(CONFIG_DIR).stages["runtime_compute"]}


def test_production_cohorts_preserve_ae_reuse_and_resource_classes() -> None:
    assert _predictive_family_cohorts("autoencoder") == (("ae_ridge", "raw_plus_ae_ridge"),)
    assert _predictive_resource_request(("ae_ridge", "raw_plus_ae_ridge")) == (1, 8 * 1024**3, 0)
    assert _predictive_resource_request(("pspline_gam",)) == (1, 16 * 1024**3, 0)
    assert len(_predictive_family_cohorts("nonlinear")) == 7


def test_production_predictive_wrapper_schedules_and_merges_in_frozen_order(
    tmp_path: Path, monkeypatch,
) -> None:
    import algobench.ml.development as development
    import algobench.ml.resource_scheduler as scheduler_module

    folds = {"outer_folds": [{"fold_id": "outer_02"}, {"fold_id": "outer_01"}]}
    fold_path = tmp_path / "folds.json"
    fold_path.write_text(json.dumps(folds), encoding="utf-8")
    manifest = {
        "feature_inventory_logical_hash": "f" * 64,
        "development_dates": [f"2025-01-{day:02d}" for day in range(1, 21)],
    }
    manifest_path = tmp_path / "dataset.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    families = PREDICTIVE_BATCH_FAMILIES["nonlinear"]
    rendered = tuple(
        PredictiveCandidate(f"candidate-{family}", family, "base", 40, {}, None, index)
        for index, family in enumerate(families)
    )
    monkeypatch.setattr(development, "render_predictive_candidates", lambda *args, **kwargs: rendered)

    def fake_screening(context_id: str) -> dict[str, object]:
        return {
            "selection_context": {"context_id": context_id},
            "screening_decision_hash": f"decision-{context_id}",
            "advanced_candidate_ids": [f"rf-{index:02d}" for index in range(18)],
            "rejected_candidate_ids": [f"rf-{index:02d}" for index in range(18, 72)],
        }

    def fake_cohort(*args):
        batch, output_root, cohort = args[0], Path(args[6]), args[10]
        outer_ids, include_final = args[13], args[14]
        family = cohort[0]
        prefix = batch.upper()
        prediction_path = output_root / f"predictions/{prefix}_OUTER_OOF.parquet"
        daily_path = output_root / f"evaluation/{prefix}_DAILY_RANKIC.parquet"
        seed_path = output_root / f"evaluation/{prefix}_SEED_DIAGNOSTICS.parquet"
        prediction_path.parent.mkdir(parents=True, exist_ok=True)
        daily_path.parent.mkdir(parents=True, exist_ok=True)
        selected_folds = [fold for fold in folds["outer_folds"] if fold["fold_id"] in outer_ids]
        rows = [{
            "date": "2025-01-01", "code": "000001", "fold_id": fold["fold_id"],
            "pipeline_id": family, "model_id": family, "continuous_score": float(index),
        } for index, fold in enumerate(selected_folds)]
        if not rows:
            rows = pd.DataFrame(columns=["date", "code", "fold_id", "pipeline_id", "model_id", "continuous_score"])
        else:
            rows = pd.DataFrame(rows)
        rows.to_parquet(prediction_path, index=False)
        rows.assign(family=family, daily_rankic=0.1).to_parquet(daily_path, index=False)
        rows.assign(family=family, seed_count=1).to_parquet(seed_path, index=False)
        selections = [{
            "outer_fold_id": fold["fold_id"], "family": family,
            **({"screening": fake_screening(fold["fold_id"])} if family == "random_forest" else {}),
        } for fold in selected_folds]
        (output_root / f"{prefix}_INNER_SELECTIONS.json").write_text(
            json.dumps({"selections": selections}), encoding="utf-8",
        )
        final_selection = [{
            "family": family,
            **({
                "screening": fake_screening("full_development_final_config"),
            } if family == "random_forest" else {}),
        }] if include_final else []
        (output_root / f"{prefix}_FINAL_CONFIG_SELECTIONS.json").write_text(
            json.dumps({"selections": final_selection}), encoding="utf-8",
        )
        (output_root / f"{prefix}_FAILURES.json").write_text(
            json.dumps({"failures": []}), encoding="utf-8",
        )
        result = {"predictions_path": str(prediction_path.resolve())}
        development.commit_task_shard(output_root, args[15], result=result)
        return result

    monkeypatch.setattr(development, "_run_predictive_cohort", fake_cohort)

    class FakeScheduler:
        def __init__(self, contract, **kwargs):
            self.events = []

        def run(self, tasks, *, event_callback=None):
            output = []
            for task in tasks:
                if event_callback:
                    event_callback("start", task, {"pid": os.getpid()})
                value = task.function(*task.args, **dict(task.kwargs or {}))
                output.append(ScheduledResult(task.task_id, task.family, value, 1, 0.0))
                if event_callback:
                    event_callback("complete", task, {"pid": os.getpid(), "attempts": 1})
            return tuple(output)

        def contract_record(self):
            return {"backend": "process", "tested": True}

    monkeypatch.setattr(scheduler_module, "ResourceScheduler", FakeScheduler)
    progress = []
    bundle = load_contract_bundle(CONFIG_DIR)
    result = run_predictive_batch(
        "nonlinear", manifest_path, fold_path, {}, feature_root=tmp_path,
        label_root=tmp_path, output_root=tmp_path / "output", business_revision="revision",
        numerical_contract={}, runtime_compute=_contract()["runtime_compute"],
        task_callback=lambda event, unit: progress.append((event, dict(unit))),
        rf_screening_contract=bundle.screening,
        rf_study_identity={"study_identity": "screened-study"},
    )
    merged = pd.read_parquet(result["predictions_path"])
    expected = [(fold["fold_id"], family) for fold in folds["outer_folds"] for family in families]
    assert list(zip(merged["fold_id"], merged["pipeline_id"], strict=True)) == expected
    assert [event for event, _ in progress].count("start") == len(families) * 3
    assert [event for event, _ in progress].count("finish") == len(families) * 3
    assert result["resource_scheduler"] == {"backend": "process", "tested": True}
    assert result["task_inventory"]["total_units"] == len(families) * 3
    assert len(result["deterministic_reduction"]["ordered_shards"]) == len(families) * 3
    assert (tmp_path / "output/execution/TASK_INVENTORY.json").is_file()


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


def test_scheduler_restores_exact_result_and_unblocks_dependency_without_dispatch() -> None:
    scheduler = ResourceScheduler(_contract(), memory_reader=lambda: 0)
    events = []
    tasks = (
        ScheduledTask(
            "restored", "raw_ridge", ResourceRequest(1, 1024**2),
            _square, (99,),
        ),
        ScheduledTask(
            "pending", "raw_ridge", ResourceRequest(1, 1024**2),
            _square, (4,), dependencies=("restored",),
        ),
    )
    restored = ScheduledResult("restored", "raw_ridge", "sealed", 0, 0.0)
    results = scheduler.run(
        tasks,
        initial_results={"restored": restored},
        event_callback=lambda *item: events.append(item),
    )

    assert [item.value for item in results] == ["sealed", 16]
    assert [item[0] for item in events].count("restore") == 1
    assert not any(
        item["event"] == "dispatch" and item["task_id"] == "restored"
        for item in scheduler.events
    )


def test_scheduler_treats_task_ids_as_opaque_not_filesystem_paths() -> None:
    scheduler = ResourceScheduler(_contract(), memory_reader=lambda: 0)
    task_id = "mode:fold/candidate?seed=20260804"
    result = scheduler.run((ScheduledTask(
        task_id, "xgboost", ResourceRequest(1, 1024**2), _square, (4,),
    ),))
    assert result[0].task_id == task_id
    assert result[0].value == 16


def test_gpu_tasks_persist_safe_backends_and_recycle_lightgbm() -> None:
    scheduler = ResourceScheduler(_contract(), memory_reader=lambda: 0)
    tasks = (
        ScheduledTask(
            "gpu-1", "xgboost", ResourceRequest(1, 1024**2, 1), _pid,
        ),
        ScheduledTask(
            "cpu", "raw_ridge", ResourceRequest(1, 1024**2, 0), _pid,
        ),
        ScheduledTask(
            "gpu-2", "xgboost", ResourceRequest(1, 1024**2, 1), _pid,
            dependencies=("gpu-1",),
        ),
        ScheduledTask(
            "gpu-other-family", "lightgbm", ResourceRequest(1, 1024**2, 1), _pid,
            dependencies=("gpu-2",),
        ),
    )
    results = scheduler.run(tasks)
    by_id = {item.task_id: item.value for item in results}
    assert by_id["gpu-1"] == by_id["gpu-2"]
    assert by_id["cpu"] != by_id["gpu-1"]
    assert by_id["gpu-other-family"] != by_id["gpu-1"]
    record = scheduler.contract_record()
    assert record["gpu_executor"] == "dedicated_single_worker_executor_per_gpu_family"
    assert record["gpu_worker_process_affinity"] == (
        "persistent_autoencoder_and_xgboost_fresh_lightgbm_per_task"
    )
    assert record["gpu_recycled_families"] == ["lightgbm"]
    assert record["gpu_persistent_families"] == [
        "ae_ridge", "raw_plus_ae_ridge", "xgboost",
    ]
    assert record["worker_death_grace_seconds"] == 5.0
    assert record["native_worker_death_policy"] == (
        "release_all_parent_leases_and_fail_closed"
    )


def test_ready_gpu_lane_reserves_host_tokens_before_higher_cost_cpu_lpt() -> None:
    scheduler = ResourceScheduler(_contract(), memory_reader=lambda: 0)
    gpu = ScheduledTask(
        "gpu", "xgboost", ResourceRequest(8, 1024**2, 1), _pid,
        estimated_cost=1.0,
    )
    cpu = tuple(
        ScheduledTask(
            f"cpu-{index:02d}", "regression_tree",
            ResourceRequest(1, 1024**2, 0), _square, (index,),
            estimated_cost=100.0,
        )
        for index in range(12)
    )
    scheduler.run((*cpu, gpu))
    events = scheduler.events
    dispatches = [item for item in events if item["event"] == "dispatch"]
    assert dispatches[0]["task_id"] == "gpu"
    gpu_complete = next(
        index for index, item in enumerate(events)
        if item["event"] == "complete" and item["task_id"] == "gpu"
    )
    cpu_in_flight = 0
    cpu_peak_while_gpu_active = 0
    for item in events[:gpu_complete]:
        if item.get("task_id", "").startswith("cpu-"):
            if item["event"] == "dispatch":
                cpu_in_flight += 1
            elif item["event"] == "complete":
                cpu_in_flight -= 1
            cpu_peak_while_gpu_active = max(cpu_peak_while_gpu_active, cpu_in_flight)
    assert 1 <= cpu_peak_while_gpu_active <= 4
    record = scheduler.contract_record()
    assert record["dispatch_priority"].startswith("gpu_lane_first")
    assert record["cross_stage_gpu_host_reservation_count"] >= 1
    assert record["gpu_starvation_prevention"].startswith("kernel_host_reservation")


def test_dependency_unlocking_reducer_uses_upward_critical_path_priority() -> None:
    scheduler = ResourceScheduler(_contract(), memory_reader=lambda: 0)
    exclusive = ResourceRequest(12, 1024**2, 0)
    tasks = (
        ScheduledTask(
            "independent", "regression_tree", exclusive, _square, (2,),
            estimated_cost=50.0,
        ),
        ScheduledTask(
            "coarse", "hist_gbrt", exclusive, _square, (3,),
            estimated_cost=0.01,
        ),
        ScheduledTask(
            "coarse-reducer", "hist_gbrt", exclusive, _square, (4,),
            estimated_cost=0.01, dependencies=("coarse",),
        ),
        ScheduledTask(
            "inner", "hist_gbrt", exclusive, _square, (5,),
            estimated_cost=100.0, dependencies=("coarse-reducer",),
        ),
    )
    scheduler.run(tasks)
    dispatched = [
        item["task_id"] for item in scheduler.events
        if item["event"] == "dispatch"
    ]
    assert dispatched == ["coarse", "coarse-reducer", "inner", "independent"]
    assert "DAG_upward_rank" in scheduler.contract_record()["dispatch_priority"]


def test_worker_read_only_context_is_initialized_once_per_process() -> None:
    scheduler = ResourceScheduler(
        _contract(), memory_reader=lambda: 0,
        worker_initializer=_initialize_worker_value, worker_initargs=(37,),
    )
    result = scheduler.run((ScheduledTask(
        "initialized", "raw_ridge", ResourceRequest(1, 1024**2),
        _worker_value,
    ),))
    assert result[0].value == 37
    assert scheduler.contract_record()[
        "worker_read_only_context_initialized_once"
    ] is True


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


def test_transient_retry_waits_for_the_frozen_backoff_without_changing_task_identity(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "attempts.json"
    scheduler = ResourceScheduler(
        _contract(), memory_reader=lambda: 0, retry_limit=2,
        retry_backoff_seconds=0.05, poll_seconds=0.001,
    )
    task = ScheduledTask(
        "immutable-io-task", "xgboost", ResourceRequest(1, 1024**2),
        _fail_once_with_timestamps, (str(marker), 11),
    )
    result = scheduler.run((task,))
    attempts = json.loads(marker.read_text(encoding="ascii"))
    assert result[0].task_id == task.task_id
    assert result[0].value == 11
    assert result[0].attempts == 2
    assert attempts[1] - attempts[0] >= 0.045
    retry = next(item for item in scheduler.events if item["event"] == "retry")
    assert retry["task_id"] == task.task_id
    assert retry["backoff_seconds"] == 0.05
    assert scheduler.contract_record()["retry_backoff_seconds"] == 0.05


def test_memory_down_throttle_only_changes_dispatch_timing() -> None:
    values = iter((93 * 1024**3, 71 * 1024**3, 0, 0, 0))
    scheduler = ResourceScheduler(
        _contract(), memory_reader=lambda: next(values, 0), poll_seconds=0.001,
    )
    task = ScheduledTask("immutable", "xgboost", ResourceRequest(1, 1024**2), _square, (5,))
    result = scheduler.run((task,))
    assert result[0].task_id == "immutable" and result[0].value == 25
    assert [item["event"] for item in scheduler.events[:2]] == ["down_throttle", "resume"]
    assert "task_id, seed, input hash" in scheduler.contract_record()["down_throttle_numeric_invariance"]


def test_cross_stage_kernel_lease_blocks_and_releases_all_three_tokens(
    tmp_path: Path, monkeypatch,
) -> None:
    if os.name == "nt":
        pytest.skip("formal global leases use POSIX flock")
    monkeypatch.setenv(GLOBAL_TOKEN_ROOT_ENV, str(tmp_path / "tokens"))
    monkeypatch.setenv(GLOBAL_CPU_CAPACITY_ENV, "1")
    monkeypatch.setenv(GLOBAL_MEMORY_CAPACITY_ENV, str(64 * 1024**2))
    monkeypatch.setenv(GLOBAL_GPU_CAPACITY_ENV, "1")
    process_context = multiprocessing.get_context("spawn")
    ready_queue = process_context.Queue()
    result_queue = process_context.Queue()
    with _GlobalTokenLease(ResourceRequest(1, 64 * 1024**2, 1)):
        child = process_context.Process(
            target=_acquire_global_lease, args=(ready_queue, result_queue),
        )
        child.start()
        # ``spawn`` imports the full test module (including pandas/sklearn)
        # before entering the helper.  The frozen server environment can take
        # more than two seconds on a cold filesystem cache; this timeout is
        # only process-startup slack and does not weaken the lease assertion.
        assert ready_queue.get(timeout=15.0) is True
        time.sleep(0.15)
        with pytest.raises(queue.Empty):
            result_queue.get_nowait()
    waited = result_queue.get(timeout=15.0)
    child.join(timeout=15.0)
    assert child.exitcode == 0
    assert waited >= 0.10


def test_cross_stage_lease_can_reject_before_executor_submission(
    tmp_path: Path, monkeypatch,
) -> None:
    if os.name == "nt":
        pytest.skip("formal global leases use POSIX flock")
    monkeypatch.setenv(GLOBAL_TOKEN_ROOT_ENV, str(tmp_path / "tokens"))
    monkeypatch.setenv(GLOBAL_CPU_CAPACITY_ENV, "1")
    monkeypatch.setenv(GLOBAL_MEMORY_CAPACITY_ENV, str(64 * 1024**2))
    monkeypatch.setenv(GLOBAL_GPU_CAPACITY_ENV, "1")
    held = _GlobalTokenLease(ResourceRequest(1, 64 * 1024**2, 1))
    contender = _GlobalTokenLease(ResourceRequest(1, 64 * 1024**2, 1))
    with held:
        started = time.monotonic()
        assert contender.try_acquire() is False
        assert time.monotonic() - started < 0.10
    assert contender.try_acquire() is True
    contender.__exit__(None, None, None)


def test_cross_stage_lease_skips_zero_request_dimensions(
    tmp_path: Path, monkeypatch,
) -> None:
    if os.name == "nt":
        pytest.skip("formal global leases use POSIX flock")
    monkeypatch.setenv(GLOBAL_TOKEN_ROOT_ENV, str(tmp_path / "tokens"))
    monkeypatch.setenv(GLOBAL_CPU_CAPACITY_ENV, "2")
    monkeypatch.setenv(GLOBAL_MEMORY_CAPACITY_ENV, str(2 * 64 * 1024**2))
    # A positive physical GPU capacity with a zero task request is the formal
    # CPU-task case. It must not touch or depend on the GPU token.
    monkeypatch.setenv(GLOBAL_GPU_CAPACITY_ENV, "1")
    first = _GlobalTokenLease(ResourceRequest(1, 64 * 1024**2, 0))
    second = _GlobalTokenLease(ResourceRequest(1, 64 * 1024**2, 0))
    assert first.try_acquire() is True
    assert second.try_acquire() is True
    assert all(
        "gpu." not in str(handle.name)
        for handle in (*first.handles, *second.handles)
    )
    first.__exit__(None, None, None)
    second.__exit__(None, None, None)


def test_cross_stage_gpu_waiter_reserves_host_capacity(
    tmp_path: Path, monkeypatch,
) -> None:
    if os.name == "nt":
        pytest.skip("formal global leases use POSIX flock")
    monkeypatch.setenv(GLOBAL_TOKEN_ROOT_ENV, str(tmp_path / "tokens"))
    monkeypatch.setenv(GLOBAL_CPU_CAPACITY_ENV, "4")
    monkeypatch.setenv(GLOBAL_MEMORY_CAPACITY_ENV, str(8 * 64 * 1024**2))
    monkeypatch.setenv(GLOBAL_GPU_CAPACITY_ENV, "1")
    with _GlobalGpuHostReservation() as reservation:
        assert reservation.ensure(3) is True
        cpu = _GlobalTokenLease(ResourceRequest(1, 64 * 1024**2, 0))
        blocked_cpu = _GlobalTokenLease(ResourceRequest(1, 64 * 1024**2, 0))
        gpu = _GlobalTokenLease(ResourceRequest(3, 64 * 1024**2, 1))
        assert cpu.try_acquire() is True
        assert blocked_cpu.try_acquire() is False
        assert gpu.try_acquire() is True
        reservation.release()
        gpu.__exit__(None, None, None)
        cpu.__exit__(None, None, None)


def test_scheduler_memoizes_same_request_global_miss_per_pass(
    monkeypatch,
) -> None:
    import algobench.ml.resource_scheduler as scheduler_module

    calls = 0

    class FakeLease:
        def __init__(self, _request) -> None:
            pass

        def try_acquire(self) -> bool:
            nonlocal calls
            calls += 1
            return calls > 1

        def __exit__(self, *_args) -> None:
            pass

    monkeypatch.setattr(scheduler_module, "_GlobalTokenLease", FakeLease)
    request = ResourceRequest(1, 64 * 1024**2, 0)
    tasks = (
        ScheduledTask("first", "regression_tree", request, _square, (2,)),
        ScheduledTask("second", "regression_tree", request, _square, (3,)),
    )
    scheduler = ResourceScheduler(
        _contract(), memory_reader=lambda: 0, poll_seconds=0.001,
    )
    results = scheduler.run(tasks)
    dispatches = [item for item in scheduler.events if item["event"] == "dispatch"]
    assert [item["task_id"] for item in dispatches] == ["first", "second"]
    assert [item.value for item in results] == [4, 9]
    assert scheduler.global_admission_miss_count == 1


def test_direct_family_lease_is_reentrant_and_scheduler_execution_suppresses_it(
    tmp_path: Path, monkeypatch,
) -> None:
    import algobench.ml.resource_scheduler as scheduler_module

    events: list[str] = []

    class FakeLease:
        def __init__(self, request) -> None:
            assert request == ResourceRequest(8, 512 * 1024**2, 1)

        @staticmethod
        def enabled() -> bool:
            return True

        def __enter__(self):
            events.append("enter")
            return self

        def __exit__(self, *_args) -> None:
            events.append("exit")

    policy = type("Policy", (), {
        "request": ResourceRequest(8, 512 * 1024**2, 1),
    })()
    monkeypatch.setattr(scheduler_module, "_GlobalTokenLease", FakeLease)
    monkeypatch.setattr(
        scheduler_module, "family_resource_policy", lambda family: policy,
    )

    with scheduler_module.global_family_lease_if_unmanaged("xgboost"):
        with scheduler_module.global_family_lease_if_unmanaged("xgboost"):
            pass
    assert events == ["enter", "exit"]

    events.clear()

    def direct_call() -> int:
        with scheduler_module.global_family_lease_if_unmanaged("xgboost"):
            return 7

    pid, value = scheduler_module._execute(
        direct_call, (), {}, str(tmp_path / "worker.pid"),
    )
    assert pid == os.getpid() and value == 7
    assert events == []
