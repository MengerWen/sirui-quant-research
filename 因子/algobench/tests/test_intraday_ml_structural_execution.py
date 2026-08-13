from __future__ import annotations

import numpy as np
import pytest

from algobench.ml.contracts import ContractError


def test_structural_execution_roles_and_artifacts_are_diagnosis_only(monkeypatch) -> None:
    import algobench.ml.structural_execution as execution
    from algobench.ml.ipca import IPCAFit

    monkeypatch.setattr(execution, "fit_structural_ica", lambda *args, **kwargs: {
        "sources": np.ones((6, 5)), "components": np.eye(5),
        "iterations": 3, "converged": True,
    })
    monkeypatch.setattr(execution, "fit_ipca", lambda *args, **kwargs: IPCAFit(
        gamma=np.ones((127, 2)), factors=np.ones((3, 2)), dates=np.arange(3),
        intercepts=np.zeros(3), objective_history=(2.0, 1.0),
    ))
    monkeypatch.setattr(execution, "fit_conditional_autoencoder", lambda *args, **kwargs: {
        "representation": "conditional_autoencoder",
        "role": "historical_structure_reconstruction",
        "prediction_eligible": False,
        "beta": np.ones((6, 2)), "factors": np.ones((3, 2)),
        "reconstruction": np.zeros(6), "objective_history": [1.0],
        "epochs": 1, "seed": 20260804,
    })
    x = np.ones((6, 127))
    codes = np.repeat(np.arange(3), 2)
    returns = np.linspace(-0.1, 0.1, 6)
    specs = (
        execution.StructuralExecutionSpec("ica", 2, "structural_ica", 5, 20260804),
        execution.StructuralExecutionSpec("ipca", 0, "ipca", 2, None),
        execution.StructuralExecutionSpec(
            "cae", 1, "conditional_autoencoder", 2, 20260804,
        ),
    )
    completed = {
        "cae": execution.execute_structural_task(specs[2], x, codes, raw_return=returns),
        "ica": execution.execute_structural_task(specs[0], x, codes),
        "ipca": execution.execute_structural_task(specs[1], x, codes, raw_return=returns),
    }
    ordered = execution.reduce_structural_results(specs, completed)
    assert [result.task_id for result in ordered] == ["ipca", "cae", "ica"]
    assert [result.role for result in ordered] == [
        "historical_structure_reconstruction",
        "historical_structure_reconstruction",
        "structural_diagnosis",
    ]
    for result in ordered:
        assert result.artifact["prediction_eligible"] is False
        assert result.metadata["restricted_label_access"] is False
        execution.validate_diagnosis_artifact(result.artifact)


def test_restricted_labels_fail_before_any_structural_model_executes(monkeypatch) -> None:
    import algobench.ml.structural_execution as execution

    called = False

    def forbidden(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("model should not run")

    monkeypatch.setattr(execution, "fit_ipca", forbidden)
    spec = execution.StructuralExecutionSpec("restricted", 0, "ipca", 2, None)
    with pytest.raises(ContractError, match="restricted labels"):
        execution.execute_structural_task(
            spec, np.ones((6, 127)), np.repeat(np.arange(3), 2),
            raw_return=np.zeros(6), restricted_label_access=True,
        )
    assert called is False


@pytest.mark.parametrize(
    "payload",
    [
        {"predictions": []},
        {"nested": {"portfolio": {}}},
        {"outputs": [{"prediction_manifest": {}}]},
        {"continuous_score": np.zeros(2)},
    ],
)
def test_diagnosis_validator_recursively_rejects_predictive_artifacts(payload) -> None:
    from algobench.ml.structural_execution import validate_diagnosis_artifact

    with pytest.raises(ContractError, match="predictive artifact"):
        validate_diagnosis_artifact(payload)


def test_structural_batch_reduction_requires_exact_completion_set() -> None:
    from algobench.ml.structural_execution import (
        StructuralExecutionSpec, reduce_structural_results,
    )

    specs = (StructuralExecutionSpec("ica", 0, "structural_ica", 5, 20260804),)
    with pytest.raises(ContractError, match="completion set"):
        reduce_structural_results(specs, {})
