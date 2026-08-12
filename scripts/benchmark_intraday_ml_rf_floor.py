#!/usr/bin/env python3
"""Measure an immutable lower-cost RF row and its safe compute variants."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from datetime import date
from pathlib import Path
import resource
import time

import numpy as np


ROOT = Path(__file__).resolve().parents[1]


def _array_hash(values: np.ndarray) -> str:
    return hashlib.sha256(np.asarray(values, dtype="<f8").tobytes()).hexdigest()


def _write_new(path: Path, payload: object) -> None:
    if path.exists():
        raise RuntimeError(f"immutable RF floor artifact exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context-npz", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    from algobench.ml.tree_models import fit_random_forest
    from algobench.ml.weights import date_balanced_decay_weights

    with np.load(args.context_npz, allow_pickle=False) as arrays:
        x = np.asarray(arrays["x"], dtype=np.float64)
        y = np.asarray(arrays["y"], dtype=np.float64)
        row_dates = tuple(date.fromisoformat(str(item)) for item in arrays["row_dates"])
    weights = {
        half_life: date_balanced_decay_weights(
            row_dates, np.ones(len(row_dates), dtype=bool), half_life=half_life,
        ).values
        for half_life in (120, 60, 40, 20)
    }
    cases = [
        {"case": f"floor_H{half_life}", "half_life": half_life, "n_jobs": 1, "oob": False}
        for half_life in (120, 60, 40, 20)
    ] + [
        {"case": "oob_reference_H120", "half_life": 120, "n_jobs": 1, "oob": True},
        *(
            {"case": f"threads_{threads}_H120", "half_life": 120, "n_jobs": threads, "oob": False}
            for threads in (2, 4, 8, 12)
        ),
    ]
    records = []
    reference_prediction = None
    for case in cases:
        wall_start, cpu_start = time.perf_counter(), time.process_time()
        model = fit_random_forest(
            x, y, weights[case["half_life"]], max_depth=6,
            min_weight_fraction_leaf=0.003, max_features="sqrt", seed32=20260804,
            n_estimators=500, compute_oob_diagnostic=case["oob"], n_jobs=case["n_jobs"],
        )
        prediction = model.predict(x[:4096])
        if case["half_life"] == 120 and reference_prediction is None:
            reference_prediction = prediction.copy()
        delta = None if case["half_life"] != 120 else float(
            np.max(np.abs(prediction - reference_prediction))
        )
        records.append({
            **case, "wall_seconds": time.perf_counter() - wall_start,
            "cpu_seconds": time.process_time() - cpu_start,
            "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
            "prediction_sha256": _array_hash(prediction),
            "max_abs_prediction_delta_from_H120_single_thread": delta,
            "tree_structure_sha256": hashlib.sha256(b"".join(
                tree.tree_.feature.astype("<i8", copy=False).tobytes()
                + tree.tree_.threshold.astype("<f8", copy=False).tobytes()
                for tree in model.estimators_
            )).hexdigest(),
        })
    payload = {
        "schema_version": "intraday_ml_rf_floor_benchmark_v1", "study_id": None,
        "revision": os.popen(f"git -C '{ROOT}' rev-parse HEAD").read().strip(),
        "context_npz": str(args.context_npz.resolve()), "rows": len(x), "features": x.shape[1],
        "frozen_fastest_structural_row": "RF01", "records": records,
        "restricted_label_roles_opened": [], "formal_research_run_started": False,
    }
    _write_new(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
