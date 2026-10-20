#!/usr/bin/env python3
"""Run the four-source SZSE model factor bank under its production gates."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("NUMPY_MADVISE_HUGEPAGE", "0")
os.environ.setdefault("MIMALLOC_ALLOW_THP", "0")
sys.path.insert(0, str(ROOT / "因子/algobench/src"))
from algobench.formal_factor_run_schedule import ReceiptStore, FactorController, SOURCES, ordered_dates, load_priority_dates, performance_required
from algobench.formal_model328_manifest import content_hash, load_feature_manifest
from algobench.formal_raw_bank_startup import object_publication_settings, native_allocation_environment
from algobench.ml.artifacts import sha256_file


def build_run_identity(preflight, manifest, priority, benchmark, resources, revision, performance_policy="strict"):
    performance_required(dict(performance_policy=performance_policy))
    if preflight.get("status") != "accepted" or preflight.get("l2_sql_calls") != 0 or preflight.get("scoring_calls") != 0:
        raise ValueError("complete read-only input preflight is required")
    if preflight.get("revision") != revision:
        raise ValueError("input preflight belongs to a different deployed revision")
    hugepage = resources.get("numpy_madvise_hugepage", False)
    if type(hugepage) is not bool or os.environ.get("NUMPY_MADVISE_HUGEPAGE") != str(int(hugepage)):
        raise ValueError("model328 NumPy allocation policy differs from its resource configuration")
    mimalloc_thp = resources.get("mimalloc_allow_thp", False)
    if type(mimalloc_thp) is not bool or os.environ.get("MIMALLOC_ALLOW_THP") != str(int(mimalloc_thp)):
        raise ValueError("model328 mimalloc allocation policy differs from its resource configuration")
    if preflight.get("content_sha256") != content_hash({k: v for k, v in preflight.items() if k != "content_sha256"}):
        raise ValueError("input preflight content hash differs")
    canonical = preflight["dates"]
    ordered_dates(canonical, priority)
    if len(canonical) != 601 or preflight.get("stock_days") != 1719612:
        raise ValueError("full 601-date/stock-day coverage is required")
    from algobench.formal_runtime_v2 import validate_replay_parameter_preflight
    replay_binding = validate_replay_parameter_preflight(preflight)
    if (preflight["feature_manifest_sha256"] != manifest["content_sha256"] or
            preflight["registry_hashes"] != manifest["registry_hashes"]):
        raise ValueError("preflight model/source identity differs")
    if (benchmark.get("priority_dates") != list(priority) or benchmark.get("canonical_dates_sha256") != content_hash(canonical)
            or benchmark.get("content_sha256") != content_hash({k:v for k,v in benchmark.items() if k != "content_sha256"})
            or not benchmark.get("selection_evidence")):
        raise ValueError("benchmark date classification/evidence differs")
    scientific = dict(feature_manifest_sha256=manifest["content_sha256"], registry_hashes=manifest["registry_hashes"],
        runtime_content_sha256=preflight["runtime_content_sha256"], kernel_parameter_table=preflight["kernel_parameter_table"],
        benchmark_dates_sha256=benchmark["content_sha256"], config_sha256=preflight["config"]["file_sha256"],
        l1_manifest_sha256=preflight["l1_manifest"]["file_sha256"],
        quote_input_identity=preflight["quote_input_identity"], python_runtime=preflight["python_runtime"])
    scientific["replay_parameter_binding"] = replay_binding
    return dict(schema_version="szse-model328-run-identity-v1", canonical_dates=canonical,
        priority_dates=list(priority), scientific_identity=scientific, resource_configs=resources, revision=revision,
        performance_policy=performance_policy,
        input_preflight_content_sha256=preflight["content_sha256"],
        model_columns=[x["model_column"] for x in manifest["features"]],
        stock_keys_sha256={x["date"]: x["codes_sha256"] for x in preflight["daily_coverage"]})


def run(args):
    started = time.perf_counter()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if revision != args.expected_revision:
        raise ValueError("deployed model328 business revision differs")
    manifest = load_feature_manifest(args.feature_manifest)
    preflight = json.loads(args.input_preflight.read_text(encoding="utf-8"))
    benchmark = json.loads(args.benchmark_dates.read_text(encoding="utf-8"))
    resources = json.loads(args.resource_config.read_text(encoding="utf-8"))
    priority = load_priority_dates(args.priority_dates_file)
    identity = build_run_identity(preflight, manifest, priority, benchmark, resources, revision, args.performance_policy)
    native_allocation_environment(require_no_thp=not resources.get("mimalloc_allow_thp", False))
    from algobench.formal_factor_performance_contract import business_code_identity
    identity["business_code"] = business_code_identity(ROOT)
    publisher = object_publication_settings(args)
    execution_identity = identity
    store = ReceiptStore(args.output_root, args.hot_root, identity, manifest, publisher=publisher)
    path = args.output_root / "run_identity.json"
    continuation = getattr(args, "continuation_gate", None)
    execution_record = None
    if path.exists():
        original = store.read_json("run_identity.json")
        if args.resume and continuation:
            from algobench.formal_factor_continuation import validate_continuation
            from build_szse_model328_performance_gate import read_reference
            gate = json.loads(continuation.read_text(encoding="utf-8"))
            validate_continuation(original, identity, gate, read_receipt=read_reference)
            execution_record = dict(schema_version="szse-model328-continuation-execution-v1",
                attempt=args.attempt, receipt_identity_sha256=content_hash(original),
                execution_identity=identity, performance_gate=gate)
            identity = original
            store = ReceiptStore(args.output_root, args.hot_root, identity, manifest, publisher=publisher)
        elif not args.resume or original != identity:
            raise ValueError("model328 resume scientific/version/configuration identity differs")
    elif args.resume or continuation:
        raise ValueError("model328 resume requires an existing run identity")
    elif args.output_root.exists() and any(args.output_root.iterdir()):
        raise ValueError("new model328 run requires a new result directory")
    if publisher:
        # 文件读取方需要本账户的显式目录，先于直接上传产生隐式目录。
        store.root.mkdir(parents=True, exist_ok=True)
    from algobench.formal_model328_sources import source_adapters, merge_day
    adapters = source_adapters(args, execution_identity, manifest)
    if set(adapters) != set(SOURCES):
        raise ValueError("all four source adapters must accept the run configuration")
    prefix = Path("attempts") / args.attempt if execution_record else Path()
    if execution_record:
        existing = store.read_json(prefix / "execution_identity.json", optional=True)
        if existing is not None and existing != execution_record:
            raise ValueError("continuation attempt already binds another execution")
        store.write_json(prefix / "execution_identity.json", execution_record)
    else:
        store.write_json("run_identity.json", identity)
    store.write_json(prefix / "schedule.json", dict(canonical_dates=identity["canonical_dates"], priority_dates=list(priority),
        execution_dates=list(ordered_dates(identity["canonical_dates"], priority)), benchmark_dates_sha256=benchmark["content_sha256"]))
    store.write_json(prefix / "source_capabilities.json", dict(sources=list(adapters), counts=manifest["source_counts"],
        columns={source: [item["original_column"] for item in manifest["features"] if item["source"] == source] for source in SOURCES},
        factor_only=True, builds_total=False, builds_labels=False, research_query_policy="single-day-code-range-v1",
        effective_resource_config=resources, shared_startup_wall_seconds=time.perf_counter() - started))
    if args.preflight_only:
        store.write_json(prefix / "startup_preflight.json", dict(status="accepted", identity=identity,
            execution_identity=execution_identity,
            source_adapters=list(adapters), l2_sql_calls=0, scoring_calls=0))
        return 0
    if args.performance_gate is None:
        raise ValueError("production dispatch requires a verified performance gate")
    gate = json.loads(args.performance_gate.read_text(encoding="utf-8"))
    def read_gate_receipt(item):
        from build_szse_model328_performance_gate import read_reference
        return read_reference(item)
    from release_model328_order_audits import finalize_accepted_day
    result = FactorController(store, adapters=adapters, merge_day=merge_day(args), attempt=args.attempt,
        performance_gate=gate, read_gate_receipt=read_gate_receipt,
        finalize_day=finalize_accepted_day).run(repair_dates=args.repair_date)
    history = args._model_sources.close()
    store.write_json("resource_history.json", history)
    if execution_record:
        store.write_json(prefix / "resource_history.json", history)
    return 0 if result["complete"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("feature-manifest", "input-preflight", "benchmark-dates", "priority-dates-file", "resource-config", "output-root", "scratch-root", "hot-root"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--expected-revision", required=True)
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--performance-gate", type=Path)
    parser.add_argument("--performance-policy", choices=("strict", "record_only"), default="strict")
    parser.add_argument("--preflight-only", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--continuation-gate", type=Path)
    parser.add_argument("--repair-date", action="append", default=[])
    parser.add_argument("--object-publication-prefix")
    parser.add_argument("--object-publication-mount", type=Path)
    return run(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
