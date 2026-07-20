#!/usr/bin/env python3
"""Deterministic microbenchmark for formal child-event overlap lookup."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from typing import Sequence

import numpy as np


REPO_ROOT = Path(__file__).resolve().parents[1]
ALGOBENCH_SRC = REPO_ROOT / "因子" / "algobench" / "src"
if str(ALGOBENCH_SRC) not in sys.path:
    sys.path.insert(0, str(ALGOBENCH_SRC))

from algobench.formal_pairing import (  # noqa: E402
    _CHILD_EVENT_KEY_DTYPE,
    _ChildEventLookup,
)


def _legacy_predecessor(
    keys: np.ndarray,
    consumed_values: np.ndarray,
    trade_values: np.ndarray,
    replacement_positions: np.ndarray,
    cancel_seq: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    consumed = np.zeros(len(replacement_positions), dtype=np.float64)
    traded = np.zeros(len(replacement_positions), dtype=np.int64)
    key_positions = keys["replacement_position"]
    for replacement in np.unique(replacement_positions):
        queries = np.flatnonzero(replacement_positions == replacement)
        children = np.flatnonzero(key_positions == replacement)
        if children.size == 0:
            continue
        local = np.searchsorted(
            keys["child_seq"][children],
            cancel_seq[queries],
            side="right",
        )
        present = local > 0
        absolute = children[local[present] - 1]
        consumed[queries[present]] = consumed_values[absolute]
        traded[queries[present]] = trade_values[absolute]
    return consumed, traded


def _case(
    *,
    pair_count: int,
    unique_replacements: int,
    seed: int,
) -> dict[str, object]:
    rng = np.random.default_rng(seed + unique_replacements)
    children_per_replacement = 3
    keys = np.empty(
        unique_replacements * children_per_replacement,
        dtype=_CHILD_EVENT_KEY_DTYPE,
    )
    keys["replacement_position"] = np.repeat(
        np.arange(unique_replacements, dtype=np.int64),
        children_per_replacement,
    )
    keys["child_seq"] = np.tile(
        np.array([25, 50, 75], dtype=np.int64),
        unique_replacements,
    )
    consumed_values = np.tile(
        np.array([10.0, 20.0, 30.0], dtype=np.float64),
        unique_replacements,
    )
    trade_values = np.tile(
        np.array([0, 1, 2], dtype=np.int64),
        unique_replacements,
    )
    replacement_positions = rng.integers(
        0,
        unique_replacements,
        size=pair_count,
        dtype=np.int64,
    )
    cancel_seq = rng.integers(0, 100, size=pair_count, dtype=np.int64)
    lookup = _ChildEventLookup(
        keys=keys,
        cumulative_consumed=consumed_values,
        cumulative_trade_count=trade_values,
    )

    started = time.perf_counter()
    expected = _legacy_predecessor(
        keys,
        consumed_values,
        trade_values,
        replacement_positions,
        cancel_seq,
    )
    legacy_seconds = time.perf_counter() - started
    started = time.perf_counter()
    actual = lookup.predecessor(replacement_positions, cancel_seq)
    vectorized_seconds = time.perf_counter() - started
    if not (
        np.array_equal(actual[0], expected[0])
        and np.array_equal(actual[1], expected[1])
    ):
        raise AssertionError("vectorized overlap result differs from reference")
    submit_qty = np.full(unique_replacements, 100.0, dtype=np.float64)
    started = time.perf_counter()
    legacy_full = _legacy_predecessor(
        keys,
        consumed_values,
        trade_values,
        replacement_positions,
        cancel_seq,
    )
    legacy_live = (
        submit_qty[replacement_positions] - legacy_full[0]
    ) > 0
    legacy_traded = legacy_full[1] > 0
    legacy_full_seconds = time.perf_counter() - started
    started = time.perf_counter()
    vectorized_full = lookup.predecessor(replacement_positions, cancel_seq)
    vectorized_live = (
        submit_qty[replacement_positions] - vectorized_full[0]
    ) > 0
    vectorized_traded = vectorized_full[1] > 0
    vectorized_full_seconds = time.perf_counter() - started
    if not (
        np.array_equal(vectorized_live, legacy_live)
        and np.array_equal(vectorized_traded, legacy_traded)
    ):
        raise AssertionError("full overlap result differs from reference")
    return {
        "pair_count": pair_count,
        "unique_replacements": unique_replacements,
        "legacy_seconds": legacy_seconds,
        "vectorized_seconds": vectorized_seconds,
        "speedup": (
            legacy_seconds / vectorized_seconds
            if vectorized_seconds > 0
            else None
        ),
        "full_overlap_legacy_seconds": legacy_full_seconds,
        "full_overlap_vectorized_seconds": vectorized_full_seconds,
        "full_overlap_speedup": (
            legacy_full_seconds / vectorized_full_seconds
            if vectorized_full_seconds > 0
            else None
        ),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pairs", type=int, default=250_000)
    parser.add_argument(
        "--unique-replacements",
        type=int,
        nargs="+",
        default=[5_000, 20_000],
    )
    parser.add_argument("--seed", type=int, default=20260720)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if args.pairs <= 0 or any(value <= 0 for value in args.unique_replacements):
        parser.error("pair and replacement counts must be positive")
    payload = {
        "schema_version": "formal_pair_overlap_benchmark_v1",
        "seed": args.seed,
        "cases": [
            _case(
                pair_count=args.pairs,
                unique_replacements=value,
                seed=args.seed,
            )
            for value in args.unique_replacements
        ],
    }
    text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
