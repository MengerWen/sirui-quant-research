"""Deterministic attribution sampling, LOFO coverage, and BY multiplicity."""

from __future__ import annotations

import hashlib
from typing import Iterable, Mapping, Sequence

import numpy as np

from .contracts import ContractError


def shared_hash_sample(keys: Sequence[tuple[str, str]], *, salt: str, sample_size: int) -> np.ndarray:
    if sample_size < 1:
        raise ContractError("attribution sample size must be positive")
    scored = []
    for index, (day, code) in enumerate(keys):
        digest = hashlib.sha256(f"{salt}|{day}|{code}".encode("utf-8")).digest()
        scored.append((digest, index))
    return np.asarray([index for _, index in sorted(scored)[: min(sample_size, len(scored))]], dtype=np.int64)


def require_attribution_coverage(feature_names: Sequence[str], *, native: Mapping[str, float], permutation: Mapping[str, float], shap: Mapping[str, float], lofo: Mapping[str, float]) -> None:
    expected = set(feature_names)
    for name, payload in (("native", native), ("permutation", permutation), ("shap", shap), ("lofo", lofo)):
        if set(payload) != expected or not all(np.isfinite(value) for value in payload.values()):
            raise ContractError(f"mandatory {name} attribution coverage is incomplete/nonfinite")


def benjamini_yekutieli(p_values: Mapping[str, float], *, q: float = 0.05) -> dict[str, object]:
    if len(p_values) != 127 or q != 0.05 or not all(np.isfinite(value) and 0 <= value <= 1 for value in p_values.values()):
        raise ContractError("formal single-factor BY family must contain 127 finite p-values at q=0.05")
    ordered = sorted(p_values, key=lambda key: (p_values[key], key))
    m = len(ordered)
    harmonic = sum(1.0 / k for k in range(1, m + 1))
    adjusted = np.empty(m)
    running = 1.0
    for index in range(m - 1, -1, -1):
        rank = index + 1
        running = min(running, m * harmonic * p_values[ordered[index]] / rank)
        adjusted[index] = min(1.0, running)
    q_values = {key: float(adjusted[index]) for index, key in enumerate(ordered)}
    return {"method": "Benjamini-Yekutieli", "q": q, "q_values": q_values, "discoveries": tuple(key for key in ordered if q_values[key] <= q), "bh_sensitivity_only": True}


def development_sign(mean_daily_rankic: float, *, atol: float = 1e-12) -> int:
    if not np.isfinite(mean_daily_rankic):
        raise ContractError("Development factor RankIC sign is nonfinite")
    return -1 if mean_daily_rankic < -atol else 1
