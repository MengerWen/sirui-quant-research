"""Run accepted corrected-344 factor days with bounded storage and durable receipts."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, nullcontext
from functools import partial
import json
import os
import re
import stat
from pathlib import Path
import subprocess
import sys
from threading import RLock

ROOT = Path(__file__).resolve().parents[1]
for name in ("因子/algobench/src", "lv2_snapshot_workspace/src", "scripts"):
    sys.path.insert(0, str(ROOT / name))

from algobench.durable_control import durable_json
from algobench.formal_accepted_detail_retention import PRODUCTION_BANK, current_production_bank
from algobench.formal_corrected344_manifest import DEFAULT_SCOPE, CURRENT_METHOD_SCOPE, load_corrected344_manifest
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
from algobench.formal_factor_continuation import validate_corrected344_continuation, CORRECTED344_CONTROL_FILES
from build_szse_model328_performance_gate import read_reference
from run_szse_model328_factor_benchmark import complete_current_source
from release_model328_order_audits import finalize_accepted_day, probe_write
from algobench.formal_order_audit_retention import release_record
from algobench.formal_artifact_commit import resolve_artifact_components, FACTOR_BLOCK_SCHEMA_VERSION

RETAINED_BUDGET = 60_000_000_000
TEMPORARY_BUDGET = 8_000_000_000
RESERVE = 20_000_000_000
CONTROL_BUDGET = 600 * 1024**2
HOT_BUDGET = 8 * 1024**3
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


def capacity(account, *, baseline, retained, reserve_full_run=False, reserve_remaining=False,
             completed=0, daily_bytes=0, total=601):
    quota = account["details"]["quota"]["quota"]
    usage = max(account["size"], baseline + retained)
    growth = RETAINED_BUDGET if reserve_full_run else max(0,RETAINED_BUDGET-retained) if reserve_remaining else 0
    if (type(completed) is not int or not 0<=completed<=total or not 0<=daily_bytes<=retained):
        raise ValueError('production retained date counts differ')
    forecast=retained+daily_bytes/completed*(total-completed)*1.25 if completed>=5 else None
    if (not 0 < usage < quota or retained > RETAINED_BUDGET
            or usage + growth + TEMPORARY_BUDGET + RESERVE > quota):
        raise ValueError("production storage budget exceeds the account capacity")
    if forecast is not None and forecast>RETAINED_BUDGET:
        raise ValueError('production five-date retained forecast exceeds sixty GB')
    return dict(account_bytes=account["size"], conservative_bytes=usage, quota_bytes=quota,
                retained_task_bytes=retained, retained_budget_bytes=RETAINED_BUDGET,
                temporary_budget_bytes=TEMPORARY_BUDGET, reserve_bytes=RESERVE,
                planned_peak_bytes=usage+growth+TEMPORARY_BUDGET+RESERVE,
                completed_dates=completed, projected_retained_bytes=forecast)


def admission_baseline(args, account):
    path = getattr(args, 'account_baseline', None)
    if path is None:
        return account['size'], None
    evidence = json.loads(path.read_text(encoding='utf-8'))
    baseline = evidence.get('conservative_bytes')
    if (evidence.get('schema_version') != 'sirui-account-admission-baseline-v1'
            or evidence.get('account') != 'wangly'
            or evidence.get('quota_bytes') != account['details']['quota']['quota']
            or type(baseline) is not int or baseline < 0
            or evidence.get('content_sha256') != content_hash({k: v for k, v in evidence.items()
                if k != 'content_sha256'})):
        raise ValueError('production account baseline evidence differs')
    return max(account['size'], baseline), file_identity(path)


def current_mode(args):
    return getattr(args,'method','legacy')=='v3'


def require_empty_bank(objects, root):
    prefix = Path(root).relative_to('/home/wangly/hdd-store').as_posix() + '/'
    page = storage_read(objects.page, prefix, limit=1)
    if page['rows'] or page.get('children') or not page['complete']:
        raise ValueError('new production requires an empty native object prefix')


def local_storage_checkpoint(args):
    from _open5m_t1_storage import local_bytes
    from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
    name = args.output_root.parent.name
    expected_control = Path('/home/wangly/.local/state/sirui') / name
    expected_hot = Path('/tmp/wangly-' + name)
    if (args.state_root != expected_control or args.hot_root != expected_hot
            or args.scratch_root != expected_hot / 'scratch'):
        raise ValueError('v3 control, hot and scratch roots differ from their task namespace')
    text = subprocess.check_output(['quota', '-w'], text=True, stderr=subprocess.PIPE)
    row = next((line.split() for line in text.splitlines() if re.match(r'\s*/dev/', line)), None)
    if row is None:
        raise ValueError('production system-disk quota is unavailable')
    available = (int(row[3]) - int(row[1])) * 1024
    control, hot = local_bytes(args.state_root), local_bytes(args.hot_root)
    if available < SYSTEM_FREE_RESERVE_BYTES or control > CONTROL_BUDGET or hot > HOT_BUDGET:
        raise ValueError('production system, control or hot-storage budget exceeded')
    return dict(system_available_bytes=available, control_bytes=control, hot_bytes=hot)


def global_inventory(objects, store, attempts, months):
    paths = {store.root / name for name in ('run_identity.json', 'attempt_registry.json',
                                          'production_progress.json')}
    optional = {store.root / 'attempts' / attempt / 'execution_identity.json' for attempt in attempts}
    optional.add(store.root / 'production_pipeline.json')
    paths.update(store.root / 'production_audits' / (month + '.json') for month in months)
    rows = measure_registered_files(objects, store.root, paths | optional, optional, {})
    return dict(bytes=sum(row['bytes'] for row in rows), objects=len(rows), artifacts=rows)


def reconcile_inventories(objects, store, inventories, attempts):
    for day, expected in inventories.items():
        if expected.get('method')=='accepted-artifact-head-v2':
            reconcile_signed_inventory(objects,store,day,expected,attempts)
        elif registered_day_inventory(objects, store, day, attempts) != expected:
            raise ValueError('accepted day inventory differs at full reconciliation: ' + day)
    return dict(dates=len(inventories), bytes=sum(row['bytes'] for row in inventories.values()))


def settle_progress_inventory(progress, *, daily_bytes, baseline=None, completed=0, total=601):
    """Include the final serialized progress size without re-listing accepted objects."""
    from algobench.ml.contracts import canonical_json_bytes
    inventory = progress.get('global_inventory', {})
    rows = inventory.get('artifacts', [])
    own = next((row for row in rows if row['key'].endswith('/production_progress.json')), None)
    if own is None:
        return
    for _ in range(12):
        own['bytes'] = len(canonical_json_bytes(progress)) + 1
        inventory['bytes'] = sum(row['bytes'] for row in rows)
        progress['retained_bytes'] = daily_bytes + inventory['bytes']
        if baseline is not None and 'storage' in progress:
            old = progress['storage']
            account = dict(size=old['account_bytes'], details={'quota':{'quota':old['quota_bytes']}})
            progress['storage'] = capacity(account, baseline=baseline, retained=progress['retained_bytes'],
                completed=completed, daily_bytes=daily_bytes, total=total)
        if own['bytes'] == len(canonical_json_bytes(progress)) + 1:
            return
    raise ValueError('production progress byte accounting did not converge')


def current_inputs(seed):
    from algobench.formal_runtime_corrected344 import T1_RUNTIME_SCHEMA
    from algobench.formal_scope_runtime import validate_scope_binding
    runtime_path=Path(seed['fixed_inputs']['runtime']['path'])
    runtime=json.loads(runtime_path.read_text())
    manifest=load_corrected344_manifest(CURRENT_METHOD_SCOPE)
    binding=current_replay_parameter_binding(runtime)
    if (runtime.get('schema_version')!=T1_RUNTIME_SCHEMA or seed.get('scope_runtime_mode','matched')!='matched'
            or seed['feature_manifest']!=file_identity(CURRENT_METHOD_SCOPE)
            or seed['feature_manifest_sha256']!=manifest['content_sha256']
            or binding!=seed['replay_parameter_binding']):
        raise ValueError('v3 production requires its matched T1 runtime and frozen v7 scope')
    validate_scope_binding(manifest,binding,runtime_sha256=sha256_file(runtime_path))
    return runtime,manifest,binding


def selected_code_compatibility(args, source, target, sample_sha256):
    if source == target:
        return None
    path = getattr(args, 'selected_execution_compatibility', None)
    if path is None or not isinstance(source, dict):
        raise ValueError('v3 production selected Z3-D acceptance differs')
    evidence = json.loads(path.read_text(encoding='utf-8'))
    original = {row['path']: row for row in source['files']}
    current = {row['path']: row for row in target['files']}
    changed = sorted(name for name in original.keys() | current.keys() if original.get(name) != current.get(name))
    backend = lambda code: {k: v for k, v in code.items() if k not in ('files', 'sha256')}
    if (len(original) != len(source['files']) or len(current) != len(target['files'])
            or not changed or not set(changed) <= CORRECTED344_CONTROL_FILES
            or backend(source) != backend(target)
            or evidence.get('schema_version') != 'corrected344-control-entry-compatibility-v1'
            or evidence.get('source_sample_sha256') != sample_sha256
            or evidence.get('source_business_code_sha256') != source['sha256']
            or evidence.get('target_business_code_sha256') != target['sha256']
            or evidence.get('allowed_control_files') != changed
            or evidence.get('content_sha256') != content_hash({k: v for k, v in evidence.items()
                if k != 'content_sha256'})):
        raise ValueError('production control-entry compatibility differs')
    return dict(declaration=file_identity(path), source_business_code_sha256=source['sha256'],
        target_business_code_sha256=target['sha256'], source_sample_sha256=sample_sha256,
        compatible_control_files=changed)


def current_selection(args,seed,*,expected_business_code=None):
    sample_path=getattr(args,'complete_process_sample',None)
    expected=getattr(args,'expected_sample_sha256',None)
    if sample_path is None or not isinstance(expected,str) or not re.fullmatch(r'[0-9a-f]{64}',expected):
        raise ValueError('v3 production requires the exact Z3-D sample and SHA')
    if seed.get('incremental_execution_compatibility'):
        from algobench.formal_factor_execution_compatibility import validate_compatibility
        parent_selection=seed.get('incremental_parent_selection',seed.get('selected_version',{}))
        source_reference=parent_selection.get('complete_process_sample',{})
        if (source_reference.get('sha256')!=expected
                or source_reference.get('path')!=str(sample_path)):
            raise ValueError('父批次选版样本与实际请求不一致')
        source=read_reference(source_reference)
        parent_compatibility=parent_selection.get('execution_compatibility')
        if parent_compatibility is not None:
            declaration=parent_compatibility.get('declaration',{})
            parent_path=getattr(args,'selected_execution_compatibility',None)
            if parent_path is None or file_identity(parent_path)!=declaration:
                raise ValueError('父批次选版衔接凭证改变')
        if selected_code_compatibility(args,source['identity']['business_code'],
                parent_selection.get('business_code'),expected)!=parent_compatibility:
            raise ValueError('父批次选版衔接与完整样本不一致')
        reference=seed['incremental_execution_compatibility']
        raw=Path(reference['path']).read_bytes()
        if sha256_file(Path(reference['path']))!=reference['file_sha256']:
            raise ValueError('增量执行兼容凭证在预检后改变')
        code=business_code_identity(ROOT,json.loads(args.resource_config.read_text())) if expected_business_code is None else expected_business_code
        science=dict(runtime_content_sha256=seed['runtime_content_sha256'],
            feature_manifest_sha256=seed['feature_manifest_sha256'],replay_parameter_binding=seed['replay_parameter_binding'])
        certificate=json.loads(raw)
        target=validate_compatibility(certificate,source_revision=source['identity']['revision'],
            target_revision=args.expected_revision,target_business_code=code,scientific_identity=science,
            resources=json.loads(args.resource_config.read_text()),source_sample_sha256=expected,read_reference=read_reference,
            columns=[row['model_column'] for row in load_corrected344_manifest(CURRENT_METHOD_SCOPE)['features']])
        return dict(schema_version='corrected344-target-production-selection-v1',business_code=code,
            complete_process_sample=certificate['target_sample'],business_seconds=target['business_wall_seconds'],
            execution_compatibility=reference)
    sample,digest=object_publication_settings(args).read_json(sample_path,with_sha256=True)
    code=business_code_identity(ROOT,json.loads(args.resource_config.read_text())) if expected_business_code is None else expected_business_code
    compatibility = selected_code_compatibility(args, sample.get('identity', {}).get('business_code'), code, digest)
    manifest=load_corrected344_manifest(CURRENT_METHOD_SCOPE)
    science=dict(runtime_content_sha256=seed['runtime_content_sha256'],
        feature_manifest_sha256=manifest['content_sha256'],replay_parameter_binding=seed['replay_parameter_binding'])
    if (digest!=expected or sample.get('date')!='2026-03-19'
            or sample.get('schema_version')!='szse-model328-complete-process-sample-v1'
            or sample.get('source')!='model328' or sample.get('role')!='optimized'
            or sample.get('business_correctness_passed') is not True or sample.get('resource_passed') is not True
            or sample.get('fresh_process') is not True or sample.get('complete_business_timing') is not True
            or sample.get('profile_instrumented') is not False
            or sample.get('identity',{}).get('scientific_identity')!=science
            or sample['identity'].get('resource_configs')!=json.loads(args.resource_config.read_text())
            or sample.get('columns')!=[row['model_column'] for row in manifest['features']]
            or not 0<sample.get('business_wall_seconds',float('inf'))<float('inf')):
        raise ValueError('v3 production selected Z3-D acceptance differs')
    return dict(schema_version='corrected344-target-production-selection-v1',business_code=code,
        complete_process_sample=dict(path=str(sample_path),sha256=digest),business_seconds=sample['business_wall_seconds'],
        **(dict(execution_compatibility=compatibility) if compatibility is not None else {}))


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


def source_gap_dates(receipts, *, runtime=None):
    held = {day: row["data_source_gaps"] for day,row in receipts.items() if row.get("data_source_gaps")}
    if runtime is None:
        if set(held) != {"2026-06-30"} or [row["code"] for row in held["2026-06-30"]] != ["302132"]:
            raise ValueError("registered source-gap boundary differs")
        return held
    from algobench.formal_production_source_gaps import validate_gap_proofs
    total = 0
    for day, row in receipts.items():
        gaps = row.get('data_source_gaps', [])
        count = row.get('data_source_gap_stock_days', 0)
        if type(count) is not int or count != len(gaps):
            raise ValueError('frozen daily source-gap counts differ')
        validate_gap_proofs(gaps, day)
        total += count
    expected = runtime['structural_calibration'].get('data_source_gap_stock_days')
    if type(expected) is not int or total != expected:
        raise ValueError('frozen full-period source-gap count differs')
    return held


def prepare(args):
    revision(args.expected_revision)
    current=current_mode(args)
    selected = None if current else selected_files()
    seed = json.loads(args.accepted_preflight.read_text())
    if (seed.get("status") != "accepted"
            or seed.get("content_sha256") != content_hash({k:v for k,v in seed.items() if k != "content_sha256"})):
        raise ValueError("accepted P75 input receipt differs")
    verify_preflight_files(seed)
    if not current and (seed["fixed_inputs"]["runtime"]["file_sha256"] != RUNTIME_SHA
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
    held = source_gap_dates(replay, runtime=runtime if current else None)
    if current:
        runtime,manifest,binding=current_inputs(seed)
        selected=current_selection(args,seed)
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
    baseline, baseline_evidence = admission_baseline(args, account)
    budget = capacity(account, baseline=baseline, retained=0, reserve_full_run=True)
    budget.update(baseline_bytes=baseline, baseline_evidence=baseline_evidence)
    manifest = load_corrected344_manifest(CURRENT_METHOD_SCOPE) if current else load_corrected344_manifest()
    preflight = {**seed, "schema_version": "corrected-344-production-preflight-v1",
        "revision": args.expected_revision, "dates": dates, "stock_keys_sha256": keys,
        "python_runtime": python_runtime_identity(), "held_source_gap_dates": held,
        "selected_version": selected, "storage_admission": budget, "resource_config": file_identity(args.resource_config)}
    preflight.pop("selected_date", None)
    if current:
        if not current_production_bank(args.output_root):
            raise ValueError('v3 production root must match its approved UTC task namespace')
        if getattr(args, 'resume_existing', False):
            original = publisher.read_json(args.output_root/'run_identity.json')
            if original.get('schema_version') != 'corrected-344-production-run-v1':
                raise ValueError('continuation requires an accepted production bank identity')
        else:
            require_empty_bank(Objects(timeout=20), args.output_root)
        preflight['local_storage_admission'] = local_storage_checkpoint(args)
        preflight.update(production_method='v3',registered_source_gap_dates=held,held_source_gap_dates={},
                         overlap_days=getattr(args, 'overlap_days', 1))
    preflight.pop("content_sha256", None)
    preflight["content_sha256"] = content_hash(preflight)
    if preflight["feature_manifest_sha256"] != manifest["content_sha256"]:
        raise ValueError("production feature scope differs")
    args.state_root.mkdir(parents=True, exist_ok=True)
    if args.input_preflight.exists():
        raise ValueError("new production preflight already exists")
    durable_json(args.input_preflight, preflight)
    print(json.dumps(dict(status="accepted", dates=len(dates), held_dates=list(held), storage=budget)), flush=True)


def register_attempts(store,state_root,attempt,*,fresh=False):
    existing=store.read_json('attempt_registry.json',optional=True)
    document=existing
    if existing is not None and (document.get('schema_version')!='corrected344-attempt-registry-v1'
            or document.get('root')!=str(store.root)
            or document.get('content_sha256')!=content_hash({k:v for k,v in document.items() if k!='content_sha256'})):
        raise ValueError('execution registry identity differs')
    if document is None:
        if fresh:
            document=dict(schema_version='corrected344-attempt-bootstrap-v1',root=str(store.root),
                run_identity_sha256=store.identity_hash,attempts=[attempt],complete=True)
            document['content_sha256']=content_hash(document)
        else:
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
    from algobench.formal_order_audit_storage import summary_completion, SUMMARY_COMPLETION_NAME
    summary = summary_completion(bucket, publisher=store.publisher,
        run_identity_sha256=store.identity_hash) if release is None else None
    retention = release if release is not None else summary
    if retention is None:raise ValueError('accepted order release or summary completion is required')
    paths={Path(v['path']) for v in retention['retained'] if Path(v['path'])!=store.root/'run_identity.json'}
    paths.update(raw/name for name in ('effective_config.json','progress.json','result.json','run_identity.json',
        'panel_invariants.parquet','stage_metrics.parquet','universe_accounting.parquet','performance/query_telemetry.jsonl'))
    paths.update(bucket/name for name in (('ORDER_AUDIT_RELEASE.json','ORDER_AUDIT_RELEASE_COMPLETE.json')
        if release is not None else (SUMMARY_COMPLETION_NAME,)))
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
    if store.identity['resource_configs'].get('record_worker_cpu', False):
        paths.add(store.root/'production_days'/day/'worker_cpu.json')
    return paths|optional,optional,expected


def measure_registered_files(objects,root,paths,optional,expected,*,identities=False):
    from algobench.formal_object_inventory import measure_registered_artifacts
    return measure_registered_artifacts(objects,root,paths,optional,expected,
        mount='/home/wangly/hdd-store',uid=1007,read=storage_read,include_identity=identities)


def attempt_state_paths(store,day,attempts):
    return {store.root/'attempts'/attempt/'source_states'/day/(source+'.json')
        for attempt in attempts for source in SOURCES}


def reconcile_signed_inventory(objects,store,day,expected,attempts):
    path=store.root/'production_days'/day/'inventory.json'
    mount=Path('/home/wangly/hdd-store')
    record,digest=store.publisher.read_json(path,with_sha256=True)
    if (digest!=expected['record_sha256'] or str(path)!=expected['record_path']
            or expected['record_identity']['key']!=path.relative_to(mount).as_posix()
            or record.get('schema_version')!='corrected344-registered-artifact-inventory-v2'
            or record.get('date')!=day or record.get('run_identity_sha256')!=store.identity_hash):
        raise ValueError('signed inventory identity differs: '+day)
    original=[*record['artifacts'],expected['record_identity']]
    paths={mount/row['key'] for row in original}
    optional={mount/key for key in record['optional_absent']}
    optional.update(attempt_state_paths(store,day,attempts)-paths)
    actual=measure_registered_files(objects,store.root,paths|optional,optional,
        {mount/row['key']:row['bytes'] for row in original},identities=True)
    if (actual!=sorted(original,key=lambda row:row['key'])
            or sum(row['bytes'] for row in actual)!=expected['bytes']
            or len(actual)!=expected['objects']):
        raise ValueError('accepted object identity differs at full reconciliation: '+day)


def stage_detail_inventory(store, day):
    """在替换已签收明细前逐字保存原容量清单，供迁移校验。"""
    from algobench.formal_order_audit_storage import resolve_order_audit_storage
    from algobench.formal_accepted_detail_retention import category, record as detail_record
    if (not current_production_bank(store.root) or resolve_order_audit_storage(
            store.identity['resource_configs'].get('order_audit_storage', 'full'), day) != 'summary'):
        return
    base = Path('production_days')/day
    record = store.read_json(base/'inventory.json', optional=True)
    if record is None or store.read_json(base/'inventory-before-detail-summary.json', optional=True) is not None:
        return
    details = []
    for row in record['artifacts']:
        path = '/home/wangly/hdd-store/'+row['key']
        try: category(path)
        except ValueError: continue
        details.append(path)
    if details and all(detail_record(path) is not None for path in details):
        return
    objects = Objects(timeout=20)
    paths = {Path('/home/wangly/hdd-store')/row['key'] for row in record['artifacts']}
    actual = measure_registered_files(objects, store.root, paths, set(), {}, identities=True)
    if actual != record['artifacts']:
        raise ValueError('detail migration requires the original accepted inventory identities')
    original_path = store.root/base/'inventory.json'
    _, digest = store.publisher.read_json(original_path, with_sha256=True)
    local = store.hot_root/base/'inventory-before-detail-summary.json'
    local.parent.mkdir(parents=True, exist_ok=True)
    store.publisher.stage_verified(original_path, local, expected_sha256=digest, maximum_bytes=4*1024**2)
    from algobench.artifact_io import publish_file
    published = publish_file(local, store.root/base/local.name, object_publication=store.publisher,
        prepare_parent=False)
    if published != digest:
        raise ValueError('original inventory preservation changed its bytes')


def detail_inventory_migration(objects, store, day, original, updated):
    """仅允许有原验收哈希凭证的清单、遥测摘要替换。"""
    from algobench.formal_accepted_detail_retention import record as detail_record
    base = Path('production_days')/day
    preserved = store.publisher.read_json(store.root/base/'inventory-before-detail-summary.json',
        optional=True, with_sha256=True)
    if preserved is None:
        raise ValueError('registered artifact inventory changed after acceptance')
    saved, digest = preserved
    if saved != original:
        raise ValueError('registered artifact inventory changed after acceptance')
    metadata = lambda value: {k:v for k,v in value.items() if k not in ('artifacts', 'optional_absent')}
    if metadata(original) != metadata(updated):
        raise ValueError('detail inventory migration changed source or execution identity')
    before = {row['key']:row for row in original['artifacts']}
    after = {row['key']:row for row in updated['artifacts']}
    evidence_keys = {(store.root/base/name).relative_to('/home/wangly/hdd-store').as_posix()
        for name in ('inventory-before-detail-summary.json', 'detail-inventory-migration.json')}
    if (before.keys()-after.keys() or after.keys()-before.keys()-evidence_keys
            or not (set(original.get('optional_absent', ())) ^ set(updated.get('optional_absent', ()))) <= evidence_keys):
        raise ValueError('detail inventory migration changed artifact coverage')
    changes = []
    for key, previous in before.items():
        current = after[key]
        if previous == current:
            continue
        path = '/home/wangly/hdd-store/'+key
        certificate = detail_record(path)
        if (certificate is None or certificate.get('storage') != 's3'
                or previous['bytes'] != certificate['original_bytes']
                or current['bytes'] != certificate['summary_bytes']
                or storage_read(objects.hash, objects.head(key)) != certificate['summary_sha256']):
            raise ValueError('detail inventory migration lacks an exact accepted replacement certificate')
        changes.append(certificate)
    if sorted(row['category'] for row in changes) != ['manifest', 'telemetry']:
        raise ValueError('detail inventory migration requires exactly two accepted metadata replacements')
    proof = dict(schema_version='corrected344-detail-inventory-migration-v1', date=day,
        run_identity_sha256=store.identity_hash, original_inventory_sha256=digest,
        original_artifacts_sha256=content_hash(original['artifacts']),
        current_artifacts_sha256=content_hash([row for row in updated['artifacts'] if row['key'] not in evidence_keys]),
        certificates=changes)
    proof['content_sha256'] = content_hash(proof)
    old = store.read_json(base/'detail-inventory-migration.json', optional=True)
    if old is not None and old != proof:
        raise ValueError('detail inventory migration proof changed')
    if old is None:
        store.write_json(base/'detail-inventory-migration.json', proof)


def registered_day_inventory(objects,store,day,attempts):
    relative=Path('production_days')/day/'inventory.json'
    record=store.read_json(relative,optional=True)
    identities=record is None or record.get('schema_version')=='corrected344-registered-artifact-inventory-v2'
    paths,optional,expected=registered_day_paths(store,day,attempts)
    if store.read_json(Path('production_days')/day/'inventory-before-detail-summary.json', optional=True) is not None:
        evidence_paths = {store.root/'production_days'/day/name for name in
            ('inventory-before-detail-summary.json', 'detail-inventory-migration.json')}
        paths.update(evidence_paths)
        optional.update(evidence_paths)
    if identities:
        original_attempts=attempts if record is None else record['registered_attempts']
        states=attempt_state_paths(store,day,original_attempts)
        paths.update(states)
        optional.update(states)
        paths.update(store.root/'day_receipts'/day/source/'receipt.json' for source in (*SOURCES,'model328'))
    rows=measure_registered_files(objects,store.root,paths,optional,expected,identities=identities)
    source_hashes={source:store.receipt_hash(day,source) for source in (*SOURCES,'model328')}
    schema='corrected344-registered-artifact-inventory-v'+('2' if identities else '1')
    value=dict(schema_version=schema,date=day,
        run_identity_sha256=store.identity_hash,source_receipts=source_hashes,artifacts=rows)
    if identities:
        value['registered_attempts']=list(original_attempts)
        present={row['key'] for row in rows}
        value['optional_absent']=sorted(path.relative_to('/home/wangly/hdd-store').as_posix()
            for path in optional if path.relative_to('/home/wangly/hdd-store').as_posix() not in present)
    if record is not None:
        if record!=value:
            detail_inventory_migration(objects,store,day,record,value)
            rows=measure_registered_files(objects,store.root,paths,optional,expected,identities=identities)
            value['artifacts']=rows
            present={row['key'] for row in rows}
            value['optional_absent']=sorted(path.relative_to('/home/wangly/hdd-store').as_posix()
                for path in optional if path.relative_to('/home/wangly/hdd-store').as_posix() not in present)
            digest=store.write_json(relative,value)
        else:
            digest=store.publisher.read_json(store.root/relative,with_sha256=True)[1] if identities else None
    else:
        digest=store.write_json(relative,value)
    own=measure_registered_files(objects,store.root,{store.root/relative},set(),{},identities=identities)
    result=dict(bytes=sum(v['bytes'] for v in rows+own),objects=len(rows)+1,
        method='accepted-artifact-head-v'+('2' if identities else '1'),record_path=str(store.root/relative))
    if identities:
        result.update(record_sha256=digest,record_identity=own[0])
    return result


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
    current = current_mode(args)
    if not current:
        selected_files()
    preflight = json.loads(args.input_preflight.read_text())
    if (preflight["revision"] != args.expected_revision or preflight["content_sha256"] !=
            content_hash({k:v for k,v in preflight.items() if k != "content_sha256"})):
        raise ValueError("production input identity differs")
    verify_preflight_files(preflight)
    if file_identity(args.resource_config) != preflight["resource_config"]:
        raise ValueError("production resource identity differs")
    native_allocation_environment(require_no_thp=True)
    if current:
        current_inputs(preflight)
        if (preflight.get('production_method') != 'v3' or preflight['held_source_gap_dates']
                or preflight.get('overlap_days', 1) != getattr(args, 'overlap_days', 1)
                or current_selection(args, preflight) != preflight['selected_version']):
            raise ValueError('v3 production preflight or Z3-D selection differs')
        if not current_production_bank(args.output_root):
            raise ValueError('v3 production root differs from the approved task namespace')
        local_storage_checkpoint(args)
        args.hot_root.mkdir(parents=True, exist_ok=True)
        os.environ['SIRUI_OBJECT_REFERENCE_BARRIER'] = str(args.hot_root / '.object-reference.lock')
    elif str(args.output_root).rstrip("/")+"/" != PRODUCTION_BANK:
        raise ValueError("production output is outside the exact approved task directory")
    manifest = load_corrected344_manifest(CURRENT_METHOD_SCOPE) if current else load_corrected344_manifest()
    resources = json.loads(args.resource_config.read_text())
    identity = dict(schema_version="corrected-344-production-run-v1", revision=args.expected_revision,
        canonical_dates=preflight["dates"], priority_dates=[], performance_policy="record_only",
        model_columns=[row["model_column"] for row in manifest["features"]], resource_configs=resources,
        stock_keys_sha256=preflight["stock_keys_sha256"], input_preflight_content_sha256=preflight["content_sha256"],
        scientific_identity=dict(runtime_content_sha256=preflight["runtime_content_sha256"],
            feature_manifest_sha256=manifest["content_sha256"], replay_parameter_binding=preflight["replay_parameter_binding"]),
        business_code=business_code_identity(ROOT,resources), selected_trial=preflight["selected_version"]["complete_process_sample"])
    if current:
        identity['overlap_days'] = getattr(args, 'overlap_days', 1)
    publisher = object_publication_settings(args)
    store = ReceiptStore(args.output_root, args.hot_root, identity, manifest, publisher=publisher)
    original = store.read_json("run_identity.json", optional=True)
    if current and original is None:
        require_empty_bank(Objects(timeout=20), store.root)
    store.root.mkdir(parents=True, exist_ok=True)
    if original is not None and original != identity:
        if current and not getattr(args, 'resume_existing', False):
            raise ValueError('v3 continuation requires explicit accepted-receipt reuse')
        validate_corrected344_continuation(original,identity,read_receipt=read_reference)
        store = ReceiptStore(args.output_root,args.hot_root,original,manifest,publisher=publisher)
        store.write_json(Path('attempts')/args.attempt/'execution_identity.json',dict(
            schema_version='corrected-344-production-continuation-v1',attempt=args.attempt,
            receipt_identity_sha256=content_hash(original),execution_identity=identity))
    else:
        store.write_json("run_identity.json", identity)
    if not probe_write(store)["available"]:
        raise ValueError("production storage probe failed")
    attempts = (register_attempts(store,args.state_root,args.attempt,fresh=original is None) if current
                else register_attempts(store,args.state_root,args.attempt))
    from algobench.formal_production_audit import ProductionAuditJournal
    audit_journal = ProductionAuditJournal(store)
    objects = Objects(timeout=20)
    admission = preflight['storage_admission']
    evidence = admission.get('baseline_evidence')
    if evidence is not None and file_identity(Path(evidence['path'])) != evidence:
        raise ValueError('production account baseline changed after admission')
    baseline = max(admission['account_bytes'], admission.get('baseline_bytes', admission['account_bytes']))
    progress = dict(status="running", total_dates=len(preflight["dates"]), columns=len(manifest['features']),
        held_source_gap_dates=preflight["held_source_gap_dates"], accepted_dates=[], retained_bytes=0,
        revision=args.expected_revision, output_root=str(args.output_root), attempt=args.attempt)
    args.feature_manifest = CURRENT_METHOD_SCOPE if current else DEFAULT_SCOPE
    inventories, intervals = {}, {}
    progress_lock = RLock()
    def update(**fields):
        with progress_lock:
            progress.update(fields)
            settle_progress_inventory(progress, daily_bytes=sum(row['bytes'] for row in inventories.values()),
                baseline=baseline if progress['status']=='running' else None, completed=len(inventories), total=len(preflight['dates']))
            durable_json(args.state_root/"progress.json", progress)
            store.write_json("production_progress.json", progress)
    def admit(day):
        revision(args.expected_revision)
        with progress_lock:
            capacity(storage_read(objects.account), baseline=baseline, retained=progress['retained_bytes'])
            if current:
                local_storage_checkpoint(args)
    contexts = ExitStack()
    overlapping = getattr(args, 'overlap_days', 1) == 2
    shared_pair_shards = identity['resource_configs'].get('production_pair_sharding', {}).get('enabled', False)
    if overlapping or shared_pair_shards or identity['resource_configs'].get('shared_compute_budget', False):
        if not current:
            raise ValueError('cross-day production requires the current matched method')
        from algobench.formal_factor_day_pipeline import collect_factor_days
        collection = collect_factor_days(args, identity, manifest, store, preflight['dates'],
            admit=admit, counters=counters, complete_source=complete_current_source,
            overlap_days=getattr(args, 'overlap_days', 1))
        contexts.callback(collection.close)
        scheduled = ((work.day, work) for work in collection)
    else:
        scheduled = ((day, None) for day in preflight['dates'])
    run_started, run_before = business_clock(), counters() if overlapping else None
    try:
        for day, work in scheduled:
            cycle_started = business_clock()
            revision(args.expected_revision)
            if day in preflight["held_source_gap_dates"]:
                update(status="held_source_gap", current_date=day)
                return 2
            budget = capacity(storage_read(objects.account), baseline=baseline, retained=progress["retained_bytes"])
            if current:
                progress['local_storage'] = local_storage_checkpoint(args)
            update(current_date=day, phase="source_acceptance", storage=budget)
            existing = work.existing if work is not None else store.load(day, "model328")
            stage_detail_inventory(store, day)
            finalize = partial(finalize_accepted_day, shared_worker_runtime=True) if work is not None else finalize_accepted_day
            if existing is None:
                if work is not None:
                    before, started, fresh_sources = work.before, work.started, work.fresh_sources
                    with work.shared_compute.external(4):
                        completed = store.accept_completed_day(merge_day(work.args)(day,args.attempt,store),
                            started=started, fresh_sources=fresh_sources, finalize=finalize)
                else:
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
                            started=started, fresh_sources=fresh_sources, finalize=finalize)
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
                metrics['cpu_attribution'] = 'shared_scope_interval' if overlapping else 'single_day_scope_interval'
                if work is not None:
                    metrics['source_collection_seconds'] = work.source_seconds
                    metrics['canonical_commit_wait_and_finalization_seconds'] = seconds-work.source_seconds
                store.write_json(Path("production_days")/day/"metrics.json", metrics)
                print(json.dumps(dict(event="day_accepted",**metrics)),flush=True)
            else:
                with work.shared_compute.external(4) if work is not None else nullcontext():
                    finalize(store,day)
                timing = existing.get("completion_timing",{})
                if timing.get("finalization_pending"):
                    timing = {**timing,"finalization_pending":False,"complete_business_timing":False,
                        "boundary":"accepted-day finalization repair; complete fresh-process timing unavailable"}
                    store.write_json(store._base(day,"model328")/"completion_timing.json",timing)
                    store.load(day,"model328")
            with work.shared_compute.external(4) if work is not None else nullcontext():
                audit_journal.record(day)
                inventory = registered_day_inventory(objects,store,day,attempts)
                inventories[day] = inventory
                progress["accepted_dates"].append(day)
                progress["retained_bytes"] += inventory["bytes"]
                capacity(storage_read(objects.account),baseline=baseline,retained=progress["retained_bytes"])
                update(phase="day_complete", completed_dates=len(progress["accepted_dates"]), last_inventory=inventory)
                if current:
                    if len(inventories) % 50 == 0 or len(inventories) == len(preflight['dates']):
                        progress['full_reconciliation'] = reconcile_inventories(objects, store, inventories, attempts)
                    globals_ = global_inventory(objects, store, attempts, {d[:7] for d in audit_journal.days})
                    daily_bytes = sum(row['bytes'] for row in inventories.values())
                    progress['retained_bytes'] = daily_bytes + globals_['bytes']
                    progress['global_inventory'] = globals_
                    settle_progress_inventory(progress, daily_bytes=daily_bytes)
                    progress['storage'] = capacity(storage_read(objects.account), baseline=baseline,
                        retained=progress['retained_bytes'], completed=len(inventories), daily_bytes=daily_bytes,
                        total=len(preflight['dates']))
                    progress['local_storage'] = local_storage_checkpoint(args)
                    if existing is None:
                        intervals[day] = business_clock() - cycle_started
                    progress['measured_new_dates'] = len(intervals)
                    progress['measured_day_boundary_seconds'] = sum(intervals.values())
                    progress['projected_run_seconds'] = (sum(intervals.values()) / len(intervals) * len(preflight['dates'])
                                                         if len(intervals) >= 10 else None)
                    if overlapping:
                        progress['measured_day_boundary_seconds'] = business_clock()-run_started
                        progress['projected_run_seconds'] = ((business_clock()-run_started)/len(intervals)*len(preflight['dates'])
                                                             if len(intervals)>=10 else None)
                    progress['projection_boundary'] = 'source collection through publication, daily audit and storage checks; active clock'
                    update()
        contexts.close()
        if overlapping:
            after=counters();seconds=business_clock()-run_started
            progress['pipeline_resources']=dict(active_wall_seconds=seconds,
                cpu_seconds=after['cpu_seconds']-run_before['cpu_seconds'],
                average_effective_cores=(after['cpu_seconds']-run_before['cpu_seconds'])/seconds,
                resources=observe_scope_resources())
            progress['global_inventory'] = global_inventory(objects, store, attempts, {d[:7] for d in audit_journal.days})
        update(status="complete",phase="complete")
        return 0
    except Exception as error:
        update(status="failed",error_type=type(error).__name__,error=str(error))
        raise
    finally:
        contexts.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("prepare","run"))
    for name in ("input-preflight","accepted-preflight","state-root","resource-config","output-root","scratch-root","hot-root"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument('--resume-existing', action='store_true')
    parser.add_argument('--account-baseline', type=Path)
    parser.add_argument('--selected-execution-compatibility', type=Path)
    parser.add_argument("--expected-revision",required=True)
    parser.add_argument("--attempt",required=True)
    parser.add_argument('--method', choices=('legacy', 'v3'), default='legacy')
    parser.add_argument('--complete-process-sample', type=Path)
    parser.add_argument('--expected-sample-sha256')
    parser.add_argument('--overlap-days', type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--object-publication-prefix",required=True)
    parser.add_argument("--object-publication-mount",type=Path,required=True)
    args = parser.parse_args()
    return prepare(args) if args.action == "prepare" else run(args)


if __name__ == "__main__":
    raise SystemExit(main())
