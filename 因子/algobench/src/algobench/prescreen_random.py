"""Fast deterministic random primitives for compiled prescreen kernels."""

from __future__ import annotations

import numpy as np

try:
    from numba import njit
except ImportError:  # pragma: no cover - production environment includes Numba.
    njit = None


def _seed_state_impl(seed: int) -> np.uint64:
    value = np.uint64(seed) + np.uint64(0x9E3779B97F4A7C15)
    value = (value ^ (value >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
    value = (value ^ (value >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    return value ^ (value >> np.uint64(31))


def _random_index_impl(state: np.uint64, upper: int) -> tuple[np.uint64, int]:
    state ^= state >> np.uint64(12)
    state ^= state << np.uint64(25)
    state ^= state >> np.uint64(27)
    random_value = state * np.uint64(0x2545F4914F6CDD1D)
    return state, int(random_value % np.uint64(upper))


seed_state = (
    njit(cache=True, nogil=True, inline="always")(_seed_state_impl)
    if njit is not None
    else _seed_state_impl
)
random_index = (
    njit(cache=True, nogil=True, inline="always")(_random_index_impl)
    if njit is not None
    else _random_index_impl
)


__all__ = ["random_index", "seed_state"]
