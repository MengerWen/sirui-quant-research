from __future__ import annotations

import random
import time
from pathlib import Path

import pytest

from algobench.ml.contracts import ContractError, load_contract_bundle
from algobench.ml.artifacts import atomic_write_json
from algobench.ml.deterministic_reducer import (
    DeterministicReducer, commit_task_shard, load_task_shard,
    write_json_task_shard,
)
from algobench.ml.execution_contracts import (
    ExecutionContext, FunctionFamilyAdapter, ResourceRequest, TaskSpec,
    cohort_resource_policy,
)
from algobench.ml.resource_scheduler import ResourceScheduler, ScheduledTask
from algobench.ml.task_graph import TaskGraph


CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs"


def _value_after(delay: float, value: int) -> int:
    time.sleep(delay)
    return value


def _fail_once_with_spec(marker: str, task: TaskSpec) -> tuple[str, int, int]:
    path = Path(marker)
    if not path.exists():
        path.write_text("first attempt\n", encoding="ascii")
        raise RuntimeError("injected worker failure")
    return task.task_id, task.seed, task.order


def _contract():
    return {"runtime_compute": load_contract_bundle(CONFIG_DIR).stages["runtime_compute"]}


def _task(
    task_id: str,
    order: int,
    *,
    cost: float = 1.0,
    dependencies: tuple[str, ...] = (),
    family: str = "raw_ridge",
) -> TaskSpec:
    policy = cohort_resource_policy((family,))
    return TaskSpec(
        task_id=task_id, stage="nonlinear", family=family,
        selection_context={"kind": "outer_oof"}, outer_fold=f"outer_{order}",
        inner_fold=None, H=40, base_config={"id": f"base-{order}"},
        base_config_path="/app/config/candidates.yaml", seed=20260804,
        checkpoint_group=None, input_hashes={"dataset": "a" * 64},
        dependencies=dependencies, resource_request=policy.request,
        estimated_cost=cost, producer_revision="b" * 40,
        candidate=f"candidate-{order}", order=order,
        max_concurrency=policy.max_concurrency,
    )


def test_static_task_inventory_is_immutable_and_counted_before_launch() -> None:
    graph = TaskGraph((_task("a", 0), _task("b", 1, dependencies=("a",))))
    assert graph.total_units == 2
    assert graph.task_ids == ("a", "b")
    assert [task.task_id for task in graph.topological()] == ["a", "b"]
    assert graph.inventory_record()["total_units"] == 2
    with pytest.raises(TypeError):
        graph.task("a").input_hashes["dataset"] = "changed"  # type: ignore[index]
    with pytest.raises(ContractError, match="absent"):
        TaskGraph((_task("orphan", 0, dependencies=("missing",)),))
    with pytest.raises(ContractError, match="cycle"):
        TaskGraph((
            _task("left", 0, dependencies=("right",)),
            _task("right", 1, dependencies=("left",)),
        ))


def test_dag_ready_queue_uses_lpt_then_static_inventory_order() -> None:
    graph = TaskGraph((
        _task("short", 0, cost=1.0),
        _task("long", 1, cost=9.0),
        _task("child", 2, cost=20.0, dependencies=("short",)),
    ))
    assert [task.task_id for task in graph.ready(())] == ["long", "short"]
    assert [task.task_id for task in graph.ready(("long",))] == ["short"]
    assert [task.task_id for task in graph.ready(("long", "short"))] == ["child"]


def test_scheduler_enforces_tokens_family_limit_lpt_and_dag() -> None:
    scheduler = ResourceScheduler(
        _contract(), memory_reader=lambda: 0, poll_seconds=0.002,
        heartbeat_seconds=1.0,
    )
    memory = 40 * 1024**3  # only one such task fits the frozen 72 GiB budget.
    tasks = (
        ScheduledTask(
            "child", "custom", ResourceRequest(1, memory), _value_after, (0.01, 3),
            estimated_cost=30.0, dependencies=("parent",), max_concurrency=1,
        ),
        ScheduledTask(
            "low", "custom", ResourceRequest(1, memory), _value_after, (0.01, 1),
            estimated_cost=1.0, max_concurrency=1,
        ),
        ScheduledTask(
            "parent", "custom", ResourceRequest(1, memory), _value_after, (0.01, 2),
            estimated_cost=10.0, max_concurrency=1,
        ),
    )
    results = scheduler.run(tasks)
    assert [(item.task_id, item.value) for item in results] == [
        ("child", 3), ("low", 1), ("parent", 2),
    ]
    dispatches = [item["task_id"] for item in scheduler.events if item["event"] == "dispatch"]
    assert dispatches == ["parent", "child", "low"]
    event_pairs = [(item["event"], item.get("task_id")) for item in scheduler.events]
    assert event_pairs.index(("complete", "parent")) < event_pairs.index(("dispatch", "child"))


def test_scheduler_emits_real_heartbeat_for_active_worker() -> None:
    scheduler = ResourceScheduler(
        _contract(), memory_reader=lambda: 0, poll_seconds=0.002,
        heartbeat_seconds=0.01,
    )
    callbacks = []
    scheduler.run((
        ScheduledTask(
            "heartbeat", "custom", ResourceRequest(1, 1024**2),
            _value_after, (0.08, 7),
        ),
    ), event_callback=lambda event, task, detail: callbacks.append((event, task.task_id, dict(detail))))
    beats = [detail for event, task_id, detail in callbacks if event == "heartbeat"]
    assert beats
    assert all(item["pid"] > 0 and item["wall_seconds"] >= 0 for item in beats)


def test_retry_reuses_the_exact_pickled_taskspec_seed_and_order(tmp_path: Path) -> None:
    spec = _task("retry-spec", 7)
    scheduler = ResourceScheduler(
        _contract(), memory_reader=lambda: 0, poll_seconds=0.002,
    )
    result = scheduler.run((ScheduledTask(
        spec.task_id, spec.family, spec.resource_request,
        _fail_once_with_spec, (str(tmp_path / "fail-once"), spec),
        estimated_cost=spec.estimated_cost, dependencies=spec.dependencies,
        max_concurrency=spec.max_concurrency, task_spec=spec,
    ),))
    assert result[0].attempts == 2
    assert result[0].value == (spec.task_id, 20260804, 7)


def test_randomized_completion_reduces_only_in_inventory_order() -> None:
    graph = TaskGraph(tuple(_task(f"task-{index}", index) for index in range(8)))
    completion = list(graph.task_ids)
    random.Random(20260813).shuffle(completion)
    reducer: DeterministicReducer[str] = DeterministicReducer(graph)
    for task_id in completion:
        reducer.add(task_id, f"value:{task_id}", shard_sha256=f"hash:{task_id}")
    assert [task.task_id for task, _ in reducer.ordered_items()] == list(graph.task_ids)
    assert reducer.reduce(lambda items: [value for _, value in items]) == [
        f"value:{task_id}" for task_id in graph.task_ids
    ]


def test_atomic_task_shard_rejects_interrupted_or_changed_content(tmp_path: Path) -> None:
    task = _task("shard", 0)
    interrupted = tmp_path / "interrupted"
    interrupted.mkdir()
    (interrupted / "partial.json").write_text("{}\n", encoding="utf-8")
    with pytest.raises(ContractError, match="interrupted"):
        load_task_shard(interrupted, task)

    complete = tmp_path / "complete"
    shard = write_json_task_shard(complete, task, {"answer": 42})
    assert load_task_shard(complete, task).manifest_sha256 == shard.manifest_sha256
    (complete / "payload.json").write_text('{"answer": 43}\n', encoding="utf-8")
    with pytest.raises(ContractError, match="hash differs"):
        load_task_shard(complete, task)


def test_metadata_reducer_defers_unconsumed_score_verification(tmp_path: Path) -> None:
    task = _task("metadata-only", 0)
    root = tmp_path / "metadata-only"
    root.mkdir()
    (root / "TASK_RESULT.json").write_text('{"answer":42}\n', encoding="utf-8")
    (root / "SCORES.npz").write_bytes(b"large-score-payload")
    commit_task_shard(root, task)
    (root / "SCORES.npz").write_bytes(b"changed-score-payload")
    assert load_task_shard(
        root, task, required_files=("TASK_RESULT.json",),
    ).task_id == task.task_id
    with pytest.raises(ContractError, match="hash differs"):
        load_task_shard(root, task)


def test_stable_family_adapter_api_preserves_task_identity(tmp_path: Path) -> None:
    task = _task("adapter", 0)
    adapter = FunctionFamilyAdapter(
        "raw_ridge", lambda spec, context: (spec.task_id, context.metadata["run_id"]),
    )
    context = ExecutionContext(tmp_path / "output", tmp_path / "scratch", {"run_id": "run"})
    assert adapter.API_VERSION == "intraday_ml_family_adapter_v1"
    assert adapter.execute(task, context) == ("adapter", "run")
    with pytest.raises(ContractError, match="differs"):
        adapter.execute(_task("wrong", 0, family="xgboost"), context)


def test_atomic_json_retries_transient_permission_error(tmp_path: Path, monkeypatch) -> None:
    import algobench.ml.artifacts as artifacts

    real_replace = artifacts.os.replace
    attempts = 0

    def transient(source, target):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise PermissionError("injected transient reader")
        return real_replace(source, target)

    monkeypatch.setattr(artifacts.os, "replace", transient)
    path = tmp_path / "atomic.json"
    atomic_write_json(path, {"status": "complete"})
    assert attempts == 2
    assert path.read_text(encoding="utf-8") == '{"status":"complete"}\n'
