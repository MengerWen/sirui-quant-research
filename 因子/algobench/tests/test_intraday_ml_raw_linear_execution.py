from __future__ import annotations

import random
from pathlib import Path

import numpy as np
import pytest
from threadpoolctl import threadpool_limits

from algobench.ml import development, raw_linear_execution, raw_linear_tasks
from algobench.ml.contracts import ContractError, load_contract_bundle
from algobench.ml.development import RawLinearCandidate, render_raw_linear_candidates
from algobench.ml.linear_models import (
    CoordinateDescentCandidateFailure,
    CoordinateDescentPathResult,
    ELASTIC_FRACTIONS,
    ELASTIC_L1_RATIOS,
    LASSO_FRACTIONS,
    RIDGE_LAMBDAS,
    LinearFit,
    fit_coordinate_descent_path_candidates,
    fit_weighted_ridge_path,
)
from algobench.ml.raw_linear_execution import (
    RawLinearExecutionAdapter,
    RawLinearRefitInput,
    _open_read_only_with_retry,
    build_raw_linear_refit_plan,
    build_raw_linear_selection_plan,
    reduce_raw_linear_outputs,
    reduce_raw_linear_refits,
    select_raw_linear_scores,
)
from algobench.ml.raw_linear_tasks import (
    RawLinearCandidateEvaluation,
    RawLinearCandidateSpec,
    RawLinearContextInput,
    RawLinearFoldInput,
    RawLinearTaskFailure,
    RawLinearTaskOutput,
    RawLinearValidationDay,
    execute_raw_linear_task,
)


CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs"


def test_array_pin_retries_transient_storage_open_with_frozen_identity(
    tmp_path: Path, monkeypatch,
) -> None:
    path = tmp_path / ("a" * 64 + ".npy")
    path.write_bytes(b"immutable")
    original_open = Path.open
    attempts = 0

    def transient_open(self, *args, **kwargs):
        nonlocal attempts
        if self == path and args == ("rb",):
            attempts += 1
            if attempts == 1:
                raise OSError(5, "injected transient storage read failure")
        return original_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", transient_open)
    events: list[dict[str, object]] = []
    with _open_read_only_with_retry(
        path, retry_limit=2, retry_backoff_seconds=0.001, events=events,
    ) as handle:
        assert handle.read() == b"immutable"
    assert attempts == 2
    assert events == [{
        "event": "array_pin_retry", "artifact_id": "a" * 64,
        "attempt": 2, "backoff_seconds": 0.001,
    }]


def test_adapter_validates_large_array_inventory_with_one_parent_fd_at_a_time(
    tmp_path: Path, monkeypatch,
) -> None:
    plan = build_raw_linear_selection_plan(
        (_context("outer_01"),), _candidates(), array_root=tmp_path / "arrays",
        producer_revision="a" * 40, input_hashes={"dataset": "b" * 64},
    )
    original_open = raw_linear_execution._open_read_only_with_retry
    active = 0
    peak = 0

    class TrackedHandle:
        def __init__(self, handle) -> None:
            self.handle = handle

        def __enter__(self):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            return self.handle

        def __exit__(self, exc_type, exc, traceback) -> None:
            nonlocal active
            try:
                self.handle.close()
            finally:
                active -= 1

    def tracked_open(path, **kwargs):
        return TrackedHandle(original_open(path, **kwargs))

    monkeypatch.setattr(raw_linear_execution, "_open_read_only_with_retry", tracked_open)
    monkeypatch.setattr(raw_linear_execution.ResourceScheduler, "run", lambda *_args, **_kwargs: ())
    adapter = RawLinearExecutionAdapter(
        load_contract_bundle(CONFIG_DIR).stages["runtime_compute"], worker_count=2,
        retry_limit=2, retry_backoff_seconds=0.001,
    )
    run = adapter.execute(plan)

    assert len(raw_linear_execution._plan_array_paths(plan)) > 1
    assert peak == 1
    assert active == 0
    assert run.inventory["array_access_contract"] == "sequential_preflight_then_worker_scoped_mmap"


def _deterministic_contract_failure(payload):
    if payload.task.order == 0:
        attempts = payload.array_root / "contract-error-attempts"
        attempts.write_text(attempts.read_text() + "x" if attempts.exists() else "x")
        raise ContractError("deterministic schema/hash failure")
    return execute_raw_linear_task(payload)


def _fixture(seed: int = 20260813) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    rng = np.random.default_rng(seed)
    x = np.ascontiguousarray(rng.normal(size=(1200, 7)))
    beta = np.array([0.8, -0.5, 0.0, 0.2, 0.0, 0.1, -0.05])
    weight = np.exp(np.linspace(-0.5, 0.5, x.shape[0]))
    weight /= weight.mean()
    y = 1.7 + x @ beta + rng.normal(scale=0.08, size=x.shape[0])
    return x, y, weight


def _candidates(half_life: int = 120) -> tuple[RawLinearCandidate, ...]:
    all_candidates = render_raw_linear_candidates(
        load_contract_bundle(CONFIG_DIR).candidates, "feature-hash",
    )
    return tuple(item for item in all_candidates if item.half_life == half_life)


def _context(
    context_id: str,
    *,
    kind: str = "outer_oof",
    outer_fold: str | None = "outer_01",
    fold_count: int = 1,
    second_weight: bool = False,
) -> RawLinearContextInput:
    x, y, weight = _fixture()
    validation = tuple(
        RawLinearValidationDay(
            value=f"2025-01-{index + 2:02d}",
            features=x[:1000].copy(),
            raw_return=(x[:1000] @ np.arange(1, 8, dtype=np.float64) + index),
            evaluation_mask=np.ones(1000, dtype=bool),
            data_valid=True,
        )
        for index in range(5)
    )
    weights = {120: weight}
    if second_weight:
        changed = weight.copy()
        changed[0] = np.nextafter(changed[0], np.inf)
        weights[60] = changed
    return RawLinearContextInput(
        context_id=context_id,
        kind=kind,
        outer_fold=outer_fold,
        folds=tuple(
            RawLinearFoldInput(
                inner_fold=f"inner_{index + 1:02d}", x=x, y=y,
                weights=weights, validation_days=validation,
            )
            for index in range(fold_count)
        ),
    )


def _fail_once_then_execute(payload):
    marker = payload.x.path.parent / f"retry-{payload.task.task_id}"
    try:
        marker.touch(exist_ok=False)
    except FileExistsError:
        return execute_raw_linear_task(payload)
    raise RuntimeError("injected transient raw-linear worker failure")


def _assert_fit_exact(observed: LinearFit, expected: LinearFit, x: np.ndarray) -> None:
    assert np.array_equal(observed.coefficient, expected.coefficient)
    assert observed.intercept == expected.intercept
    assert observed.normalized_lambda == expected.normalized_lambda
    assert observed.raw_alpha == expected.raw_alpha
    assert observed.iterations == expected.iterations
    assert observed.dual_gap == expected.dual_gap
    assert observed.nonzero_count == expected.nonzero_count
    assert np.array_equal(observed.predict(x[:50]), expected.predict(x[:50]))


def test_raw_linear_inventory_is_static_real_and_path_granularity_is_frozen(tmp_path: Path) -> None:
    plan = build_raw_linear_selection_plan(
        (_context("outer_01", fold_count=2), _context(
            "full_development", kind="full_development", outer_fold=None,
        )),
        _candidates(), array_root=tmp_path / "arrays",
        producer_revision="a" * 40, input_hashes={"dataset": "b" * 64},
    )
    inventory = plan.inventory_record()
    assert inventory["static"] is True
    assert inventory["total_units"] == 15  # 3 folds * (Ridge + Lasso + 3 Elastic Net paths)
    assert inventory["context_units"] == {"outer_01": 10, "full_development": 5}
    assert [task.family for task in plan.graph.tasks[:5]] == [
        "raw_ridge", "raw_lasso", "raw_elastic_net", "raw_elastic_net", "raw_elastic_net",
    ]
    assert [plan.payloads[task.task_id].l1_ratio for task in plan.graph.tasks[2:5]] == [0.1, 0.5, 0.9]
    assert all(task.inner_fold is not None for task in plan.graph.tasks)
    assert all(plan.payloads[task.task_id].path_is_strong_to_weak for task in plan.graph.tasks)


def test_one_worker_adapter_is_bitwise_exact_to_legacy_serial_and_selects_same_ids(tmp_path: Path) -> None:
    candidates = _candidates()
    context = _context("outer_01")
    plan = build_raw_linear_selection_plan(
        (context,), candidates, array_root=tmp_path / "arrays",
        producer_revision="a" * 40, input_hashes={"dataset": "b" * 64},
    )
    adapter = RawLinearExecutionAdapter(
        load_contract_bundle(CONFIG_DIR).stages["runtime_compute"], worker_count=1,
    )
    with threadpool_limits(limits=1):
        run = adapter.execute(plan)
        scores = reduce_raw_linear_outputs(plan, run.outputs)
        selected = select_raw_linear_scores(scores, candidates, development._select_family)

        x, y, weight = _fixture()
        expected: dict[str, LinearFit] = {}
        ridge_candidates = [item for item in candidates if item.family == "raw_ridge"]
        for item, fit in zip(
            sorted(ridge_candidates, key=lambda value: float(value.hyperparameters["normalized_lambda"]), reverse=True),
            fit_weighted_ridge_path(x, y, weight, normalized_lambdas=RIDGE_LAMBDAS), strict=True,
        ):
            expected[item.candidate_id] = fit
        lasso = fit_coordinate_descent_path_candidates(
            x, y, weight, family="raw_lasso", fractions=LASSO_FRACTIONS,
        )
        lasso_lookup = {
            float(item.hyperparameters["lambda_max_fraction"]): item
            for item in candidates if item.family == "raw_lasso"
        }
        expected.update({lasso_lookup[fraction].candidate_id: fit for fraction, fit in lasso.fits if fraction in lasso_lookup})
        for ratio in ELASTIC_L1_RATIOS:
            result = fit_coordinate_descent_path_candidates(
                x, y, weight, family="raw_elastic_net", fractions=ELASTIC_FRACTIONS,
                l1_ratio=ratio,
            )
            lookup = {
                float(item.hyperparameters["lambda_max_fraction"]): item
                for item in candidates
                if item.family == "raw_elastic_net" and float(item.hyperparameters["l1_ratio"]) == ratio
            }
            expected.update({lookup[fraction].candidate_id: fit for fraction, fit in result.fits})

    observed = {
        evaluation.candidate_id: evaluation.fit
        for output in run.outputs for evaluation in output.evaluations
    }
    assert set(observed) == set(expected)
    for candidate_id in expected:
        _assert_fit_exact(observed[candidate_id], expected[candidate_id], x)

    legacy_selected = {}
    context_scores = scores.contexts[0]
    for family in ("raw_ridge", "raw_lasso", "raw_elastic_net"):
        subset = [item for item in candidates if item.family == family]
        chosen, _ = development._select_family(
            subset,
            {item.candidate_id: context_scores.daily[item.candidate_id] for item in subset},
            context_scores.nonzero,
        )
        legacy_selected[family] = chosen.candidate_id
    assert dict(selected.contexts[0].selected_candidate_ids) == legacy_selected
    assert run.library_threads == 1


def test_exact_sufficient_statistics_reuse_requires_bitwise_identical_inputs(tmp_path: Path) -> None:
    plan = build_raw_linear_selection_plan(
        (_context("outer_01", second_weight=True),),
        tuple(item for H in (120, 60) for item in _candidates(H)),
        array_root=tmp_path / "arrays", producer_revision="a" * 40,
        input_hashes={"dataset": "b" * 64},
    )
    coordinate = [payload for payload in plan.payloads.values() if payload.precomputed is not None]
    by_H: dict[int, set[str]] = {}
    for payload in coordinate:
        by_H.setdefault(payload.task.H, set()).add(payload.precomputed.statistics_key)
    assert len(by_H[120]) == 1
    assert len(by_H[60]) == 1
    assert by_H[120] != by_H[60]
    assert plan.design_reuse_record["reuse_rule"] == "exact_dtype_shape_order_and_bytes"
    assert plan.design_reuse_record["transformed_design_materialization_count"] == 0
    assert plan.design_reuse_record["unique_sufficient_statistics_count"] == 2


def test_randomized_completion_reduces_to_same_scores_failures_and_selection(tmp_path: Path) -> None:
    candidates = _candidates()
    plan = build_raw_linear_selection_plan(
        (_context("outer_01"),), candidates, array_root=tmp_path / "arrays",
        producer_revision="a" * 40, input_hashes={"dataset": "b" * 64},
    )
    adapter = RawLinearExecutionAdapter(
        load_contract_bundle(CONFIG_DIR).stages["runtime_compute"], worker_count=2,
    )
    run = adapter.execute(plan)
    shuffled = list(run.outputs)
    random.Random(20260813).shuffle(shuffled)
    first = reduce_raw_linear_outputs(plan, run.outputs)
    second = reduce_raw_linear_outputs(plan, shuffled)
    assert first == second
    assert select_raw_linear_scores(first, candidates, development._select_family) == select_raw_linear_scores(
        second, candidates, development._select_family,
    )


def test_retry_reuses_static_task_identity_and_produces_exact_result(tmp_path: Path) -> None:
    candidates = _candidates()
    plan = build_raw_linear_selection_plan(
        (_context("outer_01"),), candidates, array_root=tmp_path / "arrays",
        producer_revision="a" * 40, input_hashes={"dataset": "b" * 64},
    )
    adapter = RawLinearExecutionAdapter(
        load_contract_bundle(CONFIG_DIR).stages["runtime_compute"], worker_count=2,
        retry_limit=1,
    )
    retried = adapter.execute(plan, worker=_fail_once_then_execute)
    reference = adapter.execute(plan)
    assert retried.outputs == reference.outputs
    assert set(retried.attempts.values()) == {2}
    assert [item.task_id for item in retried.outputs] == list(plan.graph.task_ids)


def test_contract_error_is_not_retried(tmp_path: Path) -> None:
    candidates = _candidates()
    plan = build_raw_linear_selection_plan(
        (_context("outer_01"),), candidates, array_root=tmp_path / "arrays",
        producer_revision="a" * 40, input_hashes={"dataset": "b" * 64},
    )
    adapter = RawLinearExecutionAdapter(
        load_contract_bundle(CONFIG_DIR).stages["runtime_compute"], worker_count=2,
        retry_limit=2,
    )
    with pytest.raises(ContractError, match="deterministic schema/hash failure"):
        adapter.execute(plan, worker=_deterministic_contract_failure)
    assert (tmp_path / "arrays/contract-error-attempts").read_text() == "x"


def test_convergence_repair_keeps_strong_candidate_and_does_not_drop_it_on_later_fold(tmp_path: Path) -> None:
    candidates = _candidates()
    plan = build_raw_linear_selection_plan(
        (_context("outer_01", fold_count=2),), candidates,
        array_root=tmp_path / "arrays", producer_revision="a" * 40,
        input_hashes={"dataset": "b" * 64},
    )
    elastic_tasks = [
        task for task in plan.graph.tasks
        if task.family == "raw_elastic_net" and plan.payloads[task.task_id].l1_ratio == 0.1
    ]
    strong, weak = plan.payloads[elastic_tasks[0].task_id].candidates[0], plan.payloads[elastic_tasks[0].task_id].candidates[-1]
    fit = LinearFit(
        family="raw_elastic_net", coefficient=np.ones(7), intercept=0.0,
        normalized_lambda=0.3, raw_alpha=0.3, converged=True, iterations=10,
        dual_gap=1e-9, residual=None, nonzero_count=7,
    )
    replacements = {}
    for task in elastic_tasks:
        replacements[task.task_id] = RawLinearTaskOutput(
            task_id=task.task_id,
            evaluations=(RawLinearCandidateEvaluation(strong.candidate_id, fit, (0.2, 0.3)),),
            failures=(RawLinearTaskFailure(
                candidate_ids=(weak.candidate_id,), error_type="ContractError",
                error="coordinate descent did not satisfy convergence contract",
            ),),
        )
    outputs = [
        replacements.get(task.task_id, execute_raw_linear_task(plan.payloads[task.task_id]))
        for task in plan.graph.tasks
    ]
    scores = reduce_raw_linear_outputs(plan, outputs)
    context_scores = scores.contexts[0]
    assert strong.candidate_id not in context_scores.failed_candidate_ids
    assert context_scores.daily[strong.candidate_id] == (0.2, 0.3, 0.2, 0.3)
    assert [item.candidate_id for item in context_scores.failures].count(weak.candidate_id) == 1
    assert all(weak in plan.payloads[task.task_id].candidates for task in elastic_tasks)


def test_lasso_diagnostic_failure_still_invalidates_the_complete_H_path(tmp_path: Path, monkeypatch) -> None:
    plan = build_raw_linear_selection_plan(
        (_context("outer_01"),), _candidates(), array_root=tmp_path / "arrays",
        producer_revision="a" * 40, input_hashes={"dataset": "b" * 64},
    )
    lasso_task = next(task for task in plan.graph.tasks if task.family == "raw_lasso")

    def failed_diagnostic(*_args, **_kwargs):
        return CoordinateDescentPathResult((), (
            CoordinateDescentCandidateFailure(1.0, 50_000, 1e-4, "diagnostic failed"),
        ))

    monkeypatch.setattr(raw_linear_tasks, "fit_coordinate_descent_path_candidates", failed_diagnostic)
    output = execute_raw_linear_task(plan.payloads[lasso_task.task_id])
    assert not output.evaluations
    assert output.diagnostic_failure is True
    assert output.failures[0].candidate_ids == tuple(
        item.candidate_id for item in plan.payloads[lasso_task.task_id].candidates
    )


def test_outer_refit_plan_requires_completed_selection_and_carries_its_hash(tmp_path: Path) -> None:
    candidates = _candidates()
    context = _context("outer_01")
    selection_plan = build_raw_linear_selection_plan(
        (context,), candidates, array_root=tmp_path / "selection-arrays",
        producer_revision="a" * 40, input_hashes={"dataset": "b" * 64},
    )
    adapter = RawLinearExecutionAdapter(
        load_contract_bundle(CONFIG_DIR).stages["runtime_compute"], worker_count=1,
    )
    selection = select_raw_linear_scores(
        reduce_raw_linear_outputs(selection_plan, adapter.execute(selection_plan).outputs),
        candidates, development._select_family,
    ).contexts[0]
    x, y, weight = _fixture()
    refit_plan = build_raw_linear_refit_plan((RawLinearRefitInput(
        context_id="outer_01_refit", outer_fold="outer_01", x=x, y=y,
        weights={120: weight}, selection=selection,
    ),), array_root=tmp_path / "refit-arrays", producer_revision="a" * 40,
        input_hashes={"dataset": "b" * 64})
    assert refit_plan.graph.total_units == 3
    assert all(task.inner_fold is None for task in refit_plan.graph.tasks)
    assert all(task.input_hashes["selection"] == selection.selection_logical_hash for task in refit_plan.graph.tasks)
    assert {payload.candidates[0].candidate_id for payload in refit_plan.payloads.values()} == set(
        selection.selected_candidate_ids.values()
    )
    refits = reduce_raw_linear_refits(refit_plan, adapter.execute(refit_plan).outputs)
    assert set(refits.fits["outer_01_refit"]) == {
        "raw_ridge", "raw_lasso", "raw_elastic_net",
    }
    for candidate in selection.selected:
        observed = refits.fits["outer_01_refit"][candidate.family]
        if candidate.family == "raw_ridge":
            expected = fit_weighted_ridge_path(
                x, y, weight,
                normalized_lambdas=(float(candidate.hyperparameters["normalized_lambda"]),),
            )[0]
        elif candidate.family == "raw_lasso":
            expected = fit_coordinate_descent_path_candidates(
                x, y, weight, family="raw_lasso",
                fractions=(1.0, float(candidate.hyperparameters["lambda_max_fraction"])),
            ).fits[-1][1]
        else:
            expected = fit_coordinate_descent_path_candidates(
                x, y, weight, family="raw_elastic_net",
                fractions=(float(candidate.hyperparameters["lambda_max_fraction"]),),
                l1_ratio=float(candidate.hyperparameters["l1_ratio"]),
            ).fits[0][1]
        _assert_fit_exact(observed, expected, x)


def test_candidate_adapter_snapshot_preserves_ids_orders_and_hyperparameters() -> None:
    source = _candidates()[0]
    snapshot = RawLinearCandidateSpec.from_candidate(source)
    assert snapshot.candidate_id == source.candidate_id
    assert snapshot.family == source.family
    assert snapshot.half_life == source.half_life
    assert dict(snapshot.hyperparameters) == dict(source.hyperparameters)
    assert snapshot.order == source.order
