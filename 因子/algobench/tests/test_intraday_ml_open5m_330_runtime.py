"""Task-state and runtime-scheduling tests for the 330-factor study."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_candidates import build_candidate_manifest
from algobench.ml.open5m_330_contract import (
    DEFAULT_CONFIG_PATH,
    load_open5m_330_contract,
)
from algobench.ml.open5m_330_runtime import (
    AdmissionController,
    GIB,
    RUNTIME_TUNABLE,
    STATE_COMPLETE,
    STATE_FAILED,
    STATE_PENDING,
    STATE_RUNNING,
    TaskIdentity,
    TaskStore,
    assert_runtime_change_is_legal,
    backend_identity_string,
    build_runtime_config,
    development_task_identities,
    directory_bytes,
    filesystem_snapshot,
    mechanical_projection,
    resource_snapshot,
    final_refit_task_identities,
    frozen_test_task_identities,
)


@pytest.fixture(scope="module")
def contract():
    return load_open5m_330_contract(DEFAULT_CONFIG_PATH)


@pytest.fixture(scope="module")
def manifest(contract):
    return build_candidate_manifest(contract)


def _identity(**overrides) -> TaskIdentity:
    base = dict(
        stage="development", candidate_id="c330-abc", fold_id="fold_2024-07",
        seed=20260918, backend_identity="b" * 64, contract_hash="c" * 64,
        input_hash="i" * 64, candidate_hash="m" * 64,
    )
    base.update(overrides)
    return TaskIdentity(**base)


def _receipt(directory: Path) -> dict:
    (directory / "model.txt").write_text("tree", encoding="utf-8")
    (directory / "metrics.parquet").write_bytes(b"metrics")
    return {
        "model_path": "model.txt",
        "metrics_path": "metrics.parquet",
        "effective_parameters": {"device_type": "cpu", "num_leaves": 31},
        "timing": {"train_seconds": 1.0, "evaluation_seconds": 0.2},
        "validator": {"passed": True, "checks": ["rounds", "identity"]},
    }


# --------------------------------------------------------------------------
# Task identity
# --------------------------------------------------------------------------

def test_task_identity_excludes_runtime_fields() -> None:
    identity = _identity()
    payload = identity.payload()
    assert set(payload) == {
        "stage", "candidate_id", "fold_id", "seed", "backend_identity",
        "contract_hash", "input_hash", "candidate_hash", "selection_hash",
    }
    assert "num_threads" not in payload and "worker" not in json.dumps(payload)
    assert len(identity.key()) == 64
    assert _identity().key() == identity.key()
    for field, value in (
        ("candidate_id", "c330-xyz"), ("fold_id", "fold_2024-08"),
        ("seed", 1), ("backend_identity", "z" * 64), ("contract_hash", "d" * 64),
        ("input_hash", "j" * 64), ("candidate_hash", "n" * 64), ("stage", "test"),
    ):
        assert _identity(**{field: value}).key() != identity.key()


def test_round_checkpoints_do_not_create_new_tasks(tmp_path) -> None:
    """Round 500 and round 2000 belong to the same fit, not to two candidates."""

    store = TaskStore(tmp_path)
    identity = _identity()
    directory = store.begin(identity)
    store.complete(identity, {
        **_receipt(directory),
        "selected_iteration_candidates": [500, 1000, 2000],
    })
    receipt = store.receipt(identity)
    assert receipt["task_key"] == identity.key()
    assert receipt["selected_iteration_candidates"] == [500, 1000, 2000]


def test_backend_identity_tracks_the_lightgbm_version(contract) -> None:
    first = backend_identity_string(contract, "4.7.0")
    assert first != backend_identity_string(contract, "4.6.0")
    assert first == backend_identity_string(contract, "4.7.0")


# --------------------------------------------------------------------------
# State machine
# --------------------------------------------------------------------------

def test_state_machine_allows_only_the_declared_transitions(tmp_path) -> None:
    store = TaskStore(tmp_path)
    identity = _identity()
    assert store.state(identity) == STATE_PENDING
    with pytest.raises(ContractError):
        store.complete(identity, {})
    with pytest.raises(ContractError):
        store.fail(identity, error="never started")

    directory = store.begin(identity)
    assert store.state(identity) == STATE_RUNNING
    with pytest.raises(ContractError):
        store.begin(identity)

    store.complete(identity, _receipt(directory))
    assert store.state(identity) == STATE_COMPLETE
    with pytest.raises(ContractError):
        store.begin(identity)
    with pytest.raises(ContractError):
        store.fail(identity, error="too late")


def test_failed_tasks_may_be_retried_and_keep_their_evidence(tmp_path) -> None:
    store = TaskStore(tmp_path)
    identity = _identity()
    store.begin(identity)
    store.fail(identity, error="lightgbm refused huber alpha", input_hash_seen="i" * 64)
    assert store.state(identity) == STATE_FAILED
    failure = json.loads(
        (identity.directory(tmp_path) / "failure.json").read_text(encoding="utf-8")
    )
    assert failure["error"].startswith("lightgbm refused")
    assert failure["candidate_id"] == identity.candidate_id
    directory = store.begin(identity)
    assert store.state(identity) == STATE_RUNNING
    store.complete(identity, _receipt(directory))
    assert store.state(identity) == STATE_COMPLETE


def test_a_partial_directory_is_never_complete(tmp_path) -> None:
    store = TaskStore(tmp_path)
    identity = _identity()
    directory = store.begin(identity)
    receipt = _receipt(directory)
    receipt.pop("validator")
    with pytest.raises(ContractError):
        store.complete(identity, receipt)
    assert store.state(identity) == STATE_RUNNING

    directory2 = store.begin(_identity(fold_id="fold_2024-08"))
    incomplete = _receipt(directory2)
    (directory2 / "model.txt").unlink()
    with pytest.raises(ContractError):
        store.complete(_identity(fold_id="fold_2024-08"), incomplete)


def test_a_crashed_run_marker_can_be_discarded_but_a_receipt_cannot(tmp_path) -> None:
    store = TaskStore(tmp_path)
    identity = _identity()
    store.begin(identity)
    store.discard_incomplete(identity)
    assert store.state(identity) == STATE_PENDING
    directory = store.begin(identity)
    store.complete(identity, _receipt(directory))
    with pytest.raises(ContractError):
        store.discard_incomplete(identity)


# --------------------------------------------------------------------------
# Reuse
# --------------------------------------------------------------------------

def test_reuse_requires_an_exact_identity_match(tmp_path) -> None:
    store = TaskStore(tmp_path)
    identity = _identity()
    directory = store.begin(identity)
    store.complete(identity, _receipt(directory))
    assert store.reusable(identity) is True
    for field, value in (
        ("contract_hash", "d" * 64), ("input_hash", "j" * 64),
        ("candidate_hash", "n" * 64), ("backend_identity", "z" * 64),
        ("seed", 7),
    ):
        moved = _identity(**{field: value})
        # A different identity lands in the same directory only when the
        # directory key is unchanged, so the receipt comparison must catch it.
        assert store.reusable(moved) is False


def test_a_corrupt_receipt_is_not_reusable(tmp_path) -> None:
    store = TaskStore(tmp_path)
    identity = _identity()
    directory = store.begin(identity)
    store.complete(identity, _receipt(directory))
    (directory / "receipt.json").write_text("{not json", encoding="utf-8")
    assert store.reusable(identity) is False


def test_a_receipt_pointing_at_a_deleted_model_is_not_reusable(tmp_path) -> None:
    store = TaskStore(tmp_path)
    identity = _identity()
    directory = store.begin(identity)
    store.complete(identity, _receipt(directory))
    (directory / "model.txt").unlink()
    assert store.reusable(identity) is False


def test_repeated_starts_are_idempotent_for_completed_work(tmp_path) -> None:
    store = TaskStore(tmp_path)
    identities = [_identity(fold_id=f"fold_2024-{month:02d}") for month in (7, 8, 9)]
    for identity in identities[:2]:
        directory = store.begin(identity)
        store.complete(identity, _receipt(directory))
    remaining = [item for item in identities if not store.reusable(item)]
    assert [item.fold_id for item in remaining] == ["fold_2024-09"]


# --------------------------------------------------------------------------
# Coverage and failure reporting
# --------------------------------------------------------------------------

def test_summary_reports_an_incomplete_run(tmp_path) -> None:
    store = TaskStore(tmp_path)
    identities = [_identity(fold_id=f"fold_2024-{month:02d}") for month in (7, 8, 9)]
    directory = store.begin(identities[0])
    store.complete(identities[0], _receipt(directory))
    store.begin(identities[1])
    store.fail(identities[1], error="day failed the valid-label floor")
    summary = store.summarize(identities)
    assert summary["expected"] == 3
    assert summary["completed"] == 1
    assert summary["failed"] == 1
    assert summary["pending"] == 1
    assert summary["complete_business_run"] is False
    assert summary["failures"][0]["error"].startswith("day failed")


def test_orphan_directories_are_reported(tmp_path) -> None:
    store = TaskStore(tmp_path)
    identity = _identity()
    directory = store.begin(identity)
    store.complete(identity, _receipt(directory))
    stray = tmp_path / "development" / "c330-stale" / "fold_2024-07"
    stray.mkdir(parents=True)
    (stray / "receipt.json").write_text("{}", encoding="utf-8")
    orphans = store.orphan_directories([identity])
    assert len(orphans) == 1 and "c330-stale" in orphans[0]
    assert store.orphan_directories([identity, _identity(candidate_id="c330-stale")]) == []


def test_development_and_test_cover_every_candidate(contract, manifest) -> None:
    folds = [f"fold_{month}" for month in (
        "2024-07", "2024-08", "2024-09", "2024-10", "2024-11", "2024-12",
        "2025-01", "2025-02", "2025-03", "2025-04", "2025-05", "2025-06",
        "2025-07", "2025-08", "2025-09",
    )]
    development = development_task_identities(
        contract, manifest, folds, input_hash="i" * 64, backend_identity="b" * 64,
    )
    # Tasks are method groups crossed with trees, not raw candidates.
    groups = manifest["counts"]["method_group_count"]
    trees = manifest["counts"]["tree_candidate_count"]
    assert len(development) == groups * trees * 15
    assert len(development) == manifest["counts"]["development_task_count"]
    assert len({item.key() for item in development}) == len(development)
    assert len({item.candidate_id for item in development}) == groups * trees

    selection = [
        {"strategy_result_id": row["strategy_result_id"],
         "tree_id": manifest["tree_candidates"][0]["tree_id"],
         "method_id": "+".join(row["method_ids"]), "selected_iteration": 100}
        for row in manifest["strategy_results"]
    ]
    refits = final_refit_task_identities(
        contract, manifest, selection,
        input_hash="i" * 64, backend_identity="b" * 64,
    )
    # One training run per selected model, pairs counted twice.
    assert len(refits) == manifest["counts"]["final_refit_count"] == 238
    assert {item.stage for item in refits} == {"final_refit"}
    assert len({item.key() for item in refits}) == len(refits)

    scored = frozen_test_task_identities(
        contract, manifest, selection,
        input_hash="i" * 64, backend_identity="b" * 64,
    )
    # One Test task per strategy result, and a joint result scores both legs.
    assert len(scored) == manifest["counts"]["test_prediction_task_count"] == 231
    assert {item.stage for item in scored} == {"test"}
    assert {item.fold_id for item in scored} == {"test_full_range"}

    with pytest.raises(ContractError):
        development_task_identities(
            contract, manifest, folds[:14], input_hash="i" * 64,
            backend_identity="b" * 64,
        )
    for builder in (final_refit_task_identities, frozen_test_task_identities):
        with pytest.raises(ContractError):
            builder(
                contract, manifest,
                [{"strategy_result_id": "not-a-real-result",
                  "tree_id": "t", "method_id": "m"}],
                input_hash="i" * 64, backend_identity="b" * 64,
            )


# --------------------------------------------------------------------------
# Runtime configuration and admission
# --------------------------------------------------------------------------

def test_runtime_topologies_hold_total_threads_constant(contract) -> None:
    for topology in contract.execution.resource_topologies:
        assert topology.total_threads == 16
    config = build_runtime_config(
        contract, "4x4", available_cpus=16, cache_budget_bytes=8 * GIB,
    )
    assert config.concurrent_tasks == 4 and config.threads_per_task == 4
    with pytest.raises(ContractError):
        build_runtime_config(
            contract, "3x5", available_cpus=16, cache_budget_bytes=GIB,
        )


def test_runtime_config_rescales_when_the_cpu_count_differs(contract) -> None:
    config = build_runtime_config(
        contract, "2x8", available_cpus=8, cache_budget_bytes=GIB,
    )
    assert config.concurrent_tasks == 2 and config.threads_per_task == 4
    unchanged = build_runtime_config(
        contract, "2x8", available_cpus=32, cache_budget_bytes=GIB,
    )
    assert unchanged.threads_per_task == 8


def test_runtime_tuning_cannot_touch_research_fields(contract) -> None:
    before = {
        "topology_id": "4x4", "concurrent_tasks": 4, "threads_per_task": 4,
        "cache_budget_bytes": GIB, "prefetch_depth": 1, "publish_batch": 64,
        "seed": 20260918, "folds": 15,
    }
    after = dict(before)
    after.update({"concurrent_tasks": 2, "threads_per_task": 8, "prefetch_depth": 2})
    assert_runtime_change_is_legal(contract, before, after)
    assert RUNTIME_TUNABLE == {
        "concurrent_tasks", "threads_per_task", "cache_budget_bytes",
        "prefetch_depth", "publish_batch",
    }
    for field, value in (("seed", 1), ("folds", 10)):
        illegal = dict(before)
        illegal[field] = value
        with pytest.raises(ContractError):
            assert_runtime_change_is_legal(contract, before, illegal)


def test_admission_throttles_down_instead_of_breaching_the_guard() -> None:
    controller = AdmissionController(
        guard_bytes=100 * GIB, reserve_bytes=20 * GIB,
        peak_task_bytes=10 * GIB, cache_budget_bytes=10 * GIB,
        max_concurrent_tasks=8,
    )
    assert controller.safe_slots(hot_root_bytes=0) == 7
    # A hot cache that overruns its budget eats into the admission budget.
    assert controller.safe_slots(hot_root_bytes=40 * GIB) == 3
    assert controller.safe_slots(hot_root_bytes=90 * GIB) == 0
    admitted = 0
    while controller.admit(hot_root_bytes=40 * GIB):
        admitted += 1
    assert admitted == 3
    assert controller.throttle_events
    controller.release()
    assert controller.admit(hot_root_bytes=40 * GIB) is True


def test_admission_never_admits_when_the_cache_fills_the_guard() -> None:
    controller = AdmissionController(
        guard_bytes=100 * GIB, reserve_bytes=20 * GIB,
        peak_task_bytes=30 * GIB, cache_budget_bytes=GIB,
        max_concurrent_tasks=4,
    )
    assert controller.admit(hot_root_bytes=79 * GIB) is False
    assert controller.admitted == 0
    with pytest.raises(ContractError):
        AdmissionController(
            guard_bytes=10 * GIB, reserve_bytes=20 * GIB, peak_task_bytes=GIB,
            cache_budget_bytes=GIB, max_concurrent_tasks=1,
        )


def test_resource_snapshot_records_what_this_platform_exposes(tmp_path) -> None:
    hot = tmp_path / "hot"
    hot.mkdir()
    (hot / "panel.parquet").write_bytes(b"x" * 4096)
    snapshot = resource_snapshot(
        hot_root=hot, run_root=tmp_path, output_root=tmp_path,
    )
    assert snapshot["schema_version"] == "open5m_330_resource_snapshot_v1"
    assert snapshot["cpu"]["logical_cpus"] >= 1
    assert snapshot["hot_root"]["used_bytes"] == 4096
    assert snapshot["hot_root"]["exists"] is True
    assert isinstance(snapshot["memory_cgroups"], list)
    assert snapshot["oom_kill_total"] >= 0
    assert directory_bytes(tmp_path / "absent") == 0
    assert filesystem_snapshot(tmp_path / "absent")["exists"] is False


def test_mechanical_projection_is_labelled_as_a_projection() -> None:
    projection = mechanical_projection(
        measured_bundle_wall_seconds=600.0,
        bundle_equivalent_work=10.0, total_equivalent_work=91770.0,
    )
    assert projection["is_commitment"] is False
    assert projection["kind"] == "mechanical_projection"
    assert projection["scaling_factor"] == pytest.approx(9177.0)
    assert projection["projected_seconds"] == pytest.approx(600.0 * 9177.0)
    assert projection["known_uncertainties"]
    with pytest.raises(ContractError):
        mechanical_projection(
            measured_bundle_wall_seconds=0.0,
            bundle_equivalent_work=1.0, total_equivalent_work=2.0,
        )
