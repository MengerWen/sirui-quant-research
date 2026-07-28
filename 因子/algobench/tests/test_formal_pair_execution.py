from __future__ import annotations

import pytest

from algobench.formal_pair_execution import (
    PAIR_SCORING_MODES,
    TRAIN_ARTIFACT_MODES,
    PairExecutionPlan,
    plan_pair_execution,
)


@pytest.mark.parametrize("phase", ("train", "all", "score"))
@pytest.mark.parametrize("train_mode", TRAIN_ARTIFACT_MODES)
@pytest.mark.parametrize("scoring_mode", PAIR_SCORING_MODES)
@pytest.mark.parametrize("has_active_pair_specs", (False, True))
def test_complete_pair_execution_matrix_is_explicit(
    phase: str,
    train_mode: str,
    scoring_mode: str,
    has_active_pair_specs: bool,
) -> None:
    plan = plan_pair_execution(
        phase=phase,
        train_artifact_mode=train_mode,
        pair_scoring_mode=scoring_mode,
        has_active_pair_specs=has_active_pair_specs,
    )

    assert isinstance(plan, PairExecutionPlan)
    assert plan.required_pair_schema_version == "pair_candidates_v4"
    training_phase = phase in {"train", "all"}
    assert plan.persist_full_pairs is (
        training_phase and train_mode in {"full", "shadow"}
    )
    assert plan.create_calibration_sink is (
        training_phase and train_mode in {"shadow", "sufficient"}
    )
    assert plan.create_reducer_sink is (
        has_active_pair_specs and scoring_mode in {"shadow", "stream"}
    )
    expected_parquet = plan.persist_full_pairs or (
        has_active_pair_specs
        and scoring_mode == "shadow"
    ) or (
        has_active_pair_specs
        and scoring_mode == "store"
        and train_mode != "sufficient"
    )
    assert plan.create_parquet_sink is expected_parquet
    assert plan.require_exact_shadow_compare is (
        (training_phase and train_mode == "shadow")
        or (has_active_pair_specs and scoring_mode == "shadow")
    )
    expected_failure = (
        "store_requires_materialized_pair_source"
        if has_active_pair_specs
        and scoring_mode == "store"
        and train_mode == "sufficient"
        else None
    )
    assert plan.failure_reason == expected_failure
    assert plan.is_valid is (expected_failure is None)


def test_stream_coverage_failure_is_fail_closed() -> None:
    plan = plan_pair_execution(
        phase="score",
        train_artifact_mode="sufficient",
        pair_scoring_mode="stream",
        has_active_pair_specs=True,
        stream_coverage_complete=False,
    )

    assert plan.create_parquet_sink is False
    assert plan.create_reducer_sink is True
    assert plan.is_valid is False
    assert plan.failure_reason == "stream_reducer_coverage_incomplete"


@pytest.mark.parametrize(
    ("name", "value"),
    (
        ("phase", "invalid"),
        ("train_artifact_mode", "invalid"),
        ("pair_scoring_mode", "invalid"),
    ),
)
def test_invalid_mode_tokens_are_rejected(name: str, value: str) -> None:
    arguments = {
        "phase": "train",
        "train_artifact_mode": "full",
        "pair_scoring_mode": "store",
        "has_active_pair_specs": False,
    }
    arguments[name] = value

    with pytest.raises(ValueError, match=name):
        plan_pair_execution(**arguments)
