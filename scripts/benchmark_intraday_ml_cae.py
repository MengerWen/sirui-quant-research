#!/usr/bin/env python3
"""Study-free deterministic Conditional-AE structural canary."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import sys
import time

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))


def _array_hash(value: np.ndarray) -> str:
    array = np.ascontiguousarray(value)
    digest = hashlib.sha256()
    digest.update(array.dtype.str.encode("ascii"))
    digest.update(json.dumps(array.shape).encode("ascii"))
    digest.update(array.view(np.uint8))
    return digest.hexdigest()


def main() -> int:
    from algobench.ml.autoencoders import fit_conditional_autoencoder
    import torch

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--latent-dimension", type=int, default=5)
    parser.add_argument("--seed", type=int, default=20260804)
    parser.add_argument("--max-epochs", type=int, default=200)
    args = parser.parse_args()
    if args.output.exists():
        raise RuntimeError(f"immutable CAE artifact exists: {args.output}")
    with np.load(args.input, allow_pickle=False) as archive:
        x = np.asarray(archive["x"], dtype=np.float64)
        y = np.asarray(archive["y"], dtype=np.float64)
        dates = np.asarray(archive["row_dates"], dtype="U10")
    _, codes = np.unique(dates, return_inverse=True)
    torch.use_deterministic_algorithms(True)
    torch.set_num_threads(1)
    torch.set_num_interop_threads(1)
    wall_start, cpu_start = time.perf_counter(), time.process_time()
    result = fit_conditional_autoencoder(
        x, y, codes, latent_dimension=args.latent_dimension,
        seed=args.seed, max_epochs=args.max_epochs,
    )
    payload = {
        "schema_version": "intraday_ml_cae_canary_v1", "study_id": None,
        "input_path": str(args.input.resolve()),
        "input_sha256": hashlib.sha256(args.input.read_bytes()).hexdigest(),
        "rows": int(x.shape[0]), "date_count": int(np.unique(codes).size),
        "latent_dimension": args.latent_dimension, "seed": args.seed,
        "epochs": result["epochs"], "wall_seconds": time.perf_counter() - wall_start,
        "cpu_seconds": time.process_time() - cpu_start,
        "peak_rss_kib": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
        "beta_sha256": _array_hash(result["beta"]),
        "factors_sha256": _array_hash(result["factors"]),
        "reconstruction_sha256": _array_hash(result["reconstruction"]),
        "objective_history_sha256": _array_hash(np.asarray(result["objective_history"], dtype=np.float64)),
        "device": "cpu", "role": result["role"],
        "prediction_eligible": result["prediction_eligible"],
        "deterministic_algorithms": torch.are_deterministic_algorithms_enabled(),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_name(f".{args.output.name}.tmp-{os.getpid()}")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, args.output)
    print(json.dumps(payload, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
