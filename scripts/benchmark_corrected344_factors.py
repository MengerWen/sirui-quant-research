"""准备工作量代表日或指定对照日，执行并验收完整 corrected-344 单日因子计算。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
import subprocess
import sys

os.environ.setdefault("NUMPY_MADVISE_HUGEPAGE", "0")
os.environ.setdefault("MIMALLOC_ALLOW_THP", "0")
ROOT = Path(__file__).resolve().parents[1]
for name in ("因子/algobench/src", "lv2_snapshot_workspace/src", "scripts"):
    sys.path.insert(0, str(ROOT / name))

from algobench.config import load_config
from algobench.formal_calibration_scope import FULL_DATES_SHA256
from algobench.formal_corrected344_manifest import DEFAULT_SCOPE, CURRENT_METHOD_SCOPE, load_corrected344_manifest
from algobench.formal_factor_performance_contract import business_code_identity, complete_process_sample
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES, business_clock
from algobench.formal_model328_manifest import content_hash
from algobench.formal_model328_sources import resource_settings, source_adapters, merge_day
from algobench.formal_quote_tick_cache import load_cached_quote_tick_validations
from algobench.formal_raw_bank_startup import (
    file_identity, native_allocation_environment, object_publication_settings,
    profiling_active, python_runtime_identity,
)
from algobench.formal_reference import load_formal_dates, load_formal_universe
from algobench.formal_runtime_v2 import current_replay_parameter_binding
from algobench.ml.artifacts import atomic_write_json, sha256_file
from algobench.paths import rqdata_batch_manifest_path
from run_szse_model328_factor_benchmark import cache_identity, complete_current_source

from algobench.formal_scope_runtime import Z3_OLD_RUNTIME_SHA, validate_scope_binding, validate_contrast_dates


def manifest_for_identity(identity):
    expected = identity["scientific_identity"]["feature_manifest_sha256"]
    for path in (DEFAULT_SCOPE, CURRENT_METHOD_SCOPE):
        manifest = load_corrected344_manifest(path)
        if manifest["content_sha256"] == expected:
            return manifest
    raise ValueError("benchmark feature scope is not a registered 344 scope")


def revision(expected):
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if actual != expected:
        raise ValueError("corrected-344 benchmark deployed revision differs")
    return actual


def select_p75(rows, dates):
    if len(rows) != len(dates) or {row["date"] for row in rows} != set(dates):
        raise ValueError("workload selection requires exactly the canonical dates")
    if any(type(row.get("input_rows")) is not int or row["input_rows"] <= 0 for row in rows):
        raise ValueError("workload selection requires positive exact input counts")
    ranked = sorted(rows, key=lambda row: (row["input_rows"], row["date"]))
    index = math.ceil(.75 * (len(ranked) - 1))
    return dict(method="higher_p75_total_order_trade_cancel_rows_date_tie_break", percentile=.75,
        selected=ranked[index], selected_order=index + 1, date_count=len(ranked),
        ranked_dates=ranked, timing_quantile_measured=False)


def prepare(args):
    revision(args.expected_revision)
    publisher = object_publication_settings(args)
    if publisher is None:
        raise ValueError("workload preparation requires the canonical company object publisher")
    if sha256_file(args.runtime_parameters) != args.expected_runtime_sha256:
        raise ValueError("accepted runtime file SHA-256 differs")
    runtime = json.loads(args.runtime_parameters.read_text())
    binding = current_replay_parameter_binding(runtime)
    scope_path = getattr(args, "feature_manifest", DEFAULT_SCOPE)
    manifest = load_corrected344_manifest(scope_path)
    scope_mode = validate_scope_binding(manifest, binding,
        runtime_sha256=args.expected_runtime_sha256,
        comparison_old_runtime=getattr(args, "comparison_old_runtime", False))
    dates = runtime["kernel_calibration"]["dates"]
    manifest_path = args.collection_root / "daily_supports/manifest.json"
    collection, collection_sha = publisher.read_json(manifest_path, with_sha256=True)
    if collection.get("dates") != dates or collection.get("selected_dates_sha256") != FULL_DATES_SHA256:
        raise ValueError("workload collection calendar differs from the accepted runtime")
    def read(row):
        path = Path(row["input_receipt_path"])
        if path != args.collection_root / "daily_supports" / ("date=" + row["date"]) / "input_receipt.json":
            raise ValueError("workload input receipt escapes the accepted collection")
        document, digest = publisher.read_json(path, with_sha256=True)
        if digest != row["input_receipt_sha256"] or document["date"] != row["date"]:
            raise ValueError("workload input receipt SHA-256/date differs")
        counts = document["rows"]
        return dict(date=row["date"], input_rows=sum(counts[name] for name in ("order", "trade", "cancel")),
            rows={name: counts[name] for name in ("order", "trade", "cancel")},
            stock_days=document["stock_days"], evidence_stock_days=document["evidence_stock_days"],
            no_evidence_stock_days=document["no_evidence_stock_days"],
            source_gap_stock_days=document["data_source_gap_stock_days"],
            input_receipt=dict(path=str(path), sha256=digest))
    reference_date = getattr(args, "reference_date", None)
    if reference_date:
        matches = [row for row in collection["files"] if row["date"] == reference_date]
        if reference_date not in dates or len(matches) != 1:
            raise ValueError("explicit reference date requires one receipt in the frozen calendar")
        selected = read(matches[0])
        if type(selected["input_rows"]) is not int or selected["input_rows"] <= 0:
            raise ValueError("explicit reference date requires an exact positive input count")
        selection = dict(method="explicit_signed_reference_day", selected=selected, date_count=len(dates))
    else:
        with ThreadPoolExecutor(max_workers=4) as pool:
            rows = list(pool.map(read, collection["files"]))
        selection = select_p75(rows, dates)
        selected = selection["selected"]
    validate_contrast_dates(scope_mode if scope_mode != "matched" else None, [selected["date"]])
    cfg = load_config(args.config)
    if load_formal_dates(cfg, start_date=dates[0], end_date=dates[-1]) != dates:
        raise ValueError("formal L1 calendar differs from the frozen parameters")
    universe = load_formal_universe(cfg, [selected["date"]])
    codes = sorted(universe.code.astype(str).tolist())
    if len(codes) != selected["stock_days"] or len(codes) != len(set(codes)):
        raise ValueError("selected full stock universe differs from its source receipt")
    quote = load_cached_quote_tick_validations(universe, [selected["date"]],
        root=args.quote_tick_validation_root, window_token="win_0930_0935")[selected["date"]]
    resources = json.loads(args.resource_config.read_text())
    resource_settings(resources)
    result = dict(schema_version="corrected-344-single-day-input-preflight-v1", status="accepted",
        revision=args.expected_revision, selected_date=selected["date"], canonical_dates=dates,
        fixed_inputs=dict(runtime=file_identity(args.runtime_parameters)), config=file_identity(args.config),
        l1_manifest=file_identity(rqdata_batch_manifest_path(cfg.output_root)),
        feature_manifest=file_identity(scope_path), feature_manifest_sha256=manifest["content_sha256"],
        scope_runtime_mode=scope_mode,
        registry_hashes=manifest["registry_hashes"], source_counts=manifest["source_counts"],
        runtime_content_sha256=runtime["bundle_content_sha256"], replay_parameter_binding=binding,
        stock_keys_sha256={selected["date"]: content_hash(codes)},
        selected_workload=selected, selection_sha256=content_hash(selection),
        collection_manifest=dict(path=str(manifest_path), sha256=collection_sha),
        resource_config=file_identity(args.resource_config),
        quote_tick_validation_root=str(args.quote_tick_validation_root),
        quote_validation_hash=quote["validation_hash"], python_runtime=python_runtime_identity(),
        l2_sql_calls=0, scoring_calls=0)
    result["content_sha256"] = content_hash(result)
    args.output_root.mkdir(parents=True, exist_ok=False)
    atomic_write_json(args.output_root / "workload-selection.json", selection)
    atomic_write_json(args.output_root / "input-preflight.json", result)
    print(json.dumps(dict(selected=selected, preflight_sha256=result["content_sha256"])), flush=True)


def verify_preflight_files(preflight):
    for item in (preflight["fixed_inputs"]["runtime"], preflight["config"], preflight["feature_manifest"],
                 preflight["l1_manifest"], preflight["resource_config"]):
        if sha256_file(Path(item["path"])) != item["file_sha256"]:
            raise ValueError("accepted input changed after the single-day preflight")


def load_identity(args):
    revision(args.expected_revision)
    preflight = json.loads(args.input_preflight.read_text())
    if (preflight.get("schema_version") != "corrected-344-single-day-input-preflight-v1"
            or preflight.get("status") != "accepted" or preflight.get("revision") != args.expected_revision
            or preflight.get("content_sha256") != content_hash({k: v for k, v in preflight.items() if k != "content_sha256"})
            or preflight.get("selected_date") != args.date):
        raise ValueError("corrected-344 single-day preflight identity differs")
    verify_preflight_files(preflight)
    manifest = load_corrected344_manifest(preflight["feature_manifest"]["path"])
    runtime = json.loads(Path(preflight["fixed_inputs"]["runtime"]["path"]).read_text())
    binding = current_replay_parameter_binding(runtime)
    mode = preflight.get("scope_runtime_mode", "matched")
    if mode not in ("matched", "z3_c_old_runtime"):
        raise ValueError("unknown benchmark scope/runtime mode")
    validate_contrast_dates(mode if mode != "matched" else None, [args.date])
    validate_scope_binding(manifest, binding,
        runtime_sha256=preflight["fixed_inputs"]["runtime"]["file_sha256"],
        comparison_old_runtime=mode == "z3_c_old_runtime")
    if (binding != preflight["replay_parameter_binding"]
            or manifest["content_sha256"] != preflight["feature_manifest_sha256"]):
        raise ValueError("factor scope or frozen parameter binding changed")
    resources = json.loads(args.resource_config.read_text())
    if file_identity(args.resource_config) != preflight["resource_config"]:
        raise ValueError("single-day resource configuration differs")
    resource_settings(resources)
    native_allocation_environment(require_no_thp=not resources["mimalloc_allow_thp"])
    cfg = load_config(preflight["config"]["path"])
    universe = load_formal_universe(cfg, [args.date])
    if content_hash(sorted(universe.code.astype(str))) != preflight["stock_keys_sha256"][args.date]:
        raise ValueError("single-day stock keys changed after preflight")
    quote = load_cached_quote_tick_validations(universe, [args.date], root=preflight["quote_tick_validation_root"],
        window_token="win_0930_0935")[args.date]
    if quote["validation_hash"] != preflight["quote_validation_hash"]:
        raise ValueError("single-day quote validation changed after preflight")
    identity = dict(schema_version="corrected-344-single-day-run-v1", revision=args.expected_revision,
        canonical_dates=preflight["canonical_dates"], priority_dates=[],
        model_columns=[row["model_column"] for row in manifest["features"]],
        resource_configs=resources, stock_keys_sha256=preflight["stock_keys_sha256"],
        scientific_identity=dict(runtime_content_sha256=preflight["runtime_content_sha256"],
            feature_manifest_sha256=manifest["content_sha256"], replay_parameter_binding=preflight["replay_parameter_binding"]),
        input_preflight_content_sha256=preflight["content_sha256"],
        business_code=business_code_identity(ROOT, resources), performance_policy="record_only")
    if "scope_runtime_mode" in preflight:
        identity["scope_runtime_mode"] = mode
    return manifest, identity


def benchmark_role(*, profile_instrumented, diagnostic_profile):
    if profile_instrumented != diagnostic_profile:
        raise ValueError("profiling requires an explicit diagnostic profile run and active instrumentation")
    return "diagnostic" if diagnostic_profile else "optimized"


@contextmanager
def benchmark_sources(args, identity, manifest, store, complete_source):
    """让单日核验沿用正式入口的共享资源与来源关闭流程。"""
    if identity['resource_configs'].get('shared_compute_budget', False):
        from algobench.formal_factor_day_pipeline import collect_factor_days
        days = collect_factor_days(args, identity, manifest, store, [args.date],
            admit=lambda day: None, counters=lambda: {}, complete_source=complete_source,
            overlap_days=1)
        try:
            item = next(days)
        finally:
            days.close()
            history = store.read_json(Path('production_days') / args.date / 'resource_history.json', optional=True)
            if history is not None:
                store.write_json('resource_history.json', history)
        yield item.args
    else:
        adapters = source_adapters(args, identity, manifest)
        try:
            for source in SOURCES:
                complete_source(store, adapters, args.date, source, args.attempt)
            yield args
        finally:
            store.write_json('resource_history.json', args._model_sources.close())


def run(args):
    observe_scope_resources()
    for path in (args.output_root, args.scratch_root, args.hot_root):
        if path.exists():
            raise ValueError("complete factor benchmark requires fresh output, scratch and hot directories")
    manifest, identity = load_identity(args)
    publisher = object_publication_settings(args)
    store = ReceiptStore(args.output_root, args.hot_root, identity, manifest, publisher=publisher)
    store.root.mkdir(parents=True, exist_ok=False)
    instrumented = profiling_active()
    role = benchmark_role(profile_instrumented=instrumented,
        diagnostic_profile=getattr(args, "diagnostic_profile", False))
    header = dict(schema_version="corrected-344-benchmark-startup-v1", identity=identity, dates=[args.date],
        attempt=args.attempt, role=role, fresh_process=True, process_pid=os.getpid(),
        cache_identity=cache_identity(), profile_instrumented=instrumented,
        source_reuse=False, precomputed_inputs=False, output_root=str(args.output_root),
        scratch_root=str(args.scratch_root), hot_root=str(args.hot_root))
    store.write_json("run_identity.json", identity)
    store.write_json("benchmark_startup.json", header)
    args.feature_manifest = Path(json.loads(args.input_preflight.read_text())["feature_manifest"]["path"])
    started = business_clock()
    phases = []
    def complete_source(store_, adapters, day, source, attempt):
        phase = business_clock()
        mode = complete_current_source(store_, adapters, day, source, attempt)
        phases.append(dict(source=source, wall_seconds=business_clock() - phase, publication_mode=mode))
        store_.write_json("benchmark_progress.json", dict(date=day, completed_sources=[row["source"] for row in phases]))
        print(json.dumps(phases[-1]), flush=True)
    with benchmark_sources(args, identity, manifest, store, complete_source) as day_args:
        from release_model328_order_audits import finalize_accepted_day
        phase = business_clock()
        completed = store.accept_completed_day(merge_day(day_args)(args.date, args.attempt, store),
            started=started, fresh_sources=True, finalize=finalize_accepted_day)
        phases.append(dict(source="merge_acceptance_release", wall_seconds=business_clock() - phase))
        store.write_json("BENCHMARK_BUSINESS_RESULT.json", dict(status="accepted", date=args.date,
            columns=344, identity=identity, phase_wall_seconds=phases,
            continuous_day_wall_seconds=completed["business_wall_seconds"],
            scope_resource_observation=observe_scope_resources()))
    store.load(args.date, "model328")


def accept(args):
    publisher = object_publication_settings(args)
    identity = publisher.read_json(args.output_root / "run_identity.json")
    header = publisher.read_json(args.output_root / "benchmark_startup.json")
    manifest = manifest_for_identity(identity)
    store = ReceiptStore(args.output_root, args.hot_root, identity, manifest, publisher=publisher)
    guard = json.loads(args.guard_manifest.read_text())
    sample = complete_process_sample(store, header["dates"][0], header, guard, guard_path=args.guard_manifest)
    if len(sample["columns"]) != 344 or sample["date_class"] != "ordinary":
        raise ValueError("corrected-344 complete-day scope or 300-second gate differs")
    store.write_json("complete_process_sample.json", sample)
    print(json.dumps(dict(date=sample["date"], seconds=sample["business_wall_seconds"],
        passed=sample["performance_passed"], columns=len(sample["columns"]), resources=sample["resources"])), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare")
    for name in ("collection-root", "config", "runtime-parameters", "quote-tick-validation-root", "resource-config", "output-root"):
        prep.add_argument("--" + name, type=Path, required=True)
    prep.add_argument("--expected-runtime-sha256", required=True)
    prep.add_argument("--reference-date", help="date of a signed reference day in the frozen calendar")
    prep.add_argument("--expected-revision", required=True)
    prep.add_argument("--feature-manifest", type=Path, default=DEFAULT_SCOPE)
    prep.add_argument("--comparison-old-runtime", action="store_true")
    business = sub.add_parser("run")
    for name in ("input-preflight", "resource-config", "output-root", "scratch-root", "hot-root"):
        business.add_argument("--" + name, type=Path, required=True)
    business.add_argument("--expected-revision", required=True)
    business.add_argument("--date", required=True)
    business.add_argument("--attempt", required=True)
    business.add_argument("--diagnostic-profile", action="store_true")
    check = sub.add_parser("accept")
    for name in ("output-root", "hot-root", "guard-manifest"):
        check.add_argument("--" + name, type=Path, required=True)
    for command in (prep, business, check):
        command.add_argument("--object-publication-prefix", required=True)
        command.add_argument("--object-publication-mount", type=Path, required=True)
    args = parser.parse_args()
    {"prepare": prepare, "run": run, "accept": accept}[args.action](args)


if __name__ == "__main__":
    main()
