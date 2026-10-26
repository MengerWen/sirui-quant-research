"""Run accepted corrected-344 factor days with bounded storage and durable receipts."""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
for name in ("因子/algobench/src", "lv2_snapshot_workspace/src", "scripts"):
    sys.path.insert(0, str(ROOT / name))

from algobench.durable_control import durable_json
from algobench.formal_accepted_detail_retention import PRODUCTION_BANK
from algobench.formal_corrected344_manifest import DEFAULT_SCOPE, load_corrected344_manifest
from algobench.formal_factor_performance_contract import business_code_identity
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES, business_clock
from algobench.formal_model328_manifest import content_hash
from algobench.formal_model328_sources import source_adapters, merge_day, resource_settings
from algobench.formal_raw_bank_startup import (
    file_identity, native_allocation_environment, object_publication_settings, python_runtime_identity,
)
from algobench.formal_reference import load_formal_dates, load_formal_universe
from algobench.formal_runtime_v2 import current_replay_parameter_binding
from algobench.config import load_config
from algobench.ml.artifacts import sha256_file
from benchmark_corrected344_factors import verify_preflight_files
from cleanup_wangly_s3 import Objects
from _storage_reads import storage_read
from algobench.formal_factor_continuation import validate_corrected344_continuation
from build_szse_model328_performance_gate import read_reference
from run_szse_model328_factor_benchmark import complete_current_source
from release_model328_order_audits import finalize_accepted_day, probe_write
from algobench.formal_order_audit_retention import release_record
from algobench.formal_artifact_commit import resolve_artifact_components, FACTOR_BLOCK_SCHEMA_VERSION

RETAINED_BUDGET = 60_000_000_000
TEMPORARY_BUDGET = 8_000_000_000
RESERVE = 20_000_000_000
RUNTIME_SHA = "7e086abb8abf3f33a1e97228c8cc9e6ba115e9a9c5a0de2fcfa6ab604d59dd25"
RESOURCE_SHA = "9f37bd3237155f11c9e6de866ed22df7c989e5ac402583ae48c13dddbbbf176b"
EVIDENCE = ROOT / "reports/2026-10/2026-10-24-corrected344-p75-factor-evidence"


def revision(expected):
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if actual != expected:
        raise ValueError("production checkout revision differs")
    if subprocess.check_output(["git", "branch", "--show-current"], cwd=ROOT, text=True).strip() != "main":
        raise ValueError("production requires the canonical main checkout")
    return actual


def selected_files():
    selected = json.loads((EVIDENCE / "selected-version.json").read_text(encoding="utf-8"))
    for row in selected["production_files_restored_to_selected"]:
        if sha256_file(ROOT / row["path"]) != row["file_sha256"]:
            raise ValueError("selected r08 scoring file differs: " + row["path"])
    return selected


def capacity(account, *, baseline, retained, reserve_full_run=False):
    quota = account["details"]["quota"]["quota"]
    usage = max(account["size"], baseline + retained)
    growth = RETAINED_BUDGET if reserve_full_run else 0
    if (not 0 < usage < quota or retained > RETAINED_BUDGET
            or usage + growth + TEMPORARY_BUDGET + RESERVE > quota):
        raise ValueError("production storage budget exceeds the account capacity")
    return dict(account_bytes=account["size"], conservative_bytes=usage, quota_bytes=quota,
                retained_task_bytes=retained, retained_budget_bytes=RETAINED_BUDGET,
                temporary_budget_bytes=TEMPORARY_BUDGET, reserve_bytes=RESERVE)


def coverage(universe, dates, receipts):
    if (len(universe) != 1_719_612 or universe.duplicated(["date", "code"]).any()
            or set(universe.date.astype(str)) != set(dates)):
        raise ValueError("production requires all canonical stock-day keys")
    keys = {}
    for day, frame in universe.groupby(universe.date.astype(str), sort=True):
        codes = sorted(frame.code.astype(str).tolist())
        if len(codes) != receipts[day]["expected_stock_days"]:
            raise ValueError("production stock-day count differs from the frozen replay receipt")
        keys[day] = content_hash(codes)
    return keys


def source_gap_dates(receipts):
    held = {day: row["data_source_gaps"] for day,row in receipts.items() if row.get("data_source_gaps")}
    if set(held) != {"2026-06-30"} or [row["code"] for row in held["2026-06-30"]] != ["302132"]:
        raise ValueError("registered source-gap boundary differs")
    return held


def prepare(args):
    revision(args.expected_revision)
    selected = selected_files()
    seed = json.loads(args.accepted_preflight.read_text())
    if (seed.get("status") != "accepted"
            or seed.get("content_sha256") != content_hash({k:v for k,v in seed.items() if k != "content_sha256"})):
        raise ValueError("accepted P75 input receipt differs")
    verify_preflight_files(seed)
    if (seed["fixed_inputs"]["runtime"]["file_sha256"] != RUNTIME_SHA
            or sha256_file(args.resource_config) != RESOURCE_SHA):
        raise ValueError("production requires the selected runtime and resource files")
    resources = json.loads(args.resource_config.read_text())
    resource_settings(resources)
    native_allocation_environment(require_no_thp=True)
    runtime = json.loads(Path(seed["fixed_inputs"]["runtime"]["path"]).read_text())
    binding = current_replay_parameter_binding(runtime)
    if binding != seed["replay_parameter_binding"]:
        raise ValueError("production runtime binding differs from the accepted P75")
    dates = runtime["structural_calibration"]["dates"]
    cfg = load_config(seed["config"]["path"])
    if load_formal_dates(cfg, start_date=dates[0], end_date=dates[-1]) != dates:
        raise ValueError("production canonical calendar differs")
    replay = runtime["structural_calibration"]["daily_replay_receipts"]
    keys = coverage(load_formal_universe(cfg, dates), dates, replay)
    held = source_gap_dates(replay)
    sample_ref = selected["complete_process_sample"]
    publisher = object_publication_settings(args)
    sample, digest = publisher.read_json(sample_ref["path"], with_sha256=True)
    if (digest != sample_ref["sha256"] or not sample.get("business_correctness_passed")
            or not sample.get("resource_passed")
            or sample["identity"]["scientific_identity"]["runtime_content_sha256"] != seed["runtime_content_sha256"]
            or sample["identity"]["scientific_identity"]["feature_manifest_sha256"] != seed["feature_manifest_sha256"]
            or len(sample["columns"]) != 344 or sample["business_wall_seconds"] != selected["business_seconds"]):
        raise ValueError("selected complete-process acceptance differs")
    account = storage_read(Objects(timeout=20).account)
    budget = capacity(account, baseline=account["size"], retained=0, reserve_full_run=True)
    manifest = load_corrected344_manifest()
    preflight = {**seed, "schema_version": "corrected-344-production-preflight-v1",
        "revision": args.expected_revision, "dates": dates, "stock_keys_sha256": keys,
        "python_runtime": python_runtime_identity(), "held_source_gap_dates": held,
        "selected_version": selected, "storage_admission": budget, "resource_config": file_identity(args.resource_config)}
    preflight.pop("selected_date", None)
    preflight.pop("content_sha256", None)
    preflight["content_sha256"] = content_hash(preflight)
    if preflight["feature_manifest_sha256"] != manifest["content_sha256"]:
        raise ValueError("production feature scope differs")
    args.state_root.mkdir(parents=True, exist_ok=True)
    if args.input_preflight.exists():
        raise ValueError("new production preflight already exists")
    durable_json(args.input_preflight, preflight)
    print(json.dumps(dict(status="accepted", dates=len(dates), held_dates=list(held), storage=budget)), flush=True)


def register_attempts(store,state_root,attempt):
    existing=store.read_json('attempt_registry.json',optional=True)
    document=existing
    if existing is not None and (document.get('schema_version')!='corrected344-attempt-registry-v1'
            or document.get('root')!=str(store.root)
            or document.get('content_sha256')!=content_hash({k:v for k,v in document.items() if k!='content_sha256'})):
        raise ValueError('execution registry identity differs')
    if document is None:
        document=json.loads((state_root/'attempt-bootstrap.json').read_text())
        if (document.get('schema_version')!='corrected344-attempt-bootstrap-v1'
                or document.get('root')!=str(store.root) or document.get('complete') is not True
                or document.get('content_sha256')!=content_hash({k:v for k,v in document.items() if k!='content_sha256'})):
            raise ValueError('complete attempt bootstrap differs')
    attempts=document.get('attempts',[])
    if (document.get('run_identity_sha256')!=store.identity_hash or not isinstance(attempts,list)
            or not attempts or len(attempts)>64
            or any(not isinstance(v,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*',v) for v in [*attempts,attempt])
            or len(attempts)!=len(set(attempts))):
        raise ValueError('registered execution attempts differ')
    updated=sorted(set(attempts)|{attempt})
    if len(updated)>64:raise ValueError('execution attempt bound exceeded')
    if existing is None or updated!=attempts:
        document=dict(schema_version='corrected344-attempt-registry-v1',root=str(store.root),
            run_identity_sha256=store.identity_hash,attempts=updated)
        document['content_sha256']=content_hash(document)
        store.write_json('attempt_registry.json',document)
    return updated


def verify_registered_sources(store,day,attempts,receipts):
    for source in SOURCES:
        current=receipts[source]['attempt']
        if current not in attempts:raise ValueError('source belongs to an unregistered execution')
        for attempt in attempts:
            state=store.read_json(Path('attempts')/attempt/'source_states'/day/(source+'.json'),optional=True)
            if state is None:
                if attempt==current:raise ValueError('accepted source execution record is missing')
                continue
            if (state.get('date')!=day or state.get('source')!=source or state.get('attempt')!=attempt
                    or state.get('run_identity_sha256')!=store.identity_hash or attempt!=current):
                raise ValueError('additional source execution needs complete storage reconciliation')
            if state.get('status')=='accepted' and state.get('receipt_sha256')!=store.receipt_hash(day,source):
                raise ValueError('source execution receipt identity differs')


def registered_day_paths(store,day,attempts):
    receipts={source:store.load(day,source) for source in (*SOURCES,'model328')}
    if any(v is None for v in receipts.values()):raise ValueError('complete accepted sources are required')
    verify_registered_sources(store,day,attempts,receipts)
    raw=store.root/'old256/runs'/day/receipts['old']['attempt']
    bucket=raw/'derived_day_buckets/formal_derived_day_buckets_v1/win_0930_0935'/('date='+day)
    release=release_record(bucket,publisher=store.publisher)
    if release is None:raise ValueError('accepted order release is required')
    paths={Path(v['path']) for v in release['retained'] if Path(v['path'])!=store.root/'run_identity.json'}
    paths.update(raw/name for name in ('effective_config.json','progress.json','result.json','run_identity.json',
        'panel_invariants.parquet','stage_metrics.parquet','universe_accounting.parquet','performance/query_telemetry.jsonl'))
    paths.update(bucket/name for name in ('ORDER_AUDIT_RELEASE.json','ORDER_AUDIT_RELEASE_COMPLETE.json'))
    result=store.publisher.read_json(raw/'result.json')
    if (result.get('passed') is not True or result.get('dates')!=[day] or result.get('formal_column_count')!=272
            or result.get('labels_built') is not False or result.get('f40_matching_cache') is not None
            or result.get('f40_reuse_roots')!=[] or result.get('profile_instrumented') is not False
            or result.get('diagnostic_stock') is not None or result.get('profile_stock') is not None):
        raise ValueError('registered artifact inventory requires the frozen factor-only output contract')
    complete=raw/'formal_multiwindow/formal_multiwindow_runner_v2'/('complete_'+day+'_'+day+'.json')
    if Path(result['complete_manifest_path'])!=complete:raise ValueError('complete output path differs')
    paths.add(complete)
    scheduler=complete.parent/'scheduler'/('scheduler_'+day+'_'+day)
    paths.update(Path(str(scheduler)+suffix) for suffix in ('.jsonl','.failures.jsonl','.progress.jsonl','.progress.checkpoint.json'))
    block=raw/'panel_win0930_0935/factor_blocks'/('date='+day)
    manifest=store.publisher.read_json(block/'manifest.json');paths.add(block/'manifest.json')
    components=resolve_artifact_components(block,expected_artifact_schema=FACTOR_BLOCK_SCHEMA_VERSION,
        object_publication=store.publisher,manifest_snapshot=manifest)
    paths.update(components.values())
    expected={components[row['name']]:row['byte_size'] for row in manifest['components']}
    paths.add(store.root/'day_receipts'/day/'model328/completion_timing.json')
    optional={store.root/'day_receipts'/day/source/'state.json' for source in SOURCES}
    optional.update(store.root/'production_days'/day/name for name in ('metrics.json','resource_history.json'))
    return paths|optional,optional,expected


def measure_registered_files(objects,root,paths,optional,expected):
    root=Path(os.path.abspath(root));mount=Path(os.path.abspath('/home/wangly/hdd-store'))
    optional={Path(os.path.abspath(v)) for v in optional}
    expected={Path(os.path.abspath(k)):v for k,v in expected.items()}
    rows=[]
    for original in sorted(paths):
        if '..' in original.parts:raise ValueError('registered artifact path has relative segments')
        path=Path(os.path.abspath(original))
        if root not in path.parents:raise ValueError('registered artifact escapes its factor bank')
        key=path.relative_to(mount).as_posix()
        try:identity=storage_read(objects.head,key)
        except Exception as error:
            if path in optional and getattr(error,'status',None)==404:continue
            raise
        if (identity.get('uid')!='1007' or not stat.S_ISREG(int(identity.get('mode') or '0'))
                or type(identity.get('bytes')) is not int or identity['bytes']<0
                or path in expected and identity['bytes']!=expected[path]):
            raise ValueError('registered artifact ownership, type or size differs')
        rows.append(dict(key=key,bytes=identity['bytes']))
    return sorted(rows,key=lambda v:v['key'])


def registered_day_inventory(objects,store,day,attempts):
    paths,optional,expected=registered_day_paths(store,day,attempts)
    rows=measure_registered_files(objects,store.root,paths,optional,expected)
    relative=Path('production_days')/day/'inventory.json'
    source_hashes={source:store.receipt_hash(day,source) for source in (*SOURCES,'model328')}
    record=store.read_json(relative,optional=True)
    if record is not None:
        if (record.get('schema_version')!='corrected344-registered-artifact-inventory-v1'
                or record.get('run_identity_sha256')!=store.identity_hash or record.get('date')!=day
                or record.get('source_receipts')!=source_hashes or record.get('artifacts')!=rows):
            raise ValueError('registered artifact inventory changed after acceptance')
    else:
        record=dict(schema_version='corrected344-registered-artifact-inventory-v1',date=day,
            run_identity_sha256=store.identity_hash,source_receipts=source_hashes,artifacts=rows)
        store.write_json(relative,record)
    own=measure_registered_files(objects,store.root,{store.root/relative},set(),{})
    return dict(bytes=sum(v['bytes'] for v in rows+own),objects=len(rows)+1,
        method='accepted-artifact-head-v1',record_path=str(store.root/relative))


def counters():
    scope = Path(observe_scope_resources()["scope"])
    cpu = dict(line.split() for line in (scope/"cpu.stat").read_text().splitlines())
    try:
        io_rows = (scope/"io.stat").read_text().splitlines()
    except FileNotFoundError:
        return dict(cpu_seconds=int(cpu["usage_usec"])/1e6,rbytes=None,wbytes=None,io_status="unavailable")
    io = {"rbytes":0,"wbytes":0}
    for line in io_rows:
        fields = dict(item.split("=") for item in line.split()[1:])
        for key in io:
            io[key] += int(fields.get(key,0))
    return dict(cpu_seconds=int(cpu["usage_usec"])/1e6,io_status="observed",**io)


def run(args):
    revision(args.expected_revision)
    selected_files()
    preflight = json.loads(args.input_preflight.read_text())
    if (preflight["revision"] != args.expected_revision or preflight["content_sha256"] !=
            content_hash({k:v for k,v in preflight.items() if k != "content_sha256"})):
        raise ValueError("production input identity differs")
    verify_preflight_files(preflight)
    if file_identity(args.resource_config) != preflight["resource_config"]:
        raise ValueError("production resource identity differs")
    native_allocation_environment(require_no_thp=True)
    if str(args.output_root).rstrip("/")+"/" != PRODUCTION_BANK:
        raise ValueError("production output is outside the exact approved task directory")
    manifest = load_corrected344_manifest()
    resources = json.loads(args.resource_config.read_text())
    identity = dict(schema_version="corrected-344-production-run-v1", revision=args.expected_revision,
        canonical_dates=preflight["dates"], priority_dates=[], performance_policy="record_only",
        model_columns=[row["model_column"] for row in manifest["features"]], resource_configs=resources,
        stock_keys_sha256=preflight["stock_keys_sha256"], input_preflight_content_sha256=preflight["content_sha256"],
        scientific_identity=dict(runtime_content_sha256=preflight["runtime_content_sha256"],
            feature_manifest_sha256=manifest["content_sha256"], replay_parameter_binding=preflight["replay_parameter_binding"]),
        business_code=business_code_identity(ROOT), selected_trial=preflight["selected_version"]["complete_process_sample"])
    publisher = object_publication_settings(args)
    store = ReceiptStore(args.output_root, args.hot_root, identity, manifest, publisher=publisher)
    original = store.read_json("run_identity.json", optional=True)
    store.root.mkdir(parents=True, exist_ok=True)
    if original is not None and original != identity:
        validate_corrected344_continuation(original,identity,read_receipt=read_reference)
        store = ReceiptStore(args.output_root,args.hot_root,original,manifest,publisher=publisher)
        store.write_json(Path('attempts')/args.attempt/'execution_identity.json',dict(
            schema_version='corrected-344-production-continuation-v1',attempt=args.attempt,
            receipt_identity_sha256=content_hash(original),execution_identity=identity))
    else:
        store.write_json("run_identity.json", identity)
    if not probe_write(store)["available"]:
        raise ValueError("production storage probe failed")
    attempts=register_attempts(store,args.state_root,args.attempt)
    from algobench.formal_production_audit import ProductionAuditJournal
    audit_journal = ProductionAuditJournal(store)
    objects = Objects(timeout=20)
    baseline = preflight["storage_admission"]["account_bytes"]
    progress = dict(status="running", total_dates=len(preflight["dates"]), columns=344,
        held_source_gap_dates=preflight["held_source_gap_dates"], accepted_dates=[], retained_bytes=0,
        revision=args.expected_revision, output_root=str(args.output_root), attempt=args.attempt)
    args.feature_manifest = DEFAULT_SCOPE
    def update(**fields):
        progress.update(fields)
        durable_json(args.state_root/"progress.json", progress)
        store.write_json("production_progress.json", progress)
    try:
        for day in preflight["dates"]:
            revision(args.expected_revision)
            if day in preflight["held_source_gap_dates"]:
                update(status="held_source_gap", current_date=day)
                return 2
            budget = capacity(storage_read(objects.account), baseline=baseline, retained=progress["retained_bytes"])
            update(current_date=day, phase="source_acceptance", storage=budget)
            existing = store.load(day, "model328")
            if existing is None:
                fresh_sources = all(store.load(day,source) is None for source in SOURCES)
                before = counters()
                started = business_clock()
                adapters = source_adapters(args, identity, manifest)
                try:
                    for source in SOURCES:
                        update(current_source=source)
                        if store.load(day,source) is None:
                            complete_current_source(store, adapters, day, source, args.attempt)
                    completed = store.accept_completed_day(merge_day(args)(day,args.attempt,store),
                        started=started, fresh_sources=fresh_sources, finalize=finalize_accepted_day)
                finally:
                    history = args._model_sources.close()
                    store.write_json(Path("production_days")/day/"resource_history.json", history)
                after = counters()
                seconds = business_clock()-started
                cpu = after["cpu_seconds"]-before["cpu_seconds"]
                metrics = dict(date=day, active_wall_seconds=seconds, cpu_seconds=cpu,
                    average_effective_cores=cpu/seconds,
                    read_bytes=after["rbytes"]-before["rbytes"] if after["rbytes"] is not None and before["rbytes"] is not None else None,
                    written_bytes=after["wbytes"]-before["wbytes"] if after["wbytes"] is not None and before["wbytes"] is not None else None,
                    io_status=after["io_status"],resources=observe_scope_resources(),
                    accepted_day_wall_seconds=completed["business_wall_seconds"], performance_passed=completed["performance_passed"],
                    fresh_sources=fresh_sources, complete_business_timing=completed["complete_business_timing"])
                store.write_json(Path("production_days")/day/"metrics.json", metrics)
                print(json.dumps(dict(event="day_accepted",**metrics)),flush=True)
            else:
                finalize_accepted_day(store,day)
                timing = existing.get("completion_timing",{})
                if timing.get("finalization_pending"):
                    timing = {**timing,"finalization_pending":False,"complete_business_timing":False,
                        "boundary":"accepted-day finalization repair; complete fresh-process timing unavailable"}
                    store.write_json(store._base(day,"model328")/"completion_timing.json",timing)
                    store.load(day,"model328")
            inventory = registered_day_inventory(objects,store,day,attempts)
            progress["accepted_dates"].append(day)
            progress["retained_bytes"] += inventory["bytes"]
            capacity(storage_read(objects.account),baseline=baseline,retained=progress["retained_bytes"])
            update(phase="day_complete", completed_dates=len(progress["accepted_dates"]), last_inventory=inventory)
            audit_journal.record(day)
        update(status="complete",phase="complete")
        return 0
    except Exception as error:
        update(status="failed",error_type=type(error).__name__,error=str(error))
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("prepare","run"))
    for name in ("input-preflight","accepted-preflight","state-root","resource-config","output-root","scratch-root","hot-root"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--expected-revision",required=True)
    parser.add_argument("--attempt",required=True)
    parser.add_argument("--object-publication-prefix",required=True)
    parser.add_argument("--object-publication-mount",type=Path,required=True)
    args = parser.parse_args()
    return prepare(args) if args.action == "prepare" else run(args)


if __name__ == "__main__":
    raise SystemExit(main())
