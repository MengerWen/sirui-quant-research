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


def _development_arrays(
    source_root: Path,
    registry_path: Path,
    rows: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, object]]:
    from algobench.ml.contracts import derive_total127_inventory
    from algobench.ml.data import join_development_day, read_development_label_day, read_factor_day
    from algobench.ml.preprocessing import transform_feature_day, transform_target_day

    interval_path = source_root / "run/history_contract/INTERVAL_CONTRACT.json"
    interval = json.loads(interval_path.read_text(encoding="utf-8"))
    dates = [
        str(value) for value in interval["trading_dates"]
        if str(value) <= "2026-03-20"
    ]
    factor_ids = tuple(
        str(item["factor_id"]) for item in derive_total127_inventory(registry_path)
    )
    if len(factor_ids) != 127:
        raise RuntimeError("full-scale benchmark inventory is not total127")
    x = np.empty((rows, len(factor_ids)), dtype=np.float64)
    y = np.empty(rows, dtype=np.float64)
    selected_dates: list[str] = []
    offset = 0
    for value in dates:
        features = read_factor_day(source_root, value, factor_ids)
        labels = read_development_label_day(source_root, value)
        joined, audit = join_development_day(features, labels, value=value)
        if audit["left_only"] or audit["right_only"]:
            raise RuntimeError(f"full-scale benchmark source join differs on {value}")
        raw_x = joined.loc[:, list(factor_ids)].to_numpy(dtype=np.float64, copy=True)
        raw_y = joined["raw_return"].to_numpy(dtype=np.float64, copy=True)
        transformed_x = transform_feature_day(raw_x).values
        transformed_y = transform_target_day(raw_y, n_source_x_rows=len(joined)).values
        eligible = np.isfinite(raw_y) & np.isfinite(transformed_y)
        day_x = np.asarray(transformed_x[eligible], dtype=np.float64)
        day_y = np.asarray(transformed_y[eligible], dtype=np.float64)
        take = min(day_x.shape[0], rows - offset)
        if take:
            x[offset:offset + take] = day_x[:take]
            y[offset:offset + take] = day_y[:take]
            offset += take
            selected_dates.append(value)
        if offset == rows:
            break
    if offset != rows:
        raise RuntimeError(f"only {offset} eligible Development rows available; requested {rows}")
    weight = np.linspace(0.5, 1.5, rows, dtype=np.float64)
    identity = {
        "source_root": str(source_root.resolve()),
        "interval_contract_path": str(interval_path.resolve()),
        "interval_contract_sha256": _sha256(interval_path),
        "registry_path": str(registry_path.resolve()),
        "registry_sha256": _sha256(registry_path),
        "selected_dates": selected_dates,
        "development_cutoff": "2026-03-20",
    }
    return x, y, weight, identity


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
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--source", type=Path)
    source.add_argument("--source-root", type=Path)
    parser.add_argument(
        "--registry",
        type=Path,
        default=ROOT / "PLAN/factor_preregister_intraday_open5m_count_proxy_v2.yaml",
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rows", type=int, required=True)
    parser.add_argument("--row-block-size", type=int, default=50_000)
    parser.add_argument("--compare-reference", action="store_true")
    args = parser.parse_args()
    if args.rows <= 0 or args.row_block_size <= 0:
        parser.error("rows and row-block-size must be positive")
    if args.source is not None:
        x, y, weight = _arrays(args.source, args.rows)
        source_identity: dict[str, object] = {
            "source_path": str(args.source.resolve()),
            "source_sha256": _sha256(args.source),
            "assembly": "exact_npz_tiling",
        }
    else:
        x, y, weight, source_identity = _development_arrays(
            args.source_root, args.registry, args.rows,
        )
    prediction_x = np.array(x[: min(2_048, args.rows)], copy=True)
    chunked, chunked_wall, chunked_cpu = _fit(
        x, y, weight, row_block_size=args.row_block_size,
    )
    chunked_prediction = chunked.predict(prediction_x)
    result: dict[str, object] = {
        "schema_version": "intraday_ml_pspline_chunk_benchmark_v1",
        "source_identity": source_identity,
        "rows": args.rows,
        "features": int(x.shape[1]),
        "interior_knots": 8,
        "design_columns": int(x.shape[1] * 11),
        "smoothness_lambda": 0.1,
        "row_block_size": args.row_block_size,
        "input_logical_hash": logical_hash({
            "source_identity": source_identity,
            "rows": args.rows,
            "weight": "linspace_0.5_1.5_float64",
            "x_sha256": hashlib.sha256(np.ascontiguousarray(x).view(np.uint8)).hexdigest(),
            "y_sha256": hashlib.sha256(np.ascontiguousarray(y).view(np.uint8)).hexdigest(),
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
