#!/usr/bin/env python3
"""Bitwise-repeatability and unit-cost gate for AE on the real largest fold."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import time

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))

from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.ml.autoencoders import AEContract, fit_autoencoder
from algobench.ml.development import DevelopmentDataset, _fold_payload, _parse_dates
from algobench.ml.splits import inner_walk_forward


def _state_hash(model) -> str:
    digest = hashlib.sha256()
    for name, value in model.state_dict().items():
        array = np.ascontiguousarray(value.detach().cpu().numpy())
        digest.update(name.encode("utf-8"))
        digest.update(array.dtype.str.encode("ascii"))
        digest.update(str(array.shape).encode("ascii"))
        digest.update(array.view(np.uint8))
    return digest.hexdigest()


def worker(args: argparse.Namespace) -> int:
    import torch

    manifest_path = args.dataset_root / "dataset/MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    fold = max(
        (_fold_payload(item) for item in inner_walk_forward(_parse_dates(manifest["development_dates"]))),
        key=lambda item: len(item["train_dates"]),
    )
    dataset = DevelopmentDataset(
        manifest,
        args.dataset_root / "dataset/features_same_day_robust_z_clip10",
        args.dataset_root / "dataset/labels_development",
        shared_weight_cache_root=args.dataset_root / ".performance_cache/weights",
        shared_fit_cache_root=args.dataset_root / ".performance_cache/fits",
    )
    x, _, weight, row_dates = dataset.fit_data(fold["train_dates"], args.half_life)
    torch.cuda.set_device(0)
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()
    started = time.perf_counter()
    model, metadata = fit_autoencoder(
        x, row_dates, weight,
        latent_dimension=args.latent_dimension,
        seed=args.seed,
        device="cuda:0",
        batch_size=args.batch_size,
    )
    torch.cuda.synchronize()
    wall = time.perf_counter() - started
    model.eval()
    with torch.no_grad():
        probe = model.encoder(
            torch.from_numpy(
                np.asarray(x[:args.batch_size], dtype=np.float32)
            ).to("cuda:0")
        ).cpu().numpy()
    payload = {
        "schema_version": "intraday_ml_real_ae_gpu_worker_v2",
        "device": "cuda:0",
        "training_rows": int(x.shape[0]),
        "feature_count": int(x.shape[1]),
        "fold_id": fold["fold_id"],
        "half_life": args.half_life,
        "latent_dimension": args.latent_dimension,
        "seed": args.seed,
        "batch_size": args.batch_size,
        "wall_seconds": wall,
        "selected_epoch": metadata["selected_epoch"],
        "state_sha256": _state_hash(model),
        "prediction_sha256": hashlib.sha256(np.ascontiguousarray(probe).view(np.uint8)).hexdigest(),
        "peak_cuda_allocated_bytes": int(torch.cuda.max_memory_allocated()),
        "peak_rss_bytes": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024),
        "torch_version": torch.__version__,
        "compiled_cuda": torch.version.cuda,
        "deterministic_algorithms": bool(torch.are_deterministic_algorithms_enabled()),
    }
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0


def run(args: argparse.Namespace) -> int:
    args.output_root.mkdir(parents=True, exist_ok=True)
    paths = [args.output_root / "run_1.json", args.output_root / "run_2.json"]
    for path in paths:
        command = [
            sys.executable, str(Path(__file__).resolve()), "worker",
            "--dataset-root", str(args.dataset_root), "--output", str(path),
            "--half-life", str(args.half_life),
            "--latent-dimension", str(args.latent_dimension),
            "--seed", str(args.seed),
            "--batch-size", str(args.batch_size),
        ]
        completed = subprocess.run(command, check=False)
        if completed.returncode:
            raise RuntimeError(f"AE repeat worker failed: {completed.returncode}")
    first, second = (
        json.loads(path.read_text(encoding="utf-8")) for path in paths
    )
    exact = (
        first["state_sha256"] == second["state_sha256"]
        and first["prediction_sha256"] == second["prediction_sha256"]
        and first["selected_epoch"] == second["selected_epoch"]
    )
    gpu = subprocess.check_output([
        "nvidia-smi", "--query-gpu=name,uuid,driver_version,memory.total",
        "--format=csv,noheader,nounits", "--id=0",
    ], text=True).strip()
    summary = {
        "schema_version": "intraday_ml_real_ae_gpu_gate_v2",
        "status": "pass" if exact else "fail",
        "backend": "cuda:0",
        "same_backend_repeatability_bitwise": exact,
        "cross_backend_equivalence_claimed": False,
        "synthetic_or_sampled_data_used": False,
        "dataset_manifest_sha256": sha256_file(args.dataset_root / "dataset/MANIFEST.json"),
        "gpu_identity": gpu,
        "runs": [first, second],
        "formal_development_started": False,
        "bridge_final_label_values_opened": False,
    }
    atomic_write_json(args.output_root / "AE_REAL_GATE.json", summary)
    print(json.dumps(summary, sort_keys=True))
    return 0 if exact else 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    work = sub.add_parser("worker")
    execute = sub.add_parser("run")
    for item in (work, execute):
        item.add_argument("--dataset-root", type=Path, required=True)
        item.add_argument("--half-life", type=int, default=20)
        item.add_argument("--latent-dimension", type=int, default=40)
        item.add_argument("--seed", type=int, default=20260804)
        item.add_argument("--batch-size", type=int, default=AEContract.batch_size)
    work.add_argument("--output", type=Path, required=True)
    execute.add_argument("--output-root", type=Path, required=True)
    args = parser.parse_args()
    return worker(args) if args.command == "worker" else run(args)


if __name__ == "__main__":
    raise SystemExit(main())
