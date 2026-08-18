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
from algobench.ml.linear_models import RIDGE_LAMBDAS
from algobench.ml.metrics import (
    average_rank, daily_rankic_columns_against_ranked_returns,
)
from algobench.ml.model_adapters import PredictiveCandidate
from algobench.ml.predictive_execution_v2 import (
    _batched_ae_predictions, _fit_shared_ae_candidates,
)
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
        "float32_matmul_precision": torch.get_float32_matmul_precision(),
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


def complete(args: argparse.Namespace) -> int:
    """Measure the production AE task boundary on the real largest fold."""

    import torch

    manifest_path = args.dataset_root / "dataset/MANIFEST.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    fold = max(
        (_fold_payload(item) for item in inner_walk_forward(
            _parse_dates(manifest["development_dates"])
        )),
        key=lambda item: len(item["train_dates"]),
    )
    dataset = DevelopmentDataset(
        manifest,
        args.dataset_root / "dataset/features_same_day_robust_z_clip10",
        args.dataset_root / "dataset/labels_development",
        shared_weight_cache_root=args.dataset_root / ".performance_cache/weights",
        shared_fit_cache_root=args.dataset_root / ".performance_cache/fits",
    )
    fit_data = {args.half_life: dataset.fit_data(
        fold["train_dates"], args.half_life,
    )}
    validation_dates = tuple(fold["validation_dates"])
    validation_days = {
        value: dataset.day(value) for value in validation_dates
    }
    validation_return_ranks = {
        value: average_rank(
            day.raw_return[day.evaluation_mask]
        )
        for value, day in validation_days.items() if day.data_valid
    }
    candidates = tuple(
        PredictiveCandidate(
            candidate_id=f"{family}:K{args.latent_dimension}:L{index}",
            family=family,
            base_id=f"{family}:K{args.latent_dimension}",
            half_life=args.half_life,
            hyperparameters={
                "dimension": args.latent_dimension,
                "normalized_lambda": value,
            },
            checkpoint=None,
            order=family_index * len(RIDGE_LAMBDAS) + index,
        )
        for family_index, family in enumerate(("ae_ridge", "raw_plus_ae_ridge"))
        for index, value in enumerate(RIDGE_LAMBDAS)
    )
    runs = []
    for repeat in range(1, 3):
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
        started = time.perf_counter()
        predictors, _, solve_seconds, statistics_seconds = (
            _fit_shared_ae_candidates(
                candidates, fit_data, seed=args.seed,
                fit_context_id=f"real-largest:{fold['fold_id']}",
                device="cuda:0",
            )
        )
        fit_seconds = time.perf_counter() - started
        started_prediction = time.perf_counter()
        predictions = _batched_ae_predictions(
            candidates, predictors, validation_days, validation_dates,
        )
        prediction_seconds = time.perf_counter() - started_prediction
        started_evaluation = time.perf_counter()
        rankics = {}
        for date_value in validation_dates:
            day = validation_days[date_value]
            if not day.data_valid:
                values = np.full(len(candidates), np.nan, dtype=np.float64)
            else:
                evaluation_within_prediction = day.evaluation_mask[
                    day.prediction_mask
                ]
                matrix = np.column_stack([
                    predictions[candidate.candidate_id, date_value][
                        evaluation_within_prediction
                    ]
                    for candidate in candidates
                ])
                values = daily_rankic_columns_against_ranked_returns(
                    matrix, validation_return_ranks[date_value],
                )
            rankics.update({
                (candidate.candidate_id, date_value): float(values[index])
                for index, candidate in enumerate(candidates)
            })
        evaluation_seconds = time.perf_counter() - started_evaluation
        digest = hashlib.sha256()
        representative = predictors[candidates[0].candidate_id]
        digest.update(_state_hash(representative.autoencoder).encode("ascii"))
        for candidate in candidates:
            predictor = predictors[candidate.candidate_id]
            digest.update(np.ascontiguousarray(
                predictor.ridge.coefficient, dtype=np.float64,
            ).view(np.uint8))
            digest.update(np.float64(predictor.ridge.intercept).tobytes())
            for date_value in validation_dates:
                digest.update(np.ascontiguousarray(
                    predictions[candidate.candidate_id, date_value],
                    dtype=np.float64,
                ).view(np.uint8))
                digest.update(np.float64(
                    rankics[candidate.candidate_id, date_value]
                ).tobytes())
        torch.cuda.synchronize()
        runs.append({
            "repeat": repeat,
            "latent_dimension": args.latent_dimension,
            "solve_seconds": solve_seconds,
            "statistics_seconds": statistics_seconds,
            "complete_fit_seconds": fit_seconds,
            "batched_prediction_seconds": prediction_seconds,
            "daily_rankic_seconds": evaluation_seconds,
            "wall_seconds": time.perf_counter() - started,
            "peak_rss_bytes": int(
                resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
            ),
            "peak_cuda_allocated_bytes": int(torch.cuda.max_memory_allocated()),
            "state_coefficients_predictions_rankic_sha256": digest.hexdigest(),
        })
    exact = (
        runs[0]["state_coefficients_predictions_rankic_sha256"]
        == runs[1]["state_coefficients_predictions_rankic_sha256"]
    )
    payload = {
        "schema_version": "intraday_ml_real_ae_complete_task_gate_v3",
        "status": "pass" if exact else "fail",
        "backend": "cuda:0",
        "business_revision": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
        ).strip(),
        "synthetic_or_sampled_data_used": False,
        "formal_development_started": False,
        "cross_backend_equivalence_claimed": False,
        "same_backend_repeatability_bitwise": exact,
        "dataset_manifest_sha256": sha256_file(manifest_path),
        "fold_id": fold["fold_id"],
        "training_rows": int(fit_data[args.half_life][0].shape[0]),
        "feature_count": 127,
        "half_life": args.half_life,
        "latent_dimension": args.latent_dimension,
        "batch_size": AEContract.batch_size,
        "candidate_count": len(candidates),
        "prediction_mode": (
            "one_combined_validation_encoding_and_one_coefficient_matrix_gemm_"
            "per_representation_head_family"
        ),
        "daily_rankic_included_in_wall": True,
        "runs": runs,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0 if exact else 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    work = sub.add_parser("worker")
    execute = sub.add_parser("run")
    full = sub.add_parser("complete")
    for item in (work, execute):
        item.add_argument("--dataset-root", type=Path, required=True)
        item.add_argument("--half-life", type=int, default=20)
        item.add_argument("--latent-dimension", type=int, default=40)
        item.add_argument("--seed", type=int, default=20260804)
        item.add_argument("--batch-size", type=int, default=AEContract.batch_size)
    work.add_argument("--output", type=Path, required=True)
    execute.add_argument("--output-root", type=Path, required=True)
    full.add_argument("--dataset-root", type=Path, required=True)
    full.add_argument("--output", type=Path, required=True)
    full.add_argument("--half-life", type=int, default=20)
    full.add_argument("--latent-dimension", type=int, default=40)
    full.add_argument("--seed", type=int, default=20260804)
    args = parser.parse_args()
    if args.command == "worker":
        return worker(args)
    if args.command == "complete":
        return complete(args)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
