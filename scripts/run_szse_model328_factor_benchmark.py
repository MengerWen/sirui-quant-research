#!/usr/bin/env python3
"""Run one complete 328-column day in a new guarded business process."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
for name in ("因子/algobench/src", "lv2_snapshot_workspace/src", "scripts"):
    sys.path.insert(0, str(ROOT / name))

from run_szse_model328_factor_recompute import build_run_identity
from algobench.formal_factor_performance_contract import business_code_identity
from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES, business_clock, load_priority_dates
from algobench.formal_model328_manifest import load_feature_manifest, content_hash
from algobench.formal_model328_sources import source_adapters, merge_day
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_raw_bank_startup import object_publication_settings, native_allocation_environment, profiling_active
from algobench.ml.artifacts import sha256_file


def cache_identity():
    result = {}
    for key in ("NUMBA_CACHE_DIR", "PYTHONPYCACHEPREFIX"):
        path = Path(os.environ[key]).resolve()
        if "hdd-store" in path.parts: raise ValueError("performance cache must be task-local")
        files = [dict(path=p.relative_to(path).as_posix(), sha256=sha256_file(p), bytes=p.stat().st_size)
                 for p in sorted(path.rglob("*")) if p.is_file()] if path.exists() else []
        result[key] = dict(path=str(path), files=files, content_sha256=content_hash(files))
    return result


def complete_current_source(store, adapters, day, source, attempt):
    receipt = store.load(day, source)
    if receipt is not None:
        if receipt.get("attempt") != attempt:
            raise ValueError("complete-process benchmark source differs from its fresh attempt")
        return "shared_source_committed"
    store.state(day, source, "running", attempt=attempt)
    receipt = adapters[source](day, attempt, store)
    store.state(day, source, "computed", attempt=attempt)
    store.accept(receipt)
    return "adapter_completed"


def run(args):
    observe_scope_resources()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.attempt):
        raise ValueError("benchmark revision/attempt differs")
    for path in (args.output_root, args.scratch_root, args.hot_root):
        if path.exists(): raise ValueError("complete-process benchmark requires new output, scratch and hot directories")
    manifest = load_feature_manifest(args.feature_manifest)
    preflight, benchmark, resources = [json.loads(path.read_text()) for path in
        (args.input_preflight, args.benchmark_dates, args.resource_config)]
    identity = build_run_identity(preflight, manifest, load_priority_dates(args.benchmark_dates), benchmark, resources, revision, args.performance_policy)
    identity["business_code"] = business_code_identity(ROOT)
    if args.date not in identity["canonical_dates"]: raise ValueError("benchmark date is outside the accepted input calendar")
    store = ReceiptStore(args.output_root, args.hot_root, identity, manifest, publisher=object_publication_settings(args))
    if store.publisher:
        # 文件读取方需要本账户的显式目录，先于直接上传产生隐式目录。
        store.root.mkdir(parents=True, exist_ok=False)
    header = dict(schema_version="szse-model328-benchmark-startup-v1", identity=identity, dates=[args.date],
        attempt=args.attempt, role=args.role, fresh_process=True, process_pid=os.getpid(),
        cache_identity=cache_identity(), profile_instrumented=profiling_active(),
        cpu_affinity=sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        source_reuse=False, precomputed_inputs=False,
        numpy_allocation_environment={"NUMPY_MADVISE_HUGEPAGE": os.environ["NUMPY_MADVISE_HUGEPAGE"]},
        native_allocation_environment=native_allocation_environment(
            require_no_thp=not resources.get("mimalloc_allow_thp", False)),
        output_root=str(args.output_root), scratch_root=str(args.scratch_root), hot_root=str(args.hot_root))
    store.write_json("run_identity.json", identity)
    store.write_json("benchmark_startup.json", header)
    started = business_clock()
    phases = []
    def source_call(store_, adapters, day, source, attempt):
        phase = business_clock()
        publication_mode = complete_current_source(store_, adapters, day, source, attempt)
        phases.append(dict(source=source, wall_seconds=business_clock()-phase,
                           publication_mode=publication_mode,
                           boundary="source call, source acceptance and verified durable receipt"))
        store.write_json("benchmark_progress.json", dict(date=args.date, completed_sources=[x["source"] for x in phases]))
        print(json.dumps(phases[-1]), flush=True)
    from release_model328_order_audits import finalize_accepted_day
    if resources.get('shared_compute_budget', False):
        from contextlib import closing
        from functools import partial
        from algobench.formal_factor_day_pipeline import collect_factor_days
        collection = collect_factor_days(args, identity, manifest, store, [args.date],
            admit=lambda day: None, counters=lambda: {}, complete_source=source_call, overlap_days=1)
        with closing(collection):
            for item in collection:
                phase = business_clock()
                with item.shared_compute.external(1):
                    completed = store.accept_completed_day(merge_day(item.args)(args.date, args.attempt, store),
                        started=started, fresh_sources=True,
                        finalize=partial(finalize_accepted_day, shared_worker_runtime=True))
                phases.append(dict(source='merge_acceptance', wall_seconds=business_clock()-phase))
    else:
        adapters = source_adapters(args, identity, manifest)
        for source in SOURCES:
            source_call(store, adapters, args.date, source, args.attempt)
        phase = business_clock()
        completed = store.accept_completed_day(merge_day(args)(args.date, args.attempt, store),
            started=started, fresh_sources=True, finalize=finalize_accepted_day)
        phases.append(dict(source='merge_acceptance', wall_seconds=business_clock()-phase))
    result = dict(status="accepted", identity=identity, date=args.date, role=args.role, attempt=args.attempt,
        business_correctness_passed=True, profile_instrumented=header["profile_instrumented"],
        sources=list(SOURCES), phase_wall_seconds=phases,
        continuous_day_wall_seconds=completed["business_wall_seconds"],
        scope_resource_observation=observe_scope_resources(), final_command_clock_source="guard sentinel command timing")
    store.write_json("BENCHMARK_BUSINESS_RESULT.json", result)
    if not resources.get('shared_compute_budget', False):
        store.write_json("resource_history.json", args._model_sources.close())
    # This last remote hash/readback is part of the guarded command clock.
    store.load(args.date, "model328")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("feature-manifest", "input-preflight", "benchmark-dates", "resource-config", "output-root", "scratch-root", "hot-root"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--role", choices=("baseline", "optimized"), required=True)
    parser.add_argument("--performance-policy", choices=("strict", "record_only"), default="strict")
    parser.add_argument("--object-publication-prefix")
    parser.add_argument("--object-publication-mount", type=Path)
    return run(parser.parse_args())


if __name__ == "__main__": raise SystemExit(main())
