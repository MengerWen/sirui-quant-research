#!/usr/bin/env python3
"""Measure the frozen P-spline Gram strategy on a fixed server-side input shard."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import platform
import resource
import sys
import time

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.contracts import logical_hash
from algobench.ml.gam import fit_pspline_gam


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _relative_error(left: np.ndarray, right: np.ndarray) -> float:
    denominator = np.maximum(np.abs(right), np.finfo(np.float64).tiny)
    return float(np.max(np.abs(left - right) / denominator))


def _arrays(source_path: Path, rows: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    with np.load(source_path) as archive:
        source_x = np.asarray(archive["x"], dtype=np.float64)
        source_y = np.asarray(archive["y"], dtype=np.float64)
    repetitions = (rows + source_x.shape[0] - 1) // source_x.shape[0]
    x = np.tile(source_x, (repetitions, 1))[:rows]
    y = np.tile(source_y, repetitions)[:rows]
    weight = np.linspace(0.5, 1.5, rows, dtype=np.float64)
    return x, y, weight


def _fit(
    x: np.ndarray,
    y: np.ndarray,
    weight: np.ndarray,
    *,
    row_block_size: int | None,
):
    started_wall = time.perf_counter()
    started_cpu = time.process_time()
    model = fit_pspline_gam(
        x,
        y,
        weight,
        interior_knots=8,
        smoothness_lambda=0.1,
        gram_row_block_size=row_block_size,
    )
    return model, time.perf_counter() - started_wall, time.process_time() - started_cpu


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rows", type=int, required=True)
    parser.add_argument("--row-block-size", type=int, default=50_000)
    parser.add_argument("--compare-reference", action="store_true")
    args = parser.parse_args()
    if args.rows <= 0 or args.row_block_size <= 0:
        parser.error("rows and row-block-size must be positive")
    x, y, weight = _arrays(args.source, args.rows)
    prediction_x = np.array(x[: min(2_048, args.rows)], copy=True)
    chunked, chunked_wall, chunked_cpu = _fit(
        x, y, weight, row_block_size=args.row_block_size,
    )
    chunked_prediction = chunked.predict(prediction_x)
    result: dict[str, object] = {
        "schema_version": "intraday_ml_pspline_chunk_benchmark_v1",
        "source_path": str(args.source.resolve()),
        "source_sha256": _sha256(args.source),
        "rows": args.rows,
        "features": int(x.shape[1]),
        "interior_knots": 8,
        "design_columns": int(x.shape[1] * 11),
        "smoothness_lambda": 0.1,
        "row_block_size": args.row_block_size,
        "input_logical_hash": logical_hash({
            "source_sha256": _sha256(args.source),
            "rows": args.rows,
            "weight": "linspace_0.5_1.5_float64",
        }),
        "chunked_wall_seconds": chunked_wall,
        "chunked_cpu_seconds": chunked_cpu,
        "peak_rss_kib": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
        "prediction_sha256": hashlib.sha256(
            np.ascontiguousarray(chunked_prediction).view(np.uint8)
        ).hexdigest(),
        "python": platform.python_version(),
        "numpy": np.__version__,
    }
    if args.compare_reference:
        reference, reference_wall, reference_cpu = _fit(
            x, y, weight, row_block_size=None,
        )
        reference_prediction = reference.predict(prediction_x)
        chunked_coefficient = np.concatenate(chunked.coefficients)
        reference_coefficient = np.concatenate(reference.coefficients)
        result["reference"] = {
            "wall_seconds": reference_wall,
            "cpu_seconds": reference_cpu,
            "prediction_max_abs": float(np.max(np.abs(
                chunked_prediction - reference_prediction
            ))),
            "prediction_max_rel": _relative_error(
                chunked_prediction, reference_prediction,
            ),
            "coefficient_max_abs": float(np.max(np.abs(
                chunked_coefficient - reference_coefficient
            ))),
            "coefficient_max_rel": _relative_error(
                chunked_coefficient, reference_coefficient,
            ),
            "edf_abs": abs(
                chunked.effective_degrees_of_freedom
                - reference.effective_degrees_of_freedom
            ),
        }
        result["peak_rss_kib"] = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8",
    )
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
