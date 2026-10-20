from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import time

import numpy as np
import pytest


CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs"


def _delayed_value(delay: float, value: str) -> str:
    time.sleep(delay)
    return value


def _after_task_completion(marker: Path, value: str) -> str:
    deadline = time.monotonic() + 30
    while not marker.is_file():
        if time.monotonic() >= deadline:
            raise TimeoutError("peer task was not recorded as complete")
        time.sleep(0.01)
    return value


def _dates(count: int = 25) -> tuple[date, ...]:
    return tuple(date(2025, 1, 2) + timedelta(days=index) for index in range(count))


def _heads():
    from algobench.ml.gpu_execution import AEHeadSpec

    return (
        AEHeadSpec("raw-plus-1", "raw_plus_ae_ridge", 1.0, order=3),
        AEHeadSpec("ae-001", "ae_ridge", 0.01, order=0),
        AEHeadSpec("raw-plus-001", "raw_plus_ae_ridge", 0.01, order=2),
        AEHeadSpec("ae-1", "ae_ridge", 1.0, order=1),
    )


def test_ae_task_trains_and_encodes_once_for_both_families_and_all_lambdas(
    monkeypatch,
) -> None:
    torch = pytest.importorskip("torch")
    import algobench.ml.gpu_execution as execution

    class CountingEncoder(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.projection = torch.nn.Linear(127, 5, bias=False)
            torch.nn.init.constant_(self.projection.weight, 0.01)

        def forward(self, values):
            return self.projection(values)

    class FakeAutoencoder(torch.nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.encoder = CountingEncoder()

    fit_calls = 0

    def fake_fit(*args, **kwargs):
        nonlocal fit_calls
        fit_calls += 1
        return FakeAutoencoder().to(kwargs["device"]), {
            "selected_epoch": 7,
            "monitor_dates": _dates()[-20:],
            "device": kwargs["device"],
            "batch_size": 1048576,
            "deterministic_algorithms": True,
        }

    monkeypatch.setattr(execution, "fit_autoencoder", fake_fit)
    rng = np.random.default_rng(20260813)
    x = rng.normal(size=(25, 127))
    y = rng.normal(size=25)
    weight = np.linspace(0.75, 1.25, 25)
    key = execution.AEExecutionKey("outer_01:inner_02", 120, 5, 20260804)

    with execution.AutoencoderTaskCache() as cache:
        result = execution.fit_ae_head_task(
            key, _heads(), x, y, weight, _dates(), device="cpu", cache=cache,
            encoding_chunk_rows=7,
        )
        assert fit_calls == cache.fit_count == 1
        assert cache.keys == (key,)
        assert result.fit_record["selected_epoch"] == 7
        assert result.training_encode_calls == 1
        assert [head.spec.candidate_id for head in result.bundle.heads] == [
            "ae-001", "ae-1", "raw-plus-001", "raw-plus-1",
        ]
        assert len({id(head.representation) for head in result.bundle.heads}) == 1

        predictions = result.bundle.predict_all(x[:9])
        assert list(predictions) == ["ae-001", "ae-1", "raw-plus-001", "raw-plus-1"]
        assert result.bundle.representation.encode_calls == 2

        second = execution.fit_ae_head_task(
            key, _heads()[:2], x, y, weight, _dates(), device="cpu", cache=cache,
            encoding_chunk_rows=7,
        )
        assert fit_calls == cache.fit_count == 1
        assert second.training_encode_calls == 1


def test_shared_executor_matches_independent_frozen_cpu_heads() -> None:
    torch = pytest.importorskip("torch")
    from algobench.ml.gpu_execution import (
        AEExecutionKey, AEHeadSpec, AutoencoderTaskCache, fit_ae_head_task,
    )
    from algobench.ml.model_adapters import PredictiveCandidate, fit_predictive_candidate

    torch.set_num_threads(1)
    try:
        torch.set_num_interop_threads(1)
    except RuntimeError:
        pass
    rng = np.random.default_rng(20260814)
    x = rng.normal(scale=0.001, size=(25, 127))
    y = rng.normal(size=25)
    weight = np.linspace(0.75, 1.25, 25)
    prediction_x = rng.normal(scale=0.001, size=(11, 127))
    candidates = tuple(
        PredictiveCandidate(
            candidate_id=family,
            family=family,
            base_id="ae_k5",
            half_life=120,
            hyperparameters={"dimension": 5, "normalized_lambda": 0.1},
            checkpoint=None,
            order=order,
        )
        for order, family in enumerate(("ae_ridge", "raw_plus_ae_ridge"))
    )
    reference = {
        candidate.candidate_id: fit_predictive_candidate(
            candidate, x, y, weight, row_dates=_dates(), seed=20260804,
            frozen_base_row={}, ae_device="cpu",
        ).predict(prediction_x)
        for candidate in candidates
    }
    heads = tuple(
        AEHeadSpec(
            candidate.candidate_id, candidate.family,
            candidate.hyperparameters["normalized_lambda"], candidate.order,
        )
        for candidate in candidates
    )
    with AutoencoderTaskCache() as cache:
        optimized = fit_ae_head_task(
            AEExecutionKey("cpu-reference", 120, 5, 20260804),
            heads, x, y, weight, _dates(), device="cpu", cache=cache,
            encoding_chunk_rows=7,
        )
        predictions = optimized.bundle.predict_all(prediction_x)
    assert optimized.fit_record["selected_epoch"] == 1
    for candidate_id in reference:
        np.testing.assert_allclose(
            predictions[candidate_id], reference[candidate_id],
            atol=1e-7, rtol=1e-6,
        )


def test_ae_resource_metadata_is_cpu_only_after_failed_gpu_equivalence() -> None:
    from algobench.ml.gpu_execution import ae_resource_metadata

    metadata = ae_resource_metadata()
    assert metadata.device == "cpu"
    assert metadata.exclusive_lock is None
    assert metadata.request.to_dict() == {
        "cpu_tokens": 1, "memory_bytes": 8 * 1024**3, "gpu_tokens": 0,
    }
    assert metadata.max_concurrency == 1
    assert metadata.cpu_overlap_safe is False
    assert metadata.process_isolation_required is True
    assert metadata.dtype == "float32"
    assert metadata.dataloader_workers == 0


def test_existing_scheduler_admits_cpu_ae_and_reduces_in_inventory_order(tmp_path) -> None:
    from algobench.ml.contracts import load_contract_bundle
    from algobench.ml.execution_contracts import ResourceRequest
    from algobench.ml.gpu_execution import ae_resource_metadata
    from algobench.ml.resource_scheduler import ResourceScheduler, ScheduledTask

    contract = {
        "runtime_compute": load_contract_bundle(CONFIG_DIR).stages["runtime_compute"],
    }
    metadata = ae_resource_metadata()
    scheduler = ResourceScheduler(
        contract, memory_reader=lambda: 0, poll_seconds=0.002,
    )
    marker = tmp_path / "cpu-complete"
    def record(event, task, details):
        if event == "complete" and task.task_id == "cpu-second-inventory":
            marker.write_text("complete", encoding="utf-8")
    results = scheduler.run((
        ScheduledTask(
            "ae-first-inventory", "ae_ridge", metadata.request,
            _after_task_completion, (marker, "ae"), max_concurrency=metadata.max_concurrency,
        ),
        ScheduledTask(
            "cpu-second-inventory", "raw_ridge", ResourceRequest(1, 1024**2),
            _delayed_value, (0.02, "cpu"),
        ),
    ), event_callback=record)
    events = [(item["event"], item.get("task_id")) for item in scheduler.events]
    first_complete = next(index for index, item in enumerate(events) if item[0] == "complete")
    assert {task_id for event, task_id in events[:first_complete] if event == "dispatch"} == {
        "ae-first-inventory", "cpu-second-inventory",
    }
    assert events[first_complete] == ("complete", "cpu-second-inventory")
    assert [(item.task_id, item.value) for item in results] == [
        ("ae-first-inventory", "ae"),
        ("cpu-second-inventory", "cpu"),
    ]


def test_cuda_oom_fails_the_complete_task_and_invalidates_cache(monkeypatch) -> None:
    torch = pytest.importorskip("torch")
    import algobench.ml.gpu_execution as execution

    def oom(*args, **kwargs):
        raise torch.cuda.OutOfMemoryError("injected CUDA OOM")

    monkeypatch.setattr(execution, "fit_autoencoder", oom)
    key = execution.AEExecutionKey("outer_01:inner_01", 120, 5, 20260804)
    x = np.zeros((25, 127), dtype=np.float64)
    with execution.AutoencoderTaskCache() as cache:
        with pytest.raises(execution.GPUOutOfMemoryTaskError) as caught:
            execution.fit_ae_head_task(
                key, _heads(), x, np.zeros(25), np.ones(25), _dates(),
                device="cuda:0", cache=cache,
            )
        assert caught.value.task_failed is True
        assert caught.value.partial_results_published is False
        assert cache.keys == ()
        assert cache.fit_count == 0


def test_repeated_cuda_backend_is_exact_and_preserves_selected_epoch() -> None:
    torch = pytest.importorskip("torch")
    if not torch.cuda.is_available():
        pytest.skip("local CUDA backend is unavailable")
    from algobench.ml.gpu_execution import (
        AEExecutionKey, AEHeadSpec, AutoencoderTaskCache, fit_ae_head_task,
    )

    torch.set_num_threads(1)
    x = np.zeros((25, 127), dtype=np.float64)
    key = AEExecutionKey("cuda-repeat", 120, 5, 20260804)
    heads = (AEHeadSpec("ae", "ae_ridge", 0.1, order=0),)
    runs = []
    for _ in range(2):
        with AutoencoderTaskCache() as cache:
            runs.append(fit_ae_head_task(
                key, heads, x, np.zeros(25), np.ones(25), _dates(),
                device="cuda:0", cache=cache, encoding_chunk_rows=7,
            ))
    left, right = runs
    assert left.fit_record["selected_epoch"] == right.fit_record["selected_epoch"] == 1
    left_state = left.bundle.representation.model.state_dict()
    right_state = right.bundle.representation.model.state_dict()
    assert left_state.keys() == right_state.keys()
    assert all(torch.equal(left_state[name], right_state[name]) for name in left_state)
    assert np.array_equal(
        left.bundle.predict_all(x)["ae"], right.bundle.predict_all(x)["ae"],
    )
