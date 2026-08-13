"""Family-specific execution boundary for diagnosis-only structural methods."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np

from .autoencoders import AE_SEEDS, fit_conditional_autoencoder
from .contracts import ContractError
from .ipca import fit_ipca
from .structural import fit_structural_ica, representation_artifact


STRUCTURAL_DIMENSIONS: Mapping[str, frozenset[int]] = {
    "structural_ica": frozenset({5, 10, 20, 40}),
    "ipca": frozenset({1, 2, 3, 5, 8, 10}),
    "conditional_autoencoder": frozenset({1, 2, 3, 5, 8, 10}),
}
STRUCTURAL_ROLES: Mapping[str, str] = {
    "structural_ica": "structural_diagnosis",
    "ipca": "historical_structure_reconstruction",
    "conditional_autoencoder": "historical_structure_reconstruction",
}
_PREDICTIVE_ARTIFACT_KEYS = frozenset({
    "predictions",
    "prediction",
    "prediction_manifest",
    "predictions_path",
    "portfolio",
    "portfolios",
    "portfolio_path",
    "continuous_score",
    "forecast",
    "oof_predictions",
})


@dataclass(frozen=True)
class StructuralExecutionSpec:
    task_id: str
    order: int
    family: str
    dimension: int
    seed: int | None

    def __post_init__(self) -> None:
        if (
            not self.task_id
            or self.family not in STRUCTURAL_DIMENSIONS
            or self.dimension not in STRUCTURAL_DIMENSIONS.get(self.family, frozenset())
            or not isinstance(self.order, int)
            or isinstance(self.order, bool)
            or self.order < 0
        ):
            raise ContractError("structural execution identity differs from the frozen table")
        if self.family == "ipca":
            if self.seed is not None:
                raise ContractError("IPCA execution does not accept an unfrozen random seed")
        elif self.seed not in AE_SEEDS:
            raise ContractError("structural execution seed differs from the frozen table")


@dataclass(frozen=True)
class StructuralExecutionResult:
    task_id: str
    order: int
    family: str
    role: str
    artifact: Mapping[str, Any]
    metadata: Mapping[str, Any]


def validate_diagnosis_artifact(value: Any) -> None:
    """Recursively reject fields that could turn diagnosis into prediction."""

    if isinstance(value, Mapping):
        for key, item in value.items():
            normalized = str(key).lower()
            if normalized in _PREDICTIVE_ARTIFACT_KEYS:
                raise ContractError(
                    f"diagnosis-only result contains predictive artifact field: {key}"
                )
            if normalized == "prediction_eligible" and item is not False:
                raise ContractError("diagnosis-only result cannot be prediction eligible")
            validate_diagnosis_artifact(item)
    elif isinstance(value, Sequence) and not isinstance(
        value, (str, bytes, bytearray, np.ndarray),
    ):
        for item in value:
            validate_diagnosis_artifact(item)


def _validated_inputs(
    x: np.ndarray,
    date_codes: np.ndarray,
    raw_return: np.ndarray | None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray | None]:
    features = np.asarray(x, dtype=np.float64)
    codes = np.asarray(date_codes, dtype=np.int64)
    returns = None if raw_return is None else np.asarray(raw_return, dtype=np.float64)
    if (
        features.ndim != 2
        or features.shape[1] != 127
        or codes.shape != (len(features),)
        or not np.isfinite(features).all()
    ):
        raise ContractError("structural execution arrays must be finite, aligned, and 127-dimensional")
    if returns is not None and (
        returns.shape != (len(features),) or not np.isfinite(returns).all()
    ):
        raise ContractError("structural reconstruction returns must be finite and aligned")
    return features, codes, returns


def execute_structural_task(
    spec: StructuralExecutionSpec,
    x: np.ndarray,
    date_codes: np.ndarray,
    *,
    raw_return: np.ndarray | None = None,
    restricted_label_access: bool = False,
    label_capability: str = "development",
) -> StructuralExecutionResult:
    """Execute one diagnosis task without opening Bridge or Final labels."""

    if restricted_label_access or label_capability != "development":
        raise ContractError("structural execution keeps restricted labels closed")
    features, codes, returns = _validated_inputs(x, date_codes, raw_return)
    role = STRUCTURAL_ROLES[spec.family]

    if spec.family == "structural_ica":
        if returns is not None:
            raise ContractError("structural ICA cannot consume realized-return labels")
        assert spec.seed is not None
        fitted = fit_structural_ica(
            features, codes, dimension=spec.dimension, seed=spec.seed,
        )
        payload: dict[str, Any] = dict(fitted)
        representation = "ica"
    elif spec.family == "ipca":
        if returns is None:
            raise ContractError("IPCA historical reconstruction requires development returns")
        fitted_ipca = fit_ipca(
            features, returns, codes, dimension=spec.dimension, max_iter=500,
        )
        reconstruction = fitted_ipca.reconstruct(features, codes)
        payload = {
            "gamma": fitted_ipca.gamma,
            "factors": fitted_ipca.factors,
            "dates": fitted_ipca.dates,
            "intercepts": fitted_ipca.intercepts,
            "objective_history": fitted_ipca.objective_history,
            "reconstruction": reconstruction,
            "residual": returns - reconstruction,
        }
        representation = "ipca"
    else:
        if returns is None:
            raise ContractError(
                "Conditional AE historical reconstruction requires development returns"
            )
        assert spec.seed is not None
        fitted_cae = fit_conditional_autoencoder(
            features,
            returns,
            codes,
            latent_dimension=spec.dimension,
            seed=spec.seed,
            max_epochs=200,
        )
        payload = {
            key: value
            for key, value in fitted_cae.items()
            if key not in {"representation", "role", "prediction_eligible"}
        }
        payload["residual"] = returns - np.asarray(payload["reconstruction"])
        representation = "conditional_autoencoder"

    artifact = representation_artifact(
        role,
        representation=representation,
        payload={"prediction_eligible": False, **payload},
    )
    validate_diagnosis_artifact(artifact)
    metadata = {
        "dimension": spec.dimension,
        "seed": spec.seed,
        "restricted_label_access": False,
        "label_capability": "development",
        "prediction_eligible": False,
    }
    return StructuralExecutionResult(
        spec.task_id, spec.order, spec.family, role, artifact, metadata,
    )


def reduce_structural_results(
    specs: Sequence[StructuralExecutionSpec],
    completed: Mapping[str, StructuralExecutionResult],
) -> tuple[StructuralExecutionResult, ...]:
    """Reduce arbitrary completion order into frozen inventory order."""

    expected = {spec.task_id for spec in specs}
    if len(expected) != len(specs) or set(completed) != expected:
        raise ContractError("structural completion set differs from the frozen inventory")
    ordered_specs = sorted(specs, key=lambda item: (item.order, item.task_id))
    output: list[StructuralExecutionResult] = []
    for spec in ordered_specs:
        result = completed[spec.task_id]
        if (
            result.task_id != spec.task_id
            or result.order != spec.order
            or result.family != spec.family
        ):
            raise ContractError("structural completion identity differs from its task spec")
        validate_diagnosis_artifact(result.artifact)
        output.append(result)
    return tuple(output)
