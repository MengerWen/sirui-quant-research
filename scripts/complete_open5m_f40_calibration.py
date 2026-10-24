#!/usr/bin/env python3
"""从已冻结的六组结构参数接续601日F40定参并发布八组运行参数。"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

import calibrate_open5m_f40_stages as stages
from benchmark_open5m_calibration_v7 import scope_path
from benchmark_open5m_f40_daily import verify_day_output, STAGES
from build_open5m_selected_date_calibration_result import _group_result
from algobench.artifact_io import ObjectPublication
from algobench.formal_calibration_lineage import scientific_code_identity
from algobench.formal_calibration_scope import CORRECTED344_GROUPS, FULL_DATES_SHA256
from algobench.formal_parameter_contracts import PARAMETER_CONTRACTS
from algobench.formal_runtime_corrected344 import (
    corrected344_structural_binding, validate_full_dates, validate_replay_receipts,
)
from run_guarded import _read_cgroup_resource_snapshot, _resource_usage_delta
from run_open5m_real_data_calibration import load_calibration_kernels
from algobench.durable_control import durable_json
from cleanup_wangly_s3 import StorageError

CORE_GROUPS = tuple(n for n in CORRECTED344_GROUPS if n not in ('f40_matching_gates', 'lambda40'))


def publish_control(path, record, *, publisher=None, reader=None):
    """超时后先核对同一内容；只重试一次相同控制写入。"""
    publisher = publisher or stages._publish_stage_record
    reader = reader or stages._read_stage_record
    for attempt in range(2):
        try:
            return publisher(path, record)
        except StorageError as exc:
            if exc.status != 0 or exc.code != 'TimeoutError':
                raise
            try:
                existing = reader(path, optional=True)
            except StorageError:
                existing = None
            if existing == record:
                return hashlib.sha256(stages._canonical(record)+b'\n').hexdigest()
            if attempt == 1:
                raise


def write_measurement(path, row):
    """有界资源摘要以fsync及回读签收，完整科学审计仍在阶段结果中。"""
    fields = ('stage','date','wall_seconds','cpu_usage_seconds','cpu_user_seconds','cpu_system_seconds',
        'cpu_throttled_seconds','average_effective_cores','io_read_bytes','io_write_bytes',
        'io_read_operations','io_write_operations','memory_peak_bytes','memory_current_end_bytes',
        'swap_peak_bytes','completed_stocks','stocks_per_second','counts','eligible',
        'output_bytes_with_control_reserve','persistent_reread_passed','reused_stage_result','execution_revision')
    compact = {name:row[name] for name in fields if name in row}
    stock_fields = ('code','worker_wall_seconds','worker_process_peak_rss_bytes',
                    'episodes','candidates','matches','matching_sha256')
    compact['slowest_stocks'] = [{name:r[name] for name in stock_fields if name in r}
        for r in row.get('slowest_stocks', [])[:5]]
    durable_json(path, compact)
    return path.stat().st_size


def complete_bundle(core, staged, *, revision, core_path, core_sha256, staged_path, science, producer_revision=None):
    """保留已签收核心参数及其回放来源，绑定独立F40执行身份。"""
    dates = core['dates']
    validate_full_dates(dates)
    payload = {k: v for k, v in staged.items() if k != 'content_sha256'}
    if (staged.get('content_sha256') != hashlib.sha256(stages._canonical(payload)).hexdigest()
            or staged.get('business_revision') != (producer_revision or revision) or staged.get('dates') != dates
            or staged.get('selected_dates_sha256') != FULL_DATES_SHA256
            or [row['stage'] for row in staged.get('stages', [])] != list(STAGES)
            or len(staged.get('rounds', [])) != 1
            or staged['rounds'][0].get('round') != 1
            or staged['rounds'][0].get('theta40_L_output') != staged.get('theta40_L')):
        raise ValueError('F40 full-period stage identity or matching round differs')
    for row in staged['stages']:
        if set(row['daily_receipt_hashes']) != set(dates):
            raise ValueError('F40 daily stage coverage differs')
    if (core.get('schema_version') != 'open5m-structural-calibration-corrected-344-core-bundle-v1'
            or set(core['parameter_groups']) != set(CORE_GROUPS)
            or core.get('calibration_status') != 'complete'):
        raise ValueError('six-group frozen core is incomplete')
    result = deepcopy(core)
    p = staged['parameters']
    groups = result['parameter_groups']
    groups['f40_matching_gates'] = _group_result('f40_matching_gates',
        'positive_weighted_p99_p999_single_match_path_v2',
        dict(episode_wall_seconds=p['f40_episode_wall_seconds'], episode_event_gate=p['f40_episode_event_gap'],
             search_wall_seconds=p['f40_search_wall_seconds'], search_event_gate=p['f40_search_event_gap'],
             price_upper_ticks=p['f40_price_upper_ticks'], theta40_L=staged['theta40_L'], merge_rounds=1),
        dict(stages=staged['stages'], rounds=staged['rounds']))
    groups['f40_matching_gates']['stage_evidence'] = str(staged_path)
    groups['lambda40'] = _group_result('lambda40', 'candidate_episode_positive_weighted_p05_v1',
        dict(lambda40=p['lambda40']), dict(stages=[r for r in staged['stages'] if r['stage'] == 'cost']))
    result.update(schema_version='open5m-structural-calibration-corrected-344-bundle-v1',
        business_revision=revision, numerical_kernel_revision=staged['business_revision'],
        parameter_groups={n: groups[n] for n in CORRECTED344_GROUPS},
        active_parameter_groups=list(CORRECTED344_GROUPS),
        parameter_contracts={n: PARAMETER_CONTRACTS[n] for n in CORRECTED344_GROUPS},
        f40_staged_content_sha256=staged['content_sha256'], factor_bank_parameter_conformance=True,
        parameter_validation_scope='structural_support_and_stage_contracts',
        frozen_core_source=dict(path=str(core_path), sha256=core_sha256,
            business_revision=core['business_revision'], parameter_groups=list(CORE_GROUPS)),
        f40_execution_scientific_code=science)
    result['group_sources'] = {n: dict(source='corrected_replay_full_period_estimate',
        dates=list(dates), dates_sha256=FULL_DATES_SHA256) for n in CORRECTED344_GROUPS}
    return result


def verify_completed_stages(root, source, staged, progress_path):
    """只读回验已归约的完整阶段；不进入可能重新计算的日入口。"""
    import numpy as np
    from algobench.formal_structural_calibration import StructuralCalibrationParameters
    from algobench.formal_calibration_quantiles import WeightedSupportRun
    source_records = {}
    def source_record(day):
        path = source/'daily_supports'/('date='+day)/'f40_sources.json'
        if stages.file_sha256(path) != staged['source_manifest_sha256_by_date'][day]:
            raise ValueError('completed F40 source manifest differs: '+day)
        return day, stages._read_stage_record(path)
    with ThreadPoolExecutor(max_workers=4) as readers:
        source_records.update(readers.map(source_record, staged['dates']))
    tasks = [(row, day) for row in staged['stages'] for day in staged['dates']]
    def verify(task):
        row, day = task
        stage = row['stage']
        directory = root/'f40_stages'/stage/('date='+day)
        receipt = stages._read_stage_record(directory/'receipt.json')
        if hashlib.sha256(stages._canonical(receipt)).hexdigest() != row['daily_receipt_hashes'][day]:
            raise ValueError('completed F40 receipt differs: '+stage+'/'+day)
        fact_source = source_records[day]
        facts = {key:fact_source[key] for key in ('date','universe_hash','sources','no_evidence_codes')}
        if fact_source.get('data_source_gaps'): facts['data_source_gaps'] = fact_source['data_source_gaps']
        if fact_source.get('calibration_identity') is not None: facts['calibration_identity'] = fact_source['calibration_identity']
        identity = dict(schema_version=stages.STAGE_SCHEMA, stage=stage,
            facts_sha256=hashlib.sha256(stages._canonical(facts)).hexdigest(),
            parameters=stages.stage_parameters(stage, StructuralCalibrationParameters(**row['input_parameters'])))
        if receipt['identity_sha256'] != hashlib.sha256(stages._canonical(identity)).hexdigest():
            raise ValueError('completed F40 source or parameter binding differs')
        with stages._archive_reader(directory/'supports.npz') as handle, np.load(handle, allow_pickle=False) as arrays:
            supports = {name:WeightedSupportRun(arrays[name+'_values'],arrays[name+'_weights'],eligible)
                for name,eligible in receipt['eligible'].items()}
        verify_day_output(root, stage, day, supports, receipt)
        return stage, day
    with ThreadPoolExecutor(max_workers=4) as readers:
        for index, (stage, day) in enumerate(readers.map(verify, tasks), 1):
            if index % 16 == 0 or index == len(tasks):
                progress = dict(operation='completed_stage_persistent_readback', verified=index,
                    total=len(tasks),stage=stage,date=day,updated_unix=time.time())
                durable_json(progress_path, progress)
                print(json.dumps(progress),flush=True)
    return {row['stage']:len(row['daily_receipt_hashes']) for row in staged['stages']}


def completed_output_bound(control, old_identity, staged):
    """最后签收日的容量包含256MiB控制余量，覆盖参数发布峰值。"""
    execution = old_identity.get('completed_stage_reuse',{}).get('capacity_control_execution_id') if old_identity.get('completed_stage_reuse') else None
    path = control/(execution or old_identity['resource_control_execution_id'])/'daily_measurements/match_1'/ (staged['dates'][-1]+'.json')
    measurement = json.loads(path.read_text())
    if (measurement.get('date') != staged['dates'][-1] or measurement.get('stage') != 'match_1'
            or measurement.get('persistent_reread_passed') is not True
            or measurement.get('execution_revision') != staged['business_revision']):
        raise ValueError('completed F40 capacity receipt differs')
    return measurement['output_bytes_with_control_reserve']


def completed_numerical_identity(current, prior_bundle, old_identity):
    """完成阶段只消费签收事实；F40计算与归约代码保持原身份。"""
    prior = prior_bundle['f40_execution_scientific_code']
    if (prior['content_sha256'] != old_identity['f40_execution_scientific_code_sha256']
            or hashlib.sha256(stages._canonical({k:v for k,v in prior.items() if k!='content_sha256'})).hexdigest() != prior['content_sha256']
            or set(prior['files']) != set(current['files'])):
        raise ValueError('completed F40 numerical code identity differs')
    changed = {name for name in prior['files'] if prior['files'][name] != current['files'][name]}
    publication_or_intake = {'scripts/build_open5m_runtime_parameters.py',
        'scripts/build_open5m_selected_date_calibration_result.py',
        '因子/algobench/src/algobench/sse_public_adapter.py',
        '因子/algobench/src/algobench/sse_visible_input.py'}
    if changed - publication_or_intake:
        raise ValueError('completed F40 numerical files changed')
    return prior


def owned_entries(root, *, recursive=True, allowed_children=None):
    publication = ObjectPublication.for_path(root / '__inventory__.json')
    if publication is None or not publication.native_control_reads:
        if not root.is_dir():
            return {}
        if allowed_children is not None and any(p.is_dir() and p.name not in allowed_children for p in root.iterdir()):
            raise ValueError('F40 inventory contains an unknown child directory')
        paths = root.rglob('*') if recursive else root.iterdir()
        return {str(p): p.stat().st_size for p in paths if p.is_file()}
    reader = publication._native_reader()
    prefix = reader.key(root / '__inventory__.json').rsplit('/', 1)[0] + '/'
    result, seen, token = {}, set(), None
    while True:
        for attempt in range(2):
            try:
                kwargs = dict(token=token, limit=250)
                if not recursive:
                    kwargs['delimiter'] = '/'
                page = reader.objects.page(prefix, **kwargs)
                break
            except StorageError as exc:
                if exc.status != 0 or exc.code != 'TimeoutError' or attempt == 1:
                    raise
        if allowed_children is not None:
            allowed = {prefix+name+'/' for name in allowed_children}
            if any(child not in allowed for child in page['children']):
                raise ValueError('F40 inventory contains an unknown child directory')
        for row in page['rows']:
            if not row['key'].startswith(prefix):
                raise ValueError('F40 inventory escaped its owned prefix')
            result[row['key']] = row['bytes']
        if page['complete']:
            return result
        token = page['next_token']
        if not token or token in seen:
            raise ValueError('F40 inventory did not advance')
        seen.add(token)


def inventory_run(root, dates):
    """按签收日期并发盘点叶子，避免递归枚举全期深层目录。"""
    groups = ('f40_stages','f40_episode_cache','daily_measurements','f40_stage_timings','identity_history','cache_retirement')
    result = owned_entries(root, recursive=False, allowed_children=groups)
    leaves = [root/'f40_stages'/stage/('date='+day) for stage in STAGES for day in dates]
    leaves += [root/'f40_episode_cache'/('date='+day) for day in dates]
    leaves += [root/'f40_stage_timings', root/'identity_history', root/'cache_retirement']
    with ThreadPoolExecutor(max_workers=4) as readers:
        for index, entries in enumerate(readers.map(owned_entries, leaves), 1):
            result.update(entries)
            if index % 64 == 0:
                print(json.dumps(dict(inventoried_directories=index,total_directories=len(leaves))),flush=True)
        records = [root/'daily_measurements'/stage/(day+'.json') for stage in STAGES for day in dates]
        for entries in readers.map(known_file_entry, records):
            result.update(entries)
    return result


def known_file_entry(path):
    """按生产清单直接读取对象身份，资源记录不存在时不制造替代文件。"""
    publication = ObjectPublication.for_path(path)
    if publication is None or not publication.native_control_reads:
        return {str(path):path.stat().st_size} if path.is_file() else {}
    reader = publication._native_reader()
    key = reader.key(path)
    for attempt in range(2):
        try:
            return {key:reader.objects.head(key)['bytes']}
        except StorageError as exc:
            if exc.status == 404:
                return {}
            if exc.status != 0 or exc.code != 'TimeoutError' or attempt == 1:
                raise


def admitted_inventory(document, expected_sha256, *, root, core_sha256, prior_identity, science):
    """当前只读盘点凭证用于容量起点；日结果仍由原入口完整回读。"""
    if (hashlib.sha256(stages._canonical(document)).hexdigest() != expected_sha256
            or document.get('schema') != 'f40-known-output-inventory-admission-v1'
            or document.get('passed') is not True or document.get('guard_exit_code') != 0
            or document.get('root') != str(root) or document.get('core_sha256') != core_sha256
            or document.get('dates_sha256') != FULL_DATES_SHA256
            or document.get('prior_identity_sha256') != hashlib.sha256(stages._canonical(prior_identity)).hexdigest()
            or document.get('scientific_code_sha256') != science['content_sha256']
            or type(document.get('bytes')) is not int or document['bytes'] < 0):
        raise ValueError('F40 output inventory admission differs')
    return document['bytes']


def run(args):
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    if revision != args.expected_revision:
        raise ValueError('F40 checkout revision differs')
    control = args.control_root.expanduser().absolute()
    expected_control = Path.home()/'.local/state/sirui/f40-full-period-20261024'
    if (control != expected_control or any(p.is_symlink() for p in (control, *control.parents))):
        raise ValueError('F40 resource controls require a durable local directory')
    control.mkdir(parents=True, exist_ok=True)
    if hasattr(os, 'getuid') and control.stat().st_uid != os.getuid():
        raise ValueError('F40 resource control owner differs')
    control_bytes = sum(p.stat().st_size for p in control.rglob('*') if p.is_file())
    if control_bytes > args.max_control_bytes:
        raise ValueError('F40 durable control budget exceeded')
    execution_id = revision[:12]+'-'+str(time.monotonic_ns())
    source, root = args.source_root.resolve(strict=True), args.output_root.resolve()
    if root == source or root in source.parents or source in root.parents:
        raise ValueError('F40 output must be outside the immutable structural source')
    core_path = source / 'FROZEN_STRUCTURAL_CORE_BUNDLE.json'
    if stages.file_sha256(core_path) != args.core_sha256:
        raise ValueError('frozen core SHA-256 differs')
    core = json.loads(core_path.read_text())
    validate_replay_receipts(core)
    dates = core['dates']
    complete = json.loads((source / 'STRUCTURAL_COLLECTION_COMPLETE.json').read_text())
    manifest_path = source / 'daily_supports/manifest.json'
    manifest_sha = stages.file_sha256(manifest_path)
    if (complete.get('status') != 'complete' or complete.get('bundle_sha256') != args.core_sha256
            or complete.get('acceptance', {}).get('passed') is not True
            or manifest_sha != complete['acceptance']['manifest_sha256']
            or manifest_sha != core['daily_manifest_sha256']):
        raise ValueError('601-day structural collection binding differs')
    manifest = json.loads(manifest_path.read_text())
    rows = {r['date']: r for r in manifest['files']}
    if set(rows) != set(dates) or len(manifest['files']) != 601:
        raise ValueError('signed structural date coverage differs')
    def validate_source_receipt(day):
        path = source / 'daily_supports' / ('date=' + day) / 'receipt.json'
        if stages.file_sha256(path) != rows[day]['receipt_sha256']:
            raise ValueError('signed structural day receipt differs: ' + day)
        return str(path), rows[day]['receipt_sha256']
    with ThreadPoolExecutor(max_workers=16) as readers:
        immutable = dict(readers.map(validate_source_receipt, dates))
    immutable.update({str(p): stages.file_sha256(p) for p in (
        core_path, manifest_path, source/'STRUCTURAL_COLLECTION_COMPLETE.json', source/'PAUSED_BEFORE_F40.json')})
    parameters, kernel = load_calibration_kernels(args.kernel_bundle)
    if kernel['sha256'] != core['kernel_source']['sha256']:
        raise ValueError('frozen six-kernel source differs')
    root.mkdir(parents=True, exist_ok=True)
    science = scientific_code_identity()
    publication_science = science
    old_identity = stages._read_stage_record(root/'identity.json', optional=True)
    completed_sha = getattr(args, 'completed_stages_sha256', None)
    staged = None
    if completed_sha:
        staged = stages._read_stage_record(root/'f40_stages.json')
        producer_bundle = stages._read_stage_record(root/'calibration_bundle.json')
        science = completed_numerical_identity(publication_science,producer_bundle,old_identity)
        if (staged.get('content_sha256') != completed_sha or old_identity is None
                or staged['business_revision'] != (old_identity.get('completed_stage_reuse') or {}).get('producer_revision',old_identity['business_revision'])
                or staged['source_root'] != str(source)
                or old_identity['f40_execution_scientific_code_sha256'] != science['content_sha256']
                or old_identity['frozen_core_sha256'] != args.core_sha256):
            raise ValueError('completed F40 execution identity differs')
        complete_bundle(core, staged, revision=revision, producer_revision=staged['business_revision'],
            core_path=core_path,core_sha256=args.core_sha256,staged_path=root/'f40_stages.json',science=science)
        output_bytes = completed_output_bound(control, old_identity, staged)
    admission = None
    if args.inventory_admission is not None:
        admission = stages._read_stage_record(args.inventory_admission)
        output_bytes = admitted_inventory(admission, args.inventory_admission_sha256,
            root=root, core_sha256=args.core_sha256, prior_identity=old_identity, science=science)
    if old_identity is not None:
        prior_sha = hashlib.sha256(stages._canonical(old_identity)).hexdigest()
        publish_control(root/'identity_history'/(prior_sha+'.json'), old_identity)
    publish_control(root/'identity.json', dict(business_revision=revision,
        source_root=str(source), frozen_core_sha256=args.core_sha256, selected_dates_sha256=FULL_DATES_SHA256,
        python=sys.executable, workers=16, component_workers=1, day_concurrency=1,
        max_output_bytes=args.max_output_bytes, source_scientific_code_sha256=core['scientific_code']['content_sha256'],
        f40_execution_scientific_code_sha256=science['content_sha256'],
        parameter_publication_scientific_code_sha256=publication_science['content_sha256'],
        immutable_sha256s=immutable, scope='full_period_f40_and_parameter_publication',
        durable_resource_control_root=str(control), resource_control_execution_id=execution_id,
        max_control_bytes=args.max_control_bytes,
        completed_stage_reuse=dict(content_sha256=completed_sha, producer_revision=staged['business_revision'],
            capacity_control_execution_id=(old_identity.get('completed_stage_reuse') or {}).get('capacity_control_execution_id',old_identity['resource_control_execution_id'])) if staged else None))
    scope, original = scope_path(), stages._day_stage
    if admission is None and staged is None:
        output_bytes = sum(inventory_run(root, dates).values())
    if output_bytes+256*1024**2 > args.max_output_bytes:
        raise ValueError('F40 initial output budget exceeded')
    started, before = time.perf_counter(), _read_cgroup_resource_snapshot(scope)
    def observed(**kwargs):
        nonlocal control_bytes, output_bytes
        stage, day = kwargs['stage'], kwargs['day']
        prior_receipt = stages._read_stage_record(root/'f40_stages'/stage/('date='+day)/'receipt.json', optional=True)
        directory = root/'f40_stages'/stage/('date='+day)
        cache_directory = root/'f40_episode_cache'/('date='+day)
        before_bytes = cache_before_bytes = 0
        if prior_receipt is None:
            before_bytes = sum(sum(known_file_entry(directory/name).values())
                for name in ('supports.npz','stock_audit.jsonl','receipt.json'))
            if stage != 'episode':
                cache_before_bytes = sum(owned_entries(cache_directory).values())
        tick = _read_cgroup_resource_snapshot(scope)
        supports, receipt = original(**kwargs)
        slowest = verify_day_output(root, stage, day, supports, receipt)
        usage = _resource_usage_delta(tick, _read_cgroup_resource_snapshot(scope))
        reused = prior_receipt == receipt
        if not reused:
            output_bytes += sum(owned_entries(directory).values())-before_bytes
            if stage != 'episode':
                output_bytes += sum(owned_entries(cache_directory).values())-cache_before_bytes
        total = output_bytes + 256*1024**2
        row = dict(stage=stage, date=day, **usage, completed_stocks=receipt['completed_stocks'],
            stocks_per_second=receipt['completed_stocks']/max(usage['wall_seconds'], 1e-9),
            counts=receipt['counts'], eligible=receipt['eligible'], slowest_stocks=slowest,
            output_bytes_with_control_reserve=total, persistent_reread_passed=True,
            reused_stage_result=reused, execution_revision=revision)
        path = control/execution_id/'daily_measurements'/stage/(day+'.json')
        old_bytes = path.stat().st_size if path.exists() else 0
        if control_bytes-old_bytes+16*1024 > args.max_control_bytes:
            raise ValueError('F40 durable control budget would be exceeded')
        control_bytes += write_measurement(path, row)-old_bytes
        print(json.dumps({k: row[k] for k in ('stage','date','wall_seconds','average_effective_cores','reused_stage_result',
            'memory_current_end_bytes','output_bytes_with_control_reserve')}, sort_keys=True), flush=True)
        if total > args.max_output_bytes:
            raise ValueError('F40 full-period output budget exceeded')
        return supports, receipt
    original_publisher = stages._publish_stage_record
    def bounded_publish(path, record):
        return publish_control(path, record, publisher=original_publisher)
    if staged is not None:
        verify_completed_stages(root, source, staged, args.progress_path)
    else:
        with patch.object(stages, '_day_stage', observed), patch.object(stages, '_publish_stage_record', bounded_publish):
            staged = stages.calibrate_f40_stages(output_root=root, source_root=source,
                source_revision=core['business_revision'], dates=dates, revision=revision,
                dates_sha256=FULL_DATES_SHA256, workers=16, day_concurrency=1, component_workers=1,
                progress_path=args.progress_path, initial_parameters=parameters)
    for path, expected in immutable.items():
        if stages.file_sha256(Path(path)) != expected:
            raise ValueError('immutable structural source changed: '+path)
    bundle = complete_bundle(core, staged, revision=revision, core_path=core_path,
        core_sha256=args.core_sha256, staged_path=root/'f40_stages.json', science=science,
        producer_revision=staged['business_revision'] if completed_sha else None)
    corrected344_structural_binding(bundle)
    bundle['parameter_publication_scientific_code'] = publication_science
    if any(bundle['parameter_groups'][n] != core['parameter_groups'][n] for n in CORE_GROUPS):
        raise ValueError('frozen core parameter group changed')
    prior_bundle = stages._read_stage_record(root/'calibration_bundle.json',optional=True)
    if prior_bundle is not None and prior_bundle != bundle:
        publish_control(root/'identity_history'/(hashlib.sha256(stages._canonical(prior_bundle)).hexdigest()+'-calibration-bundle.json'),prior_bundle)
    publish_control(root/'calibration_bundle.json', bundle)
    from build_open5m_runtime_parameters import main as publish_runtime
    runtime = root/'runtime_parameters.json'
    if stages._read_stage_record(runtime, optional=True) is None:
        publish_runtime(['--kernel-bundle', str(args.kernel_bundle), '--structural-root', str(root), '--output', str(runtime)])
    from algobench.formal_runtime_v2 import validate_runtime_document
    runtime_document = stages._read_stage_record(runtime)
    validate_runtime_document(runtime_document)
    if runtime_document['source_files']['structural']['sha256'] != stages.file_sha256(root/'calibration_bundle.json'):
        raise ValueError('runtime structural source differs from the published bundle')
    usage = _resource_usage_delta(before, _read_cgroup_resource_snapshot(scope))
    total = sum(inventory_run(root, dates).values())
    if total > args.max_output_bytes:
        raise ValueError('final F40 output budget exceeded')
    acceptance = dict(passed=True, dates_completed=601, manifest_sha256=manifest_sha,
        frozen_core_groups_preserved_exactly=True, immutable_sources_unchanged=True,
        all_daily_stages_persistent_reread=True, exact_active_parameter_groups=True,
        bundle_logical_sha256=hashlib.sha256(stages._canonical(bundle)).hexdigest())
    publish_control(root/'resource_control_authority.json', dict(path=str(control), bytes=control_bytes,
        max_bytes=args.max_control_bytes, retention='durable until the resource summary is published and verified',
        records={str(p.relative_to(control)):stages.file_sha256(p) for p in sorted(control.rglob('*.json'))}))
    publish_control(root/'business_correctness.json', acceptance)
    publish_control(root/'determinism_check.json', dict(passed=True,
        frozen_core_groups_preserved_exactly=True, matching_rounds=1,
        verification_scope='existing exact kernels and complete persistent daily readback'))
    publish_control(root/'run_summary.json', dict(status='complete', business_exit_code=0,
        business_revision=revision, staged_calculation_revision=staged['business_revision'],
        completed_stages_reused=bool(completed_sha), calibration_scope='full_period_601_dates', completed_date_count=601,
        selected_dates_sha256=FULL_DATES_SHA256, immutable_source_root=str(source),
        stock_days=complete['acceptance']['stock_days'], evidence_stock_days=complete['acceptance']['evidence_stock_days'],
        no_evidence_stock_days=complete['acceptance']['no_evidence_stock_days'],
        data_source_gap_stock_days=core.get('data_source_gap_stock_days', 0),
        cutoff_truncated_blocks=core.get('cutoff_truncated_blocks', 0),
        cutoff_unpublished_quantity=core.get('cutoff_unpublished_quantity', 0),
        business_command_wall_seconds=time.perf_counter()-started, resources=usage,
        persistent_output_bytes=total, frozen_core_parameter_groups=list(CORE_GROUPS)))
    print(json.dumps(dict(status='complete', date_count=601, runtime=str(runtime), output_bytes=total)), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--core-sha256', required=True)
    parser.add_argument('--kernel-bundle', type=Path, required=True)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--output-root', type=Path, required=True)
    parser.add_argument('--progress-path', type=Path, required=True)
    parser.add_argument('--max-output-bytes', type=int, default=140*1024**3)
    parser.add_argument('--control-root', type=Path,
        default=Path.home()/'.local/state/sirui/f40-full-period-20261024')
    parser.add_argument('--max-control-bytes', type=int, default=50*1024**2)
    parser.add_argument('--inventory-admission', type=Path)
    parser.add_argument('--inventory-admission-sha256')
    parser.add_argument('--completed-stages-sha256')
    args = parser.parse_args()
    if args.max_output_bytes <= 256*1024**2 or args.max_control_bytes < 16*1024:
        parser.error('output and durable control budgets must cover their reserves')
    if bool(args.inventory_admission) != bool(args.inventory_admission_sha256):
        parser.error('inventory admission requires its canonical SHA-256')
    if args.completed_stages_sha256 and args.inventory_admission:
        parser.error('completed-stage finalization uses its signed final-day capacity receipt')
    run(args)


if __name__ == '__main__':
    main()
