#!/usr/bin/env python3
"""Measure complete F40 day tasks through the current calibration entry point."""
from __future__ import annotations

import argparse
import cProfile
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from threading import Lock
from unittest.mock import patch

import numpy as np

import calibrate_open5m_f40_stages as stages
from benchmark_open5m_calibration_v7 import scope_path
from run_guarded import _read_cgroup_resource_snapshot, _resource_usage_delta
from run_open5m_real_data_calibration import load_calibration_kernels
from algobench.ml.artifacts import atomic_write_json
from algobench.artifact_io import ObjectPublication


STAGES = ("episode", "anchor", "cost", "match_1")


@contextmanager
def publication_budget(root, max_bytes):
    """按完整回读后的实际对象字节记账，覆盖同名控制记录的替换。"""
    root = root.resolve()
    factory = ObjectPublication.for_path
    sizes, lock = {}, Lock()
    def total():
        with lock:
            return sum(sizes.values())
    class TrackedPublication:
        def __init__(self, backend):
            self.backend = backend
        def __getattr__(self, name):
            return getattr(self.backend, name)
        def readback_sha256(self, path):
            path = Path(path)
            digest = self.backend.readback_sha256(path)
            reader = self.backend._native_reader()
            size = reader.objects.head(reader.key(path))['bytes']
            with lock:
                sizes[str(path.absolute())] = size
                if sum(sizes.values()) > max_bytes:
                    raise ValueError('F40 bounded benchmark output budget exceeded')
            return digest
    def tracked(path):
        path = Path(path)
        backend = factory(path)
        if backend is not None and backend.native_control_reads and root in path.absolute().parents:
            return TrackedPublication(backend)
        return backend
    backend = factory(root / 'identity.json')
    current = total if backend is not None and backend.native_control_reads else lambda: persistent_output_bytes(root)
    with patch.object(ObjectPublication, 'for_path', side_effect=tracked):
        yield current


def persistent_output_bytes(root):
    publication = ObjectPublication.for_path(root / "identity.json")
    if publication is None or not publication.native_control_reads:
        return sum(path.stat().st_size for path in root.rglob("*") if path.is_file())
    reader = publication._native_reader()
    prefix = reader.key(root / "identity.json").rsplit("/", 1)[0] + "/"
    total, token, seen = 0, None, set()
    while True:
        page = reader.objects.page(prefix, token=token, limit=1000)
        if any(not row["key"].startswith(prefix) for row in page["rows"]):
            raise ValueError("F40 output inventory escaped its owned prefix")
        total += sum(row["bytes"] for row in page["rows"])
        if page["complete"]:
            return total
        token = page["next_token"]
        if not token or token in seen:
            raise ValueError("F40 output inventory did not advance")
        seen.add(token)


def load_reference(root, dates):
    result = json.loads((root / "f40_stages.json").read_text())
    content = {key: value for key, value in result.items() if key != "content_sha256"}
    if hashlib.sha256(stages._canonical(content)).hexdigest() != result["content_sha256"]:
        raise ValueError("F40 reference stage identity differs")
    if not set(dates).issubset(result["dates"]):
        raise ValueError("F40 selected dates are outside the reference")
    if [row["stage"] for row in result["stages"]] != list(STAGES):
        raise ValueError("F40 reference dependency stages differ")
    return result


def compare_reference(root, stage, day, supports, receipt, reference_root):
    from benchmark_open5m_f40_resource_pipeline import compare_stage
    from algobench.formal_calibration_quantiles import WeightedSupportRun
    directory = reference_root / "f40_stages" / stage / f"date={day}"
    prior = json.loads((directory / "receipt.json").read_text())
    for name, field in (("supports.npz", "support_sha256"), ("stock_audit.jsonl", "audit_sha256")):
        if stages.file_sha256(directory / name) != prior[field]:
            raise ValueError("F40 immutable reference content differs")
    with np.load(directory / "supports.npz", allow_pickle=False) as arrays:
        runs = {name: WeightedSupportRun(arrays[name + "_values"], arrays[name + "_weights"], eligible)
                for name, eligible in prior["eligible"].items()}
    return compare_stage((runs, directory / "stock_audit.jsonl", prior),
                         (supports, root / "f40_stages" / stage / f"date={day}" / "stock_audit.jsonl", receipt))


def frozen_reference_stages(args, root, manifests, reference):
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    from algobench.formal_f40_stages import ValidatedF40SourceCache
    import tempfile
    import os
    timings = {}
    with tempfile.TemporaryDirectory(prefix="sirui-f40-inputs-", dir=os.environ.get("SIRUI_F40_TEMP_ROOT")) as local, stages._matching_pool(stages.stage_workers('match_1', args.workers)) as pool:
        cache = ValidatedF40SourceCache(Path(local) / "inputs")
        for row in reference["stages"]:
            started = time.perf_counter()
            parameters = StructuralCalibrationParameters(**row["input_parameters"])
            with stages._stage_pool(pool, row["stage"], args.workers, 1):
                def run_day(day, inputs):
                    path, source = inputs
                    return stages._day_stage(root=root, day=day, source_path=path, source=source,
                        stage=row["stage"], parameters=parameters, theta_length=row["theta40_L_input"],
                        pool=pool, progress_path=args.progress_path.absolute(), input_cache=cache)
                for _ in stages._bounded_days(manifests.items(), run_day,
                        min(stages.stage_concurrency(row["stage"], args.day_concurrency), len(manifests))):
                    pass
            timings[row["stage"]] = time.perf_counter() - started
        timing = dict(stage_wall_seconds=timings, input_cache=cache.telemetry(),
                      stage_workers={stage:stages.stage_workers(stage, args.workers) for stage in STAGES},
                      matching_memory_bytes=stages.F40_GRAPH_MEMORY_BYTES,
                      candidate_memory_bytes_per_worker=stages.F40_CANDIDATE_CACHE_BYTES,
                      shared_process_pool=True,
                      boundary="frozen reference parameters; all date tasks and pool lifecycle; no parameter re-estimation")
    stages._publish_stage_record(root / "f40_stage_timings" / "frozen.json", timing)
    result = dict(parameters=reference["parameters"], theta40_L=reference["theta40_L"],
                  reference_content_sha256=reference["content_sha256"], frozen_reference_parameters=True)
    stages._publish_stage_record(root / "f40_stages.json", result)
    return result


def verify_day_output(root, stage, day, supports, receipt):
    directory = root / "f40_stages" / stage / f"date={day}"
    if stages._read_stage_record(directory / "receipt.json") != receipt:
        raise ValueError("F40 persisted receipt differs")
    for name, field in (("supports.npz", "support_sha256"), ("stock_audit.jsonl", "audit_sha256")):
        if stages.file_sha256(directory / name) != receipt[field]:
            raise ValueError(f"F40 persisted {name} hash differs")
    with np.load(directory / "supports.npz", allow_pickle=False) as arrays:
        expected_names = {name + suffix for name in supports for suffix in ("_values", "_weights")}
        if set(arrays.files) != expected_names:
            raise ValueError("F40 persisted support groups differ")
        for name, run in supports.items():
            if run.eligible_observations != receipt["eligible"][name]:
                raise ValueError("F40 persisted eligible count differs")
            for suffix, attribute in (("_values", "values"), ("_weights", "weights")):
                expected, actual = getattr(run, attribute), arrays[name + suffix]
                if actual.dtype != expected.dtype or actual.shape != expected.shape or actual.tobytes() != expected.tobytes():
                    raise ValueError("F40 persisted support values differ")
    audits = [json.loads(line) for line in (directory / "stock_audit.jsonl").read_text().splitlines()]
    stocks = [row for row in audits if "code" in row]
    if stocks and (len(stocks) != receipt["completed_stocks"] or len({row["code"] for row in stocks}) != len(stocks)):
        raise ValueError("F40 persisted stock coverage differs")
    return sorted(stocks, key=lambda row: row.get("worker_wall_seconds", 0), reverse=True)[:5]


def run(args):
    with publication_budget(args.output_root, args.max_output_bytes) as current_bytes:
        return _run(args, current_bytes)


def _run(args, current_bytes):
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("F40 benchmark checkout differs from pinned revision")
    source = args.source_root.resolve(strict=True)
    root = args.output_root.resolve()
    if root == source or source in root.parents or root in source.parents:
        raise ValueError("F40 benchmark must be outside its immutable source")
    if len(args.dates) != len(set(args.dates)):
        raise ValueError("F40 benchmark dates must be unique")
    reference = load_reference(args.reference_root, args.dates) if args.reference_root else None
    if args.reference_root:
        prior_root = args.reference_root.resolve(strict=True)
        if root == prior_root or root in prior_root.parents or prior_root in root.parents:
            raise ValueError("F40 benchmark must be outside its immutable reference")
    completed = json.loads((source / "STRUCTURAL_COLLECTION_COMPLETE.json").read_text())
    manifest_path = source / "daily_supports" / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if completed["acceptance"].get("passed") is not True or stages.file_sha256(manifest_path) != completed["acceptance"]["manifest_sha256"]:
        raise ValueError("F40 benchmark requires signed structural collection")
    manifests = stages._load_sources(source, args.dates, revision)
    signed_rows = {row["date"]: row for row in manifest["files"]}
    for day, (path, _) in manifests.items():
        if stages.file_sha256(path.parent / "receipt.json") != signed_rows[day]["receipt_sha256"]:
            raise ValueError("F40 benchmark day is not bound to signed collection")
    parameters, kernel = load_calibration_kernels(args.kernel_bundle)
    scope = scope_path()
    root.mkdir(parents=True, exist_ok=False)
    immutable_paths = [manifest_path, source / "STRUCTURAL_COLLECTION_COMPLETE.json",
                       source / "FROZEN_STRUCTURAL_CORE_BUNDLE.json", source / "PAUSED_BEFORE_F40.json"]
    immutable_paths += [p for path, _ in manifests.values() for p in (path, path.parent / "receipt.json")]
    immutable_hashes = {str(path): stages.file_sha256(path) for path in immutable_paths}
    identity = dict(schema_version="f40-daily-timing-baseline-v1", business_revision=revision,
                    source_root=str(source), dates=args.dates, workers=args.workers, component_workers=1,
                    day_concurrency=args.day_concurrency, input_cache_bytes=8 * 1024**3, kernel_source=kernel,
                    initial_parameters=asdict(parameters), immutable_sha256s=immutable_hashes,
                    parameter_scope="selected_dates_only", formal_parameter_publication=False,
                    progress_path=str(args.progress_path.absolute()),
                    python=sys.executable, numpy_version=np.__version__, max_output_bytes=args.max_output_bytes,
                    reference_root=str(args.reference_root) if args.reference_root else None,
                    frozen_reference_parameters=args.frozen_reference,
                    matching_memory_bytes=stages.F40_GRAPH_MEMORY_BYTES,
                    candidate_memory_bytes_per_worker=stages.F40_CANDIDATE_CACHE_BYTES,
                    performance_acceptance_eligible=args.profile is None)
    stages._publish_stage_record(root / "identity.json", identity)
    original = stages._day_stage
    measurements, comparisons = {}, {}

    def observed(**kwargs):
        stage, day = kwargs["stage"], kwargs["day"]
        before = _read_cgroup_resource_snapshot(scope)
        supports, receipt = original(**kwargs)
        read_started = time.perf_counter()
        slowest = verify_day_output(root, stage, day, supports, receipt)
        reread_seconds = time.perf_counter() - read_started
        after = _read_cgroup_resource_snapshot(scope)
        usage = _resource_usage_delta(before, after)
        total_bytes = current_bytes()
        usage.update(receipt_wall_seconds=receipt["wall_seconds"], phase_wall_seconds=receipt.get("phase_wall_seconds", {}),
                     persistent_reread_seconds=reread_seconds, completed_stocks=receipt["completed_stocks"],
                     stocks_per_second=receipt["completed_stocks"] / usage["wall_seconds"],
                     counts=receipt["counts"], eligible=receipt["eligible"], slowest_stocks=slowest,
                     output_bytes_so_far=total_bytes, persistent_reread_passed=True)
        measurements.setdefault(stage, {})[day] = usage
        stages._publish_stage_record(root / "measurements.json", measurements)
        print(json.dumps(dict(stage=stage, date=day, wall_seconds=usage["wall_seconds"],
                              average_effective_cores=usage["average_effective_cores"], output_bytes=total_bytes)), flush=True)
        if total_bytes > args.max_output_bytes:
            raise ValueError("F40 bounded benchmark output budget exceeded")
        if args.reference_root:
            comparisons.setdefault(stage, {})[day] = compare_reference(root, stage, day, supports, receipt, args.reference_root)
        return supports, receipt

    before = _read_cgroup_resource_snapshot(scope)
    with patch.object(stages, "_day_stage", observed):
        result = frozen_reference_stages(args, root, manifests, reference) if args.frozen_reference else stages.calibrate_f40_stages(output_root=root, source_root=source,
                    source_revision=revision, dates=args.dates, revision=revision,
                    dates_sha256=hashlib.sha256(stages._canonical(args.dates)).hexdigest(),
                    workers=args.workers, day_concurrency=args.day_concurrency, component_workers=1,
                    progress_path=args.progress_path.absolute(), initial_parameters=parameters)
    for path, digest in immutable_hashes.items():
        if stages.file_sha256(Path(path)) != digest:
            raise ValueError("F40 benchmark source identity changed")
    if stages._read_stage_record(root / "f40_stages.json") != result:
        raise ValueError("F40 benchmark stage result reread differs")
    total_usage = _resource_usage_delta(before, _read_cgroup_resource_snapshot(scope))
    publication = ObjectPublication.for_path(root / "identity.json")
    timing_paths = (publication.json_paths(root / "f40_stage_timings") if publication is not None
                    else list((root / "f40_stage_timings").glob("*.json")))
    if len(timing_paths) != 1:
        raise ValueError("F40 benchmark requires exactly one stage timing record")
    timing = stages._read_stage_record(timing_paths[0])
    if reference and not args.frozen_reference:
        if result["parameters"] != reference["parameters"] or result["theta40_L"] != reference["theta40_L"]:
            raise ValueError("F40 re-estimated reference parameters differ")
    stages._publish_stage_record(root / "result.json", dict(passed=True, **identity, measurements=measurements,
                     comparisons=comparisons,
                     total_resources=total_usage, stage_timing=timing,
                     sample_parameters=result["parameters"], sample_theta40_L=result["theta40_L"],
                     source_identities_unchanged=True, full_601_day_calibration=False,
                     boundary="complete day stage call plus persistent support/audit reread; pool lifecycle and date quantiles in stage totals"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--kernel-bundle", type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--progress-path", type=Path, required=True)
    parser.add_argument("--dates", nargs="+", required=True)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--day-concurrency", type=int, default=1)
    parser.add_argument("--reference-root", type=Path)
    parser.add_argument("--frozen-reference", action="store_true")
    parser.add_argument("--profile", type=Path, help="父进程诊断文件；带插桩运行不用于速度验收")
    parser.add_argument("--max-output-bytes", type=int, default=8 * 1024**3)
    args = parser.parse_args()
    if not 1 <= args.workers <= 16 or args.max_output_bytes <= 0:
        parser.error("requires 1..16 workers and a positive output budget")
    if not 1 <= args.day_concurrency <= 2 or (args.frozen_reference and not args.reference_root):
        parser.error("requires 1..2 concurrent dates and an immutable reference for frozen parameters")
    if args.profile is None:
        run(args)
    else:
        if args.profile.exists():
            parser.error("profile destination already exists")
        args.profile.parent.mkdir(parents=True, exist_ok=True)
        profiler = cProfile.Profile()
        try:
            profiler.runcall(run, args)
        finally:
            profiler.dump_stats(args.profile)


if __name__ == "__main__":
    main()
