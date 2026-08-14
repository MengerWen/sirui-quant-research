#!/usr/bin/env python3
"""Build a study-free real Development AE subset and compare frozen CPU/CUDA backends."""

from __future__ import annotations

import argparse
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import threading
import time
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_new(path: Path, payload: dict[str, Any]) -> None:
    if path.exists():
        raise RuntimeError(f"immutable artifact already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def configure_worker_device_visibility(device: str) -> str | None:
    """Enforce CPU-only CUDA isolation before importing torch."""

    if device == "cpu":
        os.environ["CUDA_VISIBLE_DEVICES"] = ""
    elif device != "cuda:0":
        raise ValueError("AE benchmark device must be cpu or cuda:0")
    return os.environ.get("CUDA_VISIBLE_DEVICES")


def build_subset(args: argparse.Namespace) -> int:
    import numpy as np
    from algobench.ml.contracts import derive_total127_inventory, logical_hash
    from algobench.ml.data import join_development_day, read_development_label_day, read_factor_day
    from algobench.ml.preprocessing import transform_feature_day, transform_target_day
    from algobench.ml.weights import date_balanced_decay_weights

    output = args.output.resolve()
    if output.exists():
        raise RuntimeError(f"immutable AE input already exists: {output}")
    interval_path = args.source_root / "run/history_contract/INTERVAL_CONTRACT.json"
    interval = json.loads(interval_path.read_text(encoding="utf-8"))
    dates = [str(item) for item in interval["trading_dates"] if str(item) <= "2026-03-20"]
    factor_ids = tuple(str(item["factor_id"]) for item in derive_total127_inventory(args.registry))
    features: list[np.ndarray] = []
    row_dates: list[np.ndarray] = []
    rows = 0
    for value in dates:
        frame = read_factor_day(args.source_root, value, factor_ids)
        labels = read_development_label_day(args.source_root, value)
        joined, audit = join_development_day(frame, labels, value=value)
        if audit["left_only"] or audit["right_only"]:
            raise RuntimeError(f"Development join differs on {value}")
        raw_x = joined.loc[:, list(factor_ids)].to_numpy(dtype=np.float64, copy=True)
        raw_y = joined["raw_return"].to_numpy(dtype=np.float64, copy=True)
        x = transform_feature_day(raw_x).values
        y = transform_target_day(raw_y, n_source_x_rows=len(joined)).values
        eligible = np.isfinite(raw_y) & np.isfinite(y)
        day_x = np.asarray(x[eligible], dtype=np.float32)
        take = min(day_x.shape[0], args.rows - rows)
        if take:
            features.append(np.array(day_x[:take], copy=True))
            row_dates.append(np.full(take, value, dtype="U10"))
            rows += take
        if rows == args.rows:
            break
    if rows != args.rows:
        raise RuntimeError(f"only {rows} eligible rows available; requested {args.rows}")
    x_all = np.concatenate(features)
    dates_all = np.concatenate(row_dates)
    date_objects = tuple(date.fromisoformat(str(item)) for item in dates_all)
    weight = date_balanced_decay_weights(
        date_objects, np.ones(rows, dtype=bool), half_life=args.half_life,
    ).values.astype(np.float32)
    output.parent.mkdir(parents=True, exist_ok=True)
    np.savez(output, x=x_all, row_dates=dates_all, weight=weight)
    manifest = {
        "schema_version": "intraday_ml_ae_gpu_input_v1", "rows": rows, "features": 127,
        "date_count": len(set(dates_all.tolist())), "first_date": str(dates_all[0]),
        "last_date": str(dates_all[-1]), "half_life": args.half_life,
        "source_root": str(args.source_root.resolve()), "source_interval_sha256": _sha256(interval_path),
        "registry_sha256": _sha256(args.registry), "npz_path": str(output), "npz_sha256": _sha256(output),
        "input_logical_hash": logical_hash({
            "x": hashlib.sha256(np.ascontiguousarray(x_all).view(np.uint8)).hexdigest(),
            "dates": hashlib.sha256(np.ascontiguousarray(dates_all).view(np.uint8)).hexdigest(),
            "weight": hashlib.sha256(np.ascontiguousarray(weight).view(np.uint8)).hexdigest(),
        }),
    }
    _write_new(output.with_suffix(".manifest.json"), manifest)
    print(json.dumps(manifest, sort_keys=True))
    return 0


def _gpu_samples(stop: threading.Event, samples: list[tuple[int, int]]) -> None:
    while not stop.wait(0.2):
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used", "--format=csv,noheader,nounits", "--id=0"],
            capture_output=True, text=True, check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            try:
                utilization, memory = result.stdout.strip().split(",", maxsplit=1)
                samples.append((int(utilization.strip()), int(memory.strip())))
            except ValueError:
                pass


def worker(args: argparse.Namespace) -> int:
    cuda_visible_devices = configure_worker_device_visibility(args.device)
    import numpy as np
    import torch
    from algobench.ml.autoencoders import fit_autoencoder

    with np.load(args.input) as archive:
        x = np.array(archive["x"], dtype=np.float32, copy=True)
        row_dates = np.array(archive["row_dates"], copy=True)
        weight = np.array(archive["weight"], dtype=np.float32, copy=True)
    if args.device == "cuda:0":
        torch.cuda.set_device(torch.device(args.device))
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()
    samples: list[tuple[int, int]] = []
    stop = threading.Event()
    sampler = None
    if args.device == "cuda:0":
        sampler = threading.Thread(target=_gpu_samples, args=(stop, samples), daemon=True)
        sampler.start()
    wall_start, cpu_start = time.perf_counter(), time.process_time()
    model, metadata = fit_autoencoder(
        x, row_dates.tolist(), weight, latent_dimension=args.latent_dimension,
        seed=args.seed, device=args.device, batch_size=args.batch_size,
    )
    if args.device == "cuda:0":
        torch.cuda.synchronize()
    wall_seconds = time.perf_counter() - wall_start
    cpu_seconds = time.process_time() - cpu_start
    stop.set()
    if sampler is not None:
        sampler.join(timeout=2.0)
    state = hashlib.sha256()
    for name, value in model.state_dict().items():
        array = value.detach().cpu().numpy()
        state.update(name.encode("utf-8"))
        state.update(array.dtype.str.encode("ascii"))
        state.update(json.dumps(array.shape).encode("ascii"))
        state.update(np.ascontiguousarray(array).view(np.uint8))
    model.eval()
    target_device = torch.device(args.device)
    with torch.no_grad():
        prediction = model(torch.from_numpy(x[:2048]).to(target_device)).cpu().numpy()
    payload = {
        "schema_version": "intraday_ml_ae_backend_worker_v1", "device": args.device,
        "rows": int(x.shape[0]), "latent_dimension": args.latent_dimension, "seed": args.seed,
        "batch_size": args.batch_size,
        "wall_seconds": wall_seconds, "cpu_seconds": cpu_seconds,
        "peak_rss_kib": int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss),
        "state_sha256": state.hexdigest(),
        "prediction_sha256": hashlib.sha256(np.ascontiguousarray(prediction).view(np.uint8)).hexdigest(),
        "prediction_probe": np.asarray(prediction).ravel()[:2048].astype(float).tolist(),
        "selected_epoch": metadata["selected_epoch"], "monitor_losses": metadata["monitor_losses"],
        "deterministic_algorithms": torch.are_deterministic_algorithms_enabled(),
        "torch_version": torch.__version__, "compiled_cuda": torch.version.cuda,
        "cuda_visible_devices": cuda_visible_devices,
        "driver_version": (
            torch.cuda.driver_version()
            if args.device == "cuda:0" and hasattr(torch.cuda, "driver_version")
            else None
        ),
        "peak_cuda_allocated_bytes": torch.cuda.max_memory_allocated() if args.device == "cuda:0" else 0,
        "gpu_utilization_samples": len(samples),
        "gpu_utilization_mean_percent": (
            sum(item[0] for item in samples) / len(samples) if samples else None
        ),
        "gpu_utilization_peak_percent": max((item[0] for item in samples), default=None),
        "nvidia_smi_peak_memory_mib": max((item[1] for item in samples), default=None),
    }
    _write_new(args.output, payload)
    print(json.dumps(payload, sort_keys=True))
    return 0


def run_comparison(args: argparse.Namespace) -> int:
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    runs = (("cpu", "cpu.json"), ("cuda:0", "gpu_1.json"), ("cuda:0", "gpu_2.json"))
    for device, name in runs:
        output = output_root / name
        command = [
            sys.executable, str(Path(__file__).resolve()), "worker", "--input", str(args.input),
            "--output", str(output), "--device", device,
            "--latent-dimension", str(args.latent_dimension), "--seed", str(args.seed),
            "--batch-size", str(args.batch_size),
        ]
        result = subprocess.run(command, check=False)
        if result.returncode != 0:
            raise RuntimeError(f"AE backend worker failed: {device} exit={result.returncode}")
    cpu = json.loads((output_root / "cpu.json").read_text(encoding="utf-8"))
    gpu_one = json.loads((output_root / "gpu_1.json").read_text(encoding="utf-8"))
    gpu_two = json.loads((output_root / "gpu_2.json").read_text(encoding="utf-8"))
    cpu_probe = [float(item) for item in cpu["prediction_probe"]]
    gpu_probe = [float(item) for item in gpu_one["prediction_probe"]]
    if len(cpu_probe) != len(gpu_probe) or not cpu_probe:
        raise RuntimeError("AE CPU/GPU prediction probes are unaligned")
    cross_max_abs = max(abs(left - right) for left, right in zip(cpu_probe, gpu_probe, strict=True))
    cross_tolerance_pass = all(
        abs(left - right) <= 1.0e-5 + 1.0e-4 * abs(left)
        for left, right in zip(cpu_probe, gpu_probe, strict=True)
    )
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    summary = {
        "schema_version": "intraday_ml_ae_gpu_comparison_v1",
        "status": "pass",
        "business_run_revision": revision,
        "observational_comparison_only": True,
        "input_path": str(args.input.resolve()), "input_sha256": _sha256(args.input),
        "cpu_wall_seconds": cpu["wall_seconds"], "gpu_wall_seconds": gpu_one["wall_seconds"],
        "gpu_speedup": cpu["wall_seconds"] / gpu_one["wall_seconds"],
        "gpu_repeat_state_exact": gpu_one["state_sha256"] == gpu_two["state_sha256"],
        "gpu_repeat_prediction_exact": gpu_one["prediction_sha256"] == gpu_two["prediction_sha256"],
        "gpu_selected_epoch_exact": gpu_one["selected_epoch"] == gpu_two["selected_epoch"],
        "cpu_gpu_cross_backend_equal": cpu["state_sha256"] == gpu_one["state_sha256"],
        "cpu_gpu_prediction_probe_count": len(cpu_probe),
        "cpu_gpu_prediction_max_abs": cross_max_abs,
        "cpu_gpu_prediction_tolerance": {"atol": 1.0e-5, "rtol": 1.0e-4},
        "cpu_gpu_prediction_tolerance_pass": cross_tolerance_pass,
        "gpu_peak_cuda_allocated_bytes": max(gpu_one["peak_cuda_allocated_bytes"], gpu_two["peak_cuda_allocated_bytes"]),
        "gpu_utilization_samples": gpu_one["gpu_utilization_samples"] + gpu_two["gpu_utilization_samples"],
        "gpu_utilization_mean_percent": max(
            value for value in (gpu_one["gpu_utilization_mean_percent"], gpu_two["gpu_utilization_mean_percent"])
            if value is not None
        ),
        "gpu_utilization_peak_percent": max(gpu_one["gpu_utilization_peak_percent"], gpu_two["gpu_utilization_peak_percent"]),
        "nvidia_smi_peak_memory_mib": max(gpu_one["nvidia_smi_peak_memory_mib"], gpu_two["nvidia_smi_peak_memory_mib"]),
        "determinism_pass": (
            gpu_one["state_sha256"] == gpu_two["state_sha256"]
            and gpu_one["prediction_sha256"] == gpu_two["prediction_sha256"]
            and gpu_one["selected_epoch"] == gpu_two["selected_epoch"]
        ),
        "speedup_gate_at_least_4x": cpu["wall_seconds"] / gpu_one["wall_seconds"] >= 4.0,
        "restricted_label_roles_opened": [],
        "formal_research_run_started": False,
    }
    passed = bool(
        summary["determinism_pass"]
        and summary["cpu_gpu_prediction_tolerance_pass"]
        and summary["gpu_utilization_samples"] > 0
    )
    # GPU utilization and VRAM measurements are mandatory even when speedup is
    # merely observational.
    passed = bool(
        passed
        and summary["gpu_utilization_peak_percent"] is not None
        and summary["nvidia_smi_peak_memory_mib"] is not None
        and summary["gpu_peak_cuda_allocated_bytes"] > 0
    )
    summary["status"] = "pass" if passed else "fail"
    equivalence_path = output_root / "AE_GPU_EQUIVALENCE.json"
    _write_new(equivalence_path, summary)
    _write_new(output_root / "AE_CANARY_RESULT.json", {
        "schema_version": "intraday_ml_ae_canary_result_v1",
        "status": "complete" if passed else "failed",
        "business_run_revision": revision,
        "equivalence_path": str(equivalence_path),
        "equivalence_sha256": _sha256(equivalence_path),
        "restricted_label_roles_opened": [],
        "eligible_as_parent": False,
        "parent_eligibility": "canary_not_parent",
    })
    print(json.dumps(summary, sort_keys=True))
    return 0 if passed else 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    build = subparsers.add_parser("build")
    build.add_argument("--source-root", type=Path, required=True)
    build.add_argument("--registry", type=Path, required=True)
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--rows", type=int, default=100_000)
    build.add_argument("--half-life", type=int, default=60)
    build.add_argument("--expected-revision")
    work = subparsers.add_parser("worker")
    work.add_argument("--input", type=Path, required=True)
    work.add_argument("--output", type=Path, required=True)
    work.add_argument("--device", choices=("cpu", "cuda:0"), required=True)
    work.add_argument("--latent-dimension", type=int, default=20)
    work.add_argument("--seed", type=int, default=20260804)
    work.add_argument("--batch-size", type=int, default=8192)
    run = subparsers.add_parser("run")
    run.add_argument("--input", type=Path, required=True)
    run.add_argument("--output-root", type=Path, required=True)
    run.add_argument("--latent-dimension", type=int, default=20)
    run.add_argument("--seed", type=int, default=20260804)
    run.add_argument("--batch-size", type=int, default=8192)
    run.add_argument("--expected-revision")
    args = parser.parse_args()
    if getattr(args, "expected_revision", None) is not None:
        revision = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True,
        ).strip()
        status = subprocess.check_output(
            ["git", "status", "--porcelain=v1"], cwd=ROOT, text=True,
        ).strip()
        if revision != args.expected_revision or status:
            raise RuntimeError("AE canary checkout differs or is not clean")
    if args.command == "build":
        return build_subset(args)
    if args.command == "worker":
        return worker(args)
    return run_comparison(args)


if __name__ == "__main__":
    raise SystemExit(main())
