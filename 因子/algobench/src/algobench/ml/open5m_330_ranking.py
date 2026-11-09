"""CPU regression and LambdaMART training identity for the 330-factor study.

One trading day is one contiguous LightGBM query group.  Relevance is a
100-level percentile of the day's raw return, oriented towards the tail the
ranker is asked to find, and only the target tail carries gain.  The CPU
identity (column-wise histograms, no quantized gradients, deterministic) is
part of the model, so every fit reads its effective parameters back out of the
booster rather than trusting the dictionary that went in.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import math
import re
from typing import Any, Mapping, Sequence

import numpy as np

from .bootstrap import derive_seed
from .contracts import ContractError
from .open5m_330_contract import Open5m330Contract
from .tree_models import require_booster_dependencies


MISSING_POLICY = "lightgbm_native_nan"
REQUIRED_RANKER_PARAMETERS = ("bagging_by_query",)
_PARAMETER_BLOCK = re.compile(r"^parameters:$", re.MULTILINE)
_PARAMETER_LINE = re.compile(r"^\[(?P<key>[A-Za-z0-9_]+):\s*(?P<value>.*)\]$")
RUNTIME_ONLY_PARAMETERS = frozenset({"num_threads"})
# LightGBM reports the canonical objective name, not the alias it was given.
_OBJECTIVE_ALIASES = {
    "regression": "regression", "regression_l2": "regression", "l2": "regression",
    "mean_squared_error": "regression", "mse": "regression",
    "huber": "huber", "lambdarank": "lambdarank",
}


def canonical_objective(name: object) -> str:
    text = str(name).strip()
    return _OBJECTIVE_ALIASES.get(text, text)


def lightgbm_version() -> str:
    require_booster_dependencies("lightgbm")
    import lightgbm as lgb

    return str(lgb.__version__)


def assert_lightgbm_supports_contract(contract: Open5m330Contract) -> dict[str, Any]:
    """Fail loudly instead of degrading to a weaker training identity."""

    require_booster_dependencies("lightgbm")
    import lightgbm as lgb

    capabilities: dict[str, Any] = {"lightgbm_version": str(lgb.__version__)}
    if contract.tree_constraints.ranker_query_level_bagging_required:
        probe = _probe_query_bagging(contract)
        capabilities["bagging_by_query"] = probe
        if not probe:
            raise ContractError(
                "the installed LightGBM does not support query-level bagging; "
                "the contract forbids falling back to row bagging inside a query"
            )
    capabilities["huber_alpha"] = _probe_huber_alpha()
    if not capabilities["huber_alpha"]:
        raise ContractError(
            "the installed LightGBM does not honour the huber alpha parameter"
        )
    return capabilities


def _probe_query_bagging(contract: Open5m330Contract) -> bool:
    import lightgbm as lgb

    rng = np.random.default_rng(contract.execution.seed)
    features = rng.normal(size=(60, 3))
    relevance = rng.integers(0, 100, size=60)
    gain = contract.methods.ranking.label_gain()
    dataset = lgb.Dataset(
        features, label=relevance, group=[20, 20, 20], free_raw_data=False,
        params={"max_bin": 63, "feature_pre_filter": False, "label_gain": gain},
    )
    try:
        booster = lgb.train({
            "objective": "lambdarank", "label_gain": gain,
            "lambdarank_truncation_level": 5, "lambdarank_norm": True,
            "bagging_fraction": 0.7, "bagging_freq": 1, "bagging_by_query": True,
            "device_type": "cpu", "deterministic": True, "force_col_wise": True,
            "verbosity": -1, "max_bin": 63, "num_threads": 1, "seed": 1,
        }, dataset, num_boost_round=2)
    except Exception:  # noqa: BLE001 - any refusal means the feature is absent
        return False
    return bool(effective_parameters(booster).get("bagging_by_query"))


def _probe_huber_alpha() -> bool:
    import lightgbm as lgb

    rng = np.random.default_rng(7)
    features = rng.normal(size=(60, 3))
    target = rng.normal(size=60)
    dataset = lgb.Dataset(
        features, label=target, free_raw_data=False,
        params={"max_bin": 63, "feature_pre_filter": False},
    )
    booster = lgb.train({
        "objective": "huber", "alpha": 1.5, "device_type": "cpu",
        "deterministic": True, "force_col_wise": True, "verbosity": -1,
        "max_bin": 63, "num_threads": 1, "seed": 1,
    }, dataset, num_boost_round=2)
    effective = effective_parameters(booster)
    return math.isclose(float(effective.get("alpha", 0.0)), 1.5, abs_tol=1e-12)


def relevance_levels(
    raw_return: Sequence[float], *, side: str, levels: int,
) -> np.ndarray:
    """Percentile relevance oriented towards the tail the ranker must find."""

    values = np.asarray(raw_return, dtype=np.float64)
    if values.ndim != 1 or values.size == 0:
        raise ContractError("relevance needs a nonempty one-dimensional return vector")
    if not np.isfinite(values).all():
        raise ContractError("ranking rows must carry a finite raw return")
    if side == "long":
        oriented = values
    elif side == "short":
        oriented = -values
    else:
        raise ContractError(f"unknown ranker side: {side}")
    if np.ptp(oriented) == 0.0:
        raise ContractError("a ranking day must not have a single repeated return")
    ranks = _average_rank(oriented)
    percentile = (ranks - 0.5) / float(oriented.size)
    return np.minimum((percentile * levels).astype(np.int64), levels - 1)


def _average_rank(values: np.ndarray) -> np.ndarray:
    order = np.argsort(values, kind="stable")
    ranks = np.empty(values.size, dtype=np.float64)
    start = 0
    while start < values.size:
        end = start + 1
        while end < values.size and values[order[end]] == values[order[start]]:
            end += 1
        ranks[order[start:end]] = (start + 1 + end) / 2.0
        start = end
    return ranks


def contiguous_query_groups(row_dates: Sequence[date]) -> np.ndarray:
    """One group per trading day; a split or reordered day is a hard failure."""

    dates = list(row_dates)
    if not dates:
        raise ContractError("query groups need at least one row")
    sizes: list[int] = []
    seen: list[date] = []
    current = dates[0]
    count = 0
    for day in dates:
        if day == current:
            count += 1
            continue
        sizes.append(count)
        seen.append(current)
        current, count = day, 1
    sizes.append(count)
    seen.append(current)
    if len(set(seen)) != len(seen):
        raise ContractError("a trading day is split across several query groups")
    if seen != sorted(seen):
        raise ContractError("query groups are not in chronological order")
    return np.asarray(sizes, dtype=np.int64)


def lambdarank_truncation_level(
    contract: Open5m330Contract, *, quantile: float, max_daily_cross_section: int,
) -> int:
    return contract.methods.ranking.truncation_level(quantile, max_daily_cross_section)


@dataclass(frozen=True)
class TrainingSpec:
    """Everything a single fit needs beyond the feature matrix itself."""

    candidate_id: str
    parameters: dict[str, Any]
    num_boost_round: int
    is_ranking: bool
    label_gain: tuple[float, ...] | None


def render_lightgbm_parameters(
    contract: Open5m330Contract,
    candidate: Mapping[str, Any],
    *,
    num_threads: int,
    max_daily_cross_section: int | None = None,
) -> dict[str, Any]:
    """Frozen research parameters plus the one runtime knob (thread count)."""

    if num_threads < 1:
        raise ContractError("num_threads must be at least one")
    backend = contract.backend_identity
    parameters: dict[str, Any] = dict(backend.as_parameters())
    for name in (
        "learning_rate", "num_leaves", "max_depth", "min_data_in_leaf",
        "max_bin", "feature_fraction", "bagging_fraction", "bagging_freq",
        "lambda_l1", "lambda_l2",
    ):
        parameters[name] = candidate[name]
    parameters["objective"] = candidate["objective"]
    if candidate["objective"] == "huber":
        alpha = candidate.get("objective_alpha")
        if alpha is None:
            raise ContractError(f"{candidate['candidate_id']}: huber needs an alpha")
        parameters["alpha"] = float(alpha)
    if candidate["family"] == "ranking":
        if max_daily_cross_section is None:
            raise ContractError(
                "a ranker needs the maximum effective daily training cross-section"
            )
        ranking = contract.methods.ranking
        parameters["label_gain"] = ranking.label_gain()
        parameters["lambdarank_norm"] = ranking.lambdarank_norm
        parameters["lambdarank_truncation_level"] = lambdarank_truncation_level(
            contract, quantile=float(candidate["quantile"]),
            max_daily_cross_section=max_daily_cross_section,
        )
        if candidate["bagging_by_query"]:
            parameters["bagging_by_query"] = True
        elif float(candidate["bagging_fraction"]) < 1.0:
            raise ContractError(
                f"{candidate['candidate_id']}: a subsampled ranker must bag by query"
            )
    seed = contract.execution.seed
    for namespace, field in (
        ("model", "seed"), ("data", "data_random_seed"),
        ("feature", "feature_fraction_seed"), ("bagging", "bagging_seed"),
    ):
        parameters[field] = derive_seed(
            f"open5m330_{namespace}", fold="runtime",
            candidate=str(candidate["candidate_id"]), replicate=seed, master_seed=seed,
        ).seed32
    parameters["num_threads"] = int(num_threads)
    return parameters


def build_training_spec(
    contract: Open5m330Contract,
    candidate: Mapping[str, Any],
    *,
    num_threads: int,
    max_daily_cross_section: int | None = None,
) -> TrainingSpec:
    parameters = render_lightgbm_parameters(
        contract, candidate, num_threads=num_threads,
        max_daily_cross_section=max_daily_cross_section,
    )
    return TrainingSpec(
        candidate_id=str(candidate["candidate_id"]),
        parameters=parameters,
        num_boost_round=int(candidate["max_boost_round"]),
        is_ranking=candidate["family"] == "ranking",
        label_gain=tuple(parameters["label_gain"]) if "label_gain" in parameters else None,
    )


def dataset_parameters(spec: TrainingSpec) -> dict[str, Any]:
    """Dataset-construction identity, including the binning knobs."""

    parameters: dict[str, Any] = {
        "max_bin": int(spec.parameters["max_bin"]),
        "device_type": spec.parameters["device_type"],
        "data_random_seed": int(spec.parameters["data_random_seed"]),
        "feature_pre_filter": False,
        "num_threads": int(spec.parameters["num_threads"]),
    }
    if spec.label_gain is not None:
        parameters["label_gain"] = list(spec.label_gain)
    return parameters


def build_dataset(
    spec: TrainingSpec,
    features: np.ndarray,
    label: np.ndarray,
    weight: np.ndarray,
    *,
    group: np.ndarray | None = None,
    reference: Any | None = None,
    categorical_feature: tuple[int, ...] = (),
):
    require_booster_dependencies("lightgbm")
    import lightgbm as lgb

    matrix = np.asarray(features, dtype=np.float64)
    target = np.asarray(label, dtype=np.float64)
    sample_weight = np.asarray(weight, dtype=np.float64)
    if matrix.ndim != 2 or target.shape != (matrix.shape[0],):
        raise ContractError(f"{spec.candidate_id}: features and label are unaligned")
    if sample_weight.shape != target.shape:
        raise ContractError(f"{spec.candidate_id}: weights and label are unaligned")
    if not np.isfinite(target).all() or not np.isfinite(sample_weight).all():
        raise ContractError(f"{spec.candidate_id}: label and weight must be finite")
    if sample_weight.sum() <= 0:
        raise ContractError(f"{spec.candidate_id}: weights must be positive in total")
    if spec.is_ranking:
        if group is None:
            raise ContractError(f"{spec.candidate_id}: a ranker needs query groups")
        if int(np.asarray(group).sum()) != matrix.shape[0]:
            raise ContractError(f"{spec.candidate_id}: query groups do not cover the rows")
    elif group is not None:
        raise ContractError(f"{spec.candidate_id}: a regression fit takes no query groups")
    dataset = lgb.Dataset(
        matrix, label=target, weight=sample_weight,
        group=None if group is None else np.asarray(group, dtype=np.int64),
        free_raw_data=False, reference=reference,
        params=dataset_parameters(spec),
        **({'categorical_feature': list(categorical_feature)} if categorical_feature else {}),
    )
    return dataset


def fit_candidate(
    spec: TrainingSpec,
    dataset: Any,
    *,
    valid_sets: Sequence[Any] = (),
    callbacks: Sequence[Any] = (),
    num_boost_round: int | None = None,
):
    """Train once to the round ceiling; early stopping stays switched off."""

    require_booster_dependencies("lightgbm")
    import lightgbm as lgb

    rounds = int(spec.num_boost_round if num_boost_round is None else num_boost_round)
    if rounds < 1:
        raise ContractError(f"{spec.candidate_id}: round ceiling must be positive")
    booster = lgb.train(
        dict(spec.parameters), dataset, num_boost_round=rounds,
        valid_sets=list(valid_sets), callbacks=list(callbacks),
    )
    reached = int(booster.current_iteration())
    if reached != rounds:
        raise ContractError(
            f"{spec.candidate_id}: reached {reached} of {rounds} rounds; "
            "the contract forbids automatic early stopping"
        )
    return booster


def effective_parameters(booster: Any) -> dict[str, Any]:
    """Parameters read back out of the trained booster, not the input dict."""

    text = booster.model_to_string()
    match = _PARAMETER_BLOCK.search(text)
    parsed: dict[str, Any] = {}
    if match:
        for line in text[match.end():].splitlines():
            stripped = line.strip()
            if not stripped:
                if parsed:
                    break
                continue
            entry = _PARAMETER_LINE.match(stripped)
            if entry:
                parsed[entry.group("key")] = _coerce(entry.group("value"))
    for key, value in (booster.params or {}).items():
        parsed.setdefault(key, value)
    return parsed


def _coerce(value: str) -> Any:
    text = value.strip()
    if text in {"true", "false"}:
        return text == "true"
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


def assert_effective_identity(
    contract: Open5m330Contract, spec: TrainingSpec, booster: Any,
) -> dict[str, Any]:
    """Compare what LightGBM actually used against the frozen contract."""

    effective = effective_parameters(booster)
    mismatches: list[str] = []
    for key, expected in contract.backend_identity.as_parameters().items():
        if key == "metric":
            continue
        observed = effective.get(key)
        if observed is None or not _matches(observed, expected):
            mismatches.append(f"{key}: expected {expected!r}, observed {observed!r}")
    if canonical_objective(effective.get("objective")) != canonical_objective(
        spec.parameters["objective"]
    ):
        mismatches.append(
            f"objective: expected {spec.parameters['objective']!r}, "
            f"observed {effective.get('objective')!r}"
        )
    for key in (
        "learning_rate", "num_leaves", "max_depth",
        "min_data_in_leaf", "max_bin", "feature_fraction", "bagging_fraction",
        "bagging_freq", "lambda_l1", "lambda_l2",
    ):
        expected = spec.parameters[key]
        observed = effective.get(key)
        if observed is None or not _matches(observed, expected):
            mismatches.append(f"{key}: expected {expected!r}, observed {observed!r}")
    if "alpha" in spec.parameters and not _matches(
        effective.get("alpha"), spec.parameters["alpha"]
    ):
        mismatches.append(
            f"alpha: expected {spec.parameters['alpha']!r}, "
            f"observed {effective.get('alpha')!r}"
        )
    if spec.is_ranking:
        for key in ("lambdarank_truncation_level", "lambdarank_norm"):
            if not _matches(effective.get(key), spec.parameters[key]):
                mismatches.append(
                    f"{key}: expected {spec.parameters[key]!r}, "
                    f"observed {effective.get(key)!r}"
                )
        if spec.parameters.get("bagging_by_query") and not effective.get(
            "bagging_by_query"
        ):
            mismatches.append("bagging_by_query: expected True, observed absent")
    if mismatches:
        raise ContractError(
            f"{spec.candidate_id}: effective LightGBM parameters differ from the "
            f"contract: {'; '.join(mismatches)}"
        )
    return effective


def _matches(observed: Any, expected: Any) -> bool:
    if isinstance(expected, bool):
        return bool(observed) == expected
    if isinstance(expected, (int, float)) and isinstance(observed, (int, float)):
        return math.isclose(float(observed), float(expected), rel_tol=0.0, abs_tol=1e-9)
    return str(observed) == str(expected)
