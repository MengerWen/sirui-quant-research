#!/usr/bin/env python3
"""在完整真实日期上比较准备阶段资源配置，不发布日提交或释放源数据。"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.formal_audit_retention import (
    _prepare_v2_receipt, _commit_local, migrate_legacy_retention,
    retention_outbox_dir, verified_retention,
)
from algobench.formal_day_buckets import formal_day_bucket_root
from algobench.formal_raw_bank_startup import file_identity
from algobench.ml.artifacts import atomic_write_json
from algobench.prescreen_runtime import ObjectPublication, publish_file
from retire_open5m_raw_bank_audits import _configure_native, _read_manifest, _memory_current


def prepare(spec, day):
    started = time.perf_counter()
    output, outbox = Path(spec["run_root"]), Path(spec["work"]) / "outbox"
    root = formal_day_bucket_root(output, day, window_token=spec["window_token"])
    local = retention_outbox_dir(outbox, root)
    manifest = _read_manifest(output, day, spec["window_token"])
    if spec["kind"] == "legacy":
        source = retention_outbox_dir(spec["source_outbox"], root)
        shutil.copytree(source, local)
        receipt = migrate_legacy_retention(output, manifest, outbox_root=outbox)
    else:
        if (root / "retention.json").exists() or not (root / "manifest.json").exists():
            raise ValueError("audit benchmark requires complete unreleased details")
        receipt = _prepare_v2_receipt(output, manifest, root=root, outbox=local,
                                      workers=spec["workers"])
        _commit_local(local, receipt)
    verified_retention(local, local=True)
    return {"date": day, "wall_seconds": time.perf_counter() - started,
            "row_counts": receipt["row_counts"], "retained_files": receipt["retained_files"],
            "factor_panel": receipt["factor_panel"], "l2_availability": receipt["l2_availability"],
            "quality_checks": receipt["quality_checks"],
            "telemetry_content_sha256": receipt["telemetry_content_sha256"]}


def trial(spec):
    _configure_native(spec["native_threads"])
    if spec["workers"] * spec["native_threads"] > 16:
        raise ValueError("candidate exceeds the 16-core CPU budget")
    if _memory_current() + min(spec["workers"], len(spec["dates"])) * 4 * 1024**3 > 92 * 1024**3:
        raise RuntimeError("candidate exceeds conservative memory admission")
    started = time.perf_counter()
    if spec["kind"] == "legacy":
        with ProcessPoolExecutor(max_workers=spec["workers"],
                                 mp_context=multiprocessing.get_context("spawn"),
                                 initializer=_configure_native, initargs=(spec["native_threads"],)) as pool:
            rows = list(pool.map(prepare, [spec] * len(spec["dates"]), spec["dates"]))
    else:
        rows = [prepare(spec, day) for day in spec["dates"]]
    from threadpoolctl import threadpool_info
    result = {"rows": rows, "wall_seconds": time.perf_counter() - started,
              "native_pools": threadpool_info(), "source_released": False,
              "full_business_acceptance": False, "measurement_scope": "complete-day-preparation"}
    atomic_write_json(Path(spec["work"]) / "result.json", result)


def _publish(path, destination, publication):
    sha = file_identity(path)["file_sha256"]
    publish_file(path, destination / "generations" / sha / path.name,
                 expected_sha256=sha, object_publication=publication, prepare_parent=False)
    pointer = path.with_name(path.name + ".commit.json")
    atomic_write_json(pointer, {"path": str(destination / "generations" / sha / path.name), "sha256": sha})
    publish_file(pointer, destination / pointer.name, expected_sha256=file_identity(pointer)["file_sha256"],
                 object_publication=publication, prepare_parent=False)


def _resources():
    if sys.platform != "linux":
        return {}
    relative = next(line[3:] for line in Path("/proc/self/cgroup").read_text().splitlines()
                    if line.startswith("0::"))
    scope = Path("/sys/fs/cgroup") / relative.lstrip("/")
    cpu = dict(line.split() for line in (scope / "cpu.stat").read_text().splitlines())
    return {"cpu_usage_usec": int(cpu["usage_usec"]), "throttled_usec": int(cpu["throttled_usec"]),
            "memory_current_bytes": int((scope / "memory.current").read_text())}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial-spec", type=Path)
    parser.add_argument("--run-root", type=Path)
    parser.add_argument("--source-outbox", type=Path)
    parser.add_argument("--work", type=Path)
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--kind", choices=("legacy", "audit"))
    parser.add_argument("--dates", nargs="+")
    parser.add_argument("--candidates", nargs="+", default=["4x1", "8x1", "12x1", "16x1", "8x2", "4x4"])
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--window-token", default="win_0930_0935")
    parser.add_argument("--object-publication-mount")
    parser.add_argument("--object-publication-prefix")
    args = parser.parse_args(argv)
    if args.trial_spec:
        trial(json.loads(args.trial_spec.read_text(encoding="utf-8")))
        return
    if not all((args.run_root, args.source_outbox, args.work, args.destination, args.kind, args.dates,
                args.object_publication_mount, args.object_publication_prefix)):
        parser.error("benchmark requires source, work, destination, dates and object mapping")
    if args.repeats < 1:
        parser.error("repeats must be positive")
    args.work.mkdir(parents=True, exist_ok=False)
    publication = ObjectPublication(args.object_publication_mount, args.object_publication_prefix)
    state = {"schema_version": "old-factor-resource-comparison-v1", "kind": args.kind,
             "status": "running", "current_trial": None, "completed": [],
             "measurement_scope": "complete-day-preparation", "full_business_acceptance": False,
             "revision": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()}
    baseline = None
    status_path = args.work / "status.json"
    try:
        for repeat in range(args.repeats):
            for candidate in args.candidates:
                workers, native = map(int, candidate.split("x"))
                if not 1 <= workers <= 16 or not 1 <= native <= 4 or workers * native > 16:
                    raise ValueError("invalid CPU resource candidate")
                name = f"{args.kind}-{candidate}-r{repeat + 1}"
                work = args.work / name
                work.mkdir()
                spec = {"kind": args.kind, "run_root": str(args.run_root), "source_outbox": str(args.source_outbox),
                        "work": str(work), "dates": args.dates, "window_token": args.window_token,
                        "workers": workers, "native_threads": native}
                spec_path = work / "spec.json"
                atomic_write_json(spec_path, spec)
                state["current_trial"] = name
                atomic_write_json(status_path, state)
                _publish(status_path, args.destination, publication)
                env = os.environ.copy()
                for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS",
                            "BLIS_NUM_THREADS", "NUMBA_NUM_THREADS"):
                    env[key] = str(native)
                started = time.perf_counter()
                before = _resources()
                memory_peak = before.get("memory_current_bytes", 0)
                tmp_peak = 0
                with (work / "trial.log").open("wb") as log:
                    with subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--trial-spec", str(spec_path)],
                                          env=env, stdout=log, stderr=subprocess.STDOUT) as process:
                        while process.poll() is None:
                            memory_peak = max(memory_peak, _resources().get("memory_current_bytes", 0))
                            tmp_peak = max(tmp_peak, sum(path.stat().st_size for path in work.rglob("*") if path.is_file()))
                            time.sleep(0.5)
                        if process.returncode:
                            raise RuntimeError(f"resource trial failed: {name}, exit={process.returncode}")
                after = _resources()
                result = json.loads((work / "result.json").read_text(encoding="utf-8"))
                signature = [{key: value for key, value in row.items() if key != "wall_seconds"}
                             for row in result["rows"]]
                if baseline is None:
                    baseline = signature
                if signature != baseline:
                    raise ValueError("complete-day tables or protected identities differ between candidates")
                result.update(trial=name, process_wall_seconds=time.perf_counter() - started, exact_equal=True)
                result["sampled_memory_peak_bytes"] = memory_peak
                result["sampled_tmp_peak_bytes"] = tmp_peak
                if before and after:
                    cpu_seconds = (after["cpu_usage_usec"] - before["cpu_usage_usec"]) / 1e6
                    result.update(cpu_seconds=cpu_seconds,
                                  effective_cores=cpu_seconds / result["process_wall_seconds"],
                                  throttled_seconds=(after["throttled_usec"] - before["throttled_usec"]) / 1e6)
                state["completed"].append(result)
                atomic_write_json(status_path, state)
                _publish(status_path, args.destination, publication)
                _publish(work / "trial.log", args.destination / name, publication)
                # 统计与保护哈希已持久化；这些表仅为可重建的性能测试中间文件。
                transient = work / "outbox"
                if transient.is_dir() and transient.resolve().is_relative_to(args.work.resolve()):
                    shutil.rmtree(transient)
                print(json.dumps({"event": "resource_trial_complete", "trial": name,
                                  "wall_seconds": result["wall_seconds"], "exact_equal": True}), flush=True)
        state["status"] = "diagnostic_comparison_complete"
        state["current_trial"] = None
    except Exception as exc:
        state.update(status="failed", error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        atomic_write_json(status_path, state)
        _publish(status_path, args.destination, publication)


if __name__ == "__main__":
    main()
