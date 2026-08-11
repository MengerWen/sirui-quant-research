"""Frozen deterministic random streams, non-circular MBB, and paired selectors."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
from typing import Mapping, Sequence

import numpy as np

from .contracts import ContractError


MASTER_SEED = 20260804
SEED32_MODULUS = 2**31 - 1


@dataclass(frozen=True)
class SeedIdentity:
    payload: str
    seed64: int
    seed32: int


def derive_seed(namespace: str, *, fold: str, candidate: str, replicate: str | int, master_seed: int = MASTER_SEED) -> SeedIdentity:
    payload = f"open5m-ml-v1|master={master_seed}|namespace={namespace}|fold={fold}|candidate={candidate}|replicate={replicate}"
    seed64 = int.from_bytes(hashlib.sha256(payload.encode("utf-8")).digest()[:8], "big")
    seed32 = seed64 % SEED32_MODULUS or 1
    return SeedIdentity(payload, seed64, seed32)


def mbb_indices(length: int, *, block_length: int, replicates: int, seed: SeedIdentity) -> np.ndarray:
    if length < block_length or block_length < 1 or replicates < 1:
        raise ContractError("MBB requires length >= positive block length and positive replicates")
    rng = np.random.Generator(np.random.PCG64DXSM(seed.seed64))
    blocks = math.ceil(length / block_length)
    starts = rng.integers(0, length - block_length + 1, size=(replicates, blocks))
    offsets = np.arange(block_length)
    return (starts[..., None] + offsets).reshape(replicates, -1)[:, :length]


def paired_one_se(
    daily_rankic: Mapping[str, Sequence[float]],
    candidate_order: Sequence[str],
    *,
    block_length: int = 5,
    replicates: int = 2000,
    multiplier: float = 1.0,
    atol: float = 1.0e-12,
) -> dict[str, object]:
    if not daily_rankic:
        raise ContractError("selector needs candidates")
    arrays = {key: np.asarray(value, dtype=np.float64) for key, value in daily_rankic.items()}
    lengths = {item.size for item in arrays.values()}
    if len(lengths) != 1 or not all(np.isfinite(item).all() for item in arrays.values()):
        raise ContractError("candidate daily RankIC must be finite and aligned")
    order_index = {candidate: index for index, candidate in enumerate(candidate_order)}
    if set(arrays) - set(order_index):
        raise ContractError("candidate order is incomplete")
    means = {key: float(value.mean()) for key, value in arrays.items()}
    observed_best = min(arrays, key=lambda key: (-round(means[key] / atol) if atol else -means[key], order_index[key]))
    # Resolve near ties exactly against the maximum, then fixed order.
    maximum = max(means.values())
    observed_best = min((key for key in arrays if maximum - means[key] <= atol), key=order_index.__getitem__)
    seed = derive_seed("selection_mbb", fold="aligned", candidate=observed_best, replicate="all")
    indices = mbb_indices(next(iter(lengths)), block_length=block_length, replicates=replicates, seed=seed)
    accepted: list[str] = []
    diagnostics: dict[str, dict[str, float]] = {}
    for candidate in arrays:
        difference = arrays[observed_best] - arrays[candidate]
        replicate_means = difference[indices].mean(axis=1)
        se = float(np.std(replicate_means, ddof=1))
        mean_difference = float(difference.mean())
        diagnostics[candidate] = {"mean_difference": mean_difference, "paired_se": se}
        if mean_difference <= multiplier * se + atol:
            accepted.append(candidate)
    return {
        "observed_best": observed_best,
        "acceptance_set": tuple(sorted(accepted, key=order_index.__getitem__)),
        "diagnostics": diagnostics,
        "seed": seed,
        "indices_sha256": hashlib.sha256(indices.astype("<i8", copy=False).tobytes()).hexdigest(),
        "parsimony_heuristic": True,
    }


def promotion_set(daily_rankic: Mapping[str, Sequence[float]], candidate_order: Sequence[str]) -> tuple[str, ...]:
    means = {key: float(np.mean(value)) for key, value in daily_rankic.items()}
    order_index = {key: i for i, key in enumerate(candidate_order)}
    top5 = sorted(daily_rankic, key=lambda key: (-means[key], order_index[key]))[:5]
    within_two_se = paired_one_se(daily_rankic, candidate_order, multiplier=2.0)["acceptance_set"]
    union = set(top5).union(within_two_se)
    return tuple(sorted(union, key=order_index.__getitem__))
