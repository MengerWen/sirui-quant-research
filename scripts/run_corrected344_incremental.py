"""以独立日期批次复用冻结344列生产、有界共享工作池和原生验收。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import datetime
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys

ENTRY = 'scripts/run_corrected344_incremental.py'


def requested_dates(inputs, selected=None, qualification=None):
    from algobench.formal_factor_production_scope import checked_dates
    from algobench.formal_model328_manifest import content_hash
    dates=checked_dates(inputs['dates'] if selected is None else selected)
    if not set(dates)<=set(inputs['dates']):
        raise ValueError('请求日期超出已验收输入范围')
    if qualification is not None and qualification.get('requested_dates_sha256')!=content_hash(dates):
        raise ValueError('增量批量的请求范围与首日资格不一致')
    return dates


def phase_dates(inputs, phase, qualification=None, *, parent_sha, inputs_sha,
                runtime_sha256=None, parent_last=None, execution_revision=None, execution_compatibility_sha256=None):
    from algobench.formal_factor_production_scope import checked_dates
    runtime_sha256=runtime_sha256 or inputs['identity']['runtime_sha256']
    parent_last=parent_last or inputs['identity'].get('parent_last_date')
    if parent_last is None:
        raise ValueError('增量分区必须指定已验收父范围的最后日期')
    dates = inputs['dates']
    if (not dates or dates != sorted(set(dates)) or dates[0] <= parent_last
            or inputs['status'] != 'accepted' or inputs['parameter_estimation_calls'] != 0
            or inputs['identity']['runtime_sha256'] != runtime_sha256):
        raise ValueError('incremental dates require accepted frozen reference inputs')
    checked_dates(dates)
    if phase == 'qualification':
        if qualification is not None:
            raise ValueError('qualification requires its independent first date')
        return dates[:1]
    if (phase != 'bulk' or len(dates) < 2 or qualification is None
            or qualification.get('schema_version') != 'corrected344-incremental-bank-acceptance-v1'
            or qualification.get('status') != 'accepted' or qualification.get('phase') != 'qualification'
            or qualification.get('canonical_dates') != dates[:1]
            or qualification.get('parent_acceptance_sha256') != parent_sha
            or qualification.get('inputs_complete_sha256') != inputs_sha
            or qualification.get('runtime_sha256') != runtime_sha256
            or qualification.get('columns') != 344
            or qualification.get('all_sources_and_merged_native_verified') is not True
            or qualification.get('monthly_scientific_audits_passed') is not True
            or qualification.get('guard_accepted') is not True
            or qualification.get('controller_exit', {}).get('exit_codes') != [0]):
        raise ValueError('bulk requires the fully accepted first incremental date')
    if ((execution_revision is not None and qualification.get('execution_revision')!=execution_revision)
            or (execution_compatibility_sha256 is not None
                and qualification.get('execution_compatibility_sha256')!=execution_compatibility_sha256)):
        raise ValueError('增量批量必须沿用首日已验收的实际执行版本与兼容凭证')
    return dates[1:]


def reference_config_only(parent, current, output_root):
    expected = json.loads(json.dumps(parent))
    expected['paths']['output_root'] = str(output_root)
    if current != expected:
        raise ValueError('incremental reference config may change only its output root')


def combined_capacity(original, *, external_retained, total, retained_floor=0,
                      daily_floor=0, completed_floor=0):
    """原601日、输入和已验收单日共同占用原60GB成果包络。"""
    if (type(total) is not int or total <= 0 or external_retained < 0
            or not 0 <= daily_floor <= retained_floor or not 0 <= completed_floor <= total
            or completed_floor == 0 and daily_floor != 0):
        raise ValueError('incremental retained coverage differs')

    def capacity(account, **kwargs):
        own = max(retained_floor, kwargs['retained'])
        kwargs.update(retained=external_retained + own,
            daily_bytes=max(daily_floor, kwargs.get('daily_bytes', 0)),
            completed=max(completed_floor, kwargs.get('completed', 0)), total=total,
            reserve_full_run=False, reserve_remaining=True)
        result = original(account, **kwargs)
        result.update(external_retained_bytes=external_retained, current_bank_retained_bytes=own,
                      retained_coverage_floor_dates=completed_floor)
        return result
    return capacity


def production_arguments(command, root, task_name, phase, *, resume=False):
    marker = str(root / 'scripts/run_corrected344_factor_production.py')
    values = command[command.index(marker) + 1:]
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('action', choices=('run',))
    paths = ('input-preflight', 'accepted-preflight', 'state-root', 'resource-config', 'output-root',
             'scratch-root', 'hot-root', 'account-baseline', 'complete-process-sample',
             'selected-execution-compatibility', 'object-publication-mount')
    for name in paths:
        parser.add_argument('--' + name, type=Path, required=True)
    for name in ('expected-revision', 'attempt', 'expected-sample-sha256', 'object-publication-prefix'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--method', choices=('v3',), required=True)
    parser.add_argument('--overlap-days', type=int, required=True)
    parser.add_argument('--resume-existing', action='store_true')
    args = parser.parse_args(values)
    if not re.fullmatch(r'corrected344-v3-production-\d{8}T\d{6}Z', task_name):
        raise ValueError('incremental production requires an approved UTC namespace')
    datetime.datetime.strptime(task_name[-16:], '%Y%m%dT%H%M%SZ')
    args.state_root = Path('/home/wangly/.local/state/sirui') / task_name
    args.hot_root = Path('/tmp/wangly-' + task_name)
    args.scratch_root = args.hot_root / 'scratch'
    args.output_root = Path('/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank') / task_name / 'factor-bank'
    args.input_preflight = args.state_root / 'input-preflight.json'
    args.overlap_days, args.attempt, args.resume_existing = 1, 'incremental-' + phase + '-r01', resume
    return args


def load_helper(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def execution_resources(args, path=None):
    """资源配置随完整样本和实际预检绑定，工作池寿命另有硬边界。"""
    from algobench.formal_model328_sources import resource_settings
    if path is not None:
        args.resource_config = path
    resources = json.loads(args.resource_config.read_text(encoding='utf-8'))
    resource_settings(resources)
    maximum = resources.get('bounded_day_overlap', 1)
    lifetime = resources.get('bounded_pool_days', 1)
    if (type(maximum) is not int or maximum not in (1, 2)
            or type(lifetime) is not int or not maximum <= lifetime <= 8):
        raise ValueError('有界工作池要求一至两日在途，且批次最多八日')
    args.overlap_days = maximum
    return resources, maximum, lifetime


@contextmanager
def capacity_override(production, replacement):
    original = production.capacity
    production.capacity = replacement
    try:
        yield
    finally:
        production.capacity = original


def run(options):
    root = options.source_root.resolve()
    def git(*args):
        return subprocess.check_output(['git', '-C', str(root), *args])
    if (git('rev-parse', 'HEAD').decode().strip() != options.expected_revision
            or git('branch', '--show-current').decode().strip() != 'main'
            or git('status', '--porcelain=v1', '--untracked-files=all')):
        raise ValueError('incremental production requires the clean frozen mathematical checkout')
    published = {}
    for path, revision, relative in (
        (Path(__file__), options.controller_revision, ENTRY),
        (options.bounded_helper, options.bounded_helper_revision, 'scripts/resume_corrected344_bounded.py'),
        (options.compute_helper, options.compute_helper_revision, 'scripts/recover_corrected344_source_day.py')):
        blob = git('show', revision + ':' + relative)
        if path.read_bytes() != blob:
            raise ValueError('incremental control source differs from its published Git blob')
        published[relative] = dict(revision=revision, sha256=hashlib.sha256(blob).hexdigest())
    for relative in ('scripts', '因子/algobench/src', 'lv2_snapshot_workspace/src'):
        sys.path.insert(0, str(root / relative))
    import run_corrected344_factor_production as production
    import algobench.formal_factor_day_pipeline as pipeline
    from algobench.config import load_config
    from algobench.durable_control import durable_json
    from algobench.formal_model328_manifest import content_hash
    from algobench.formal_factor_resources import observe_scope_resources
    from algobench.formal_raw_bank_startup import file_identity, object_publication_settings, python_runtime_identity
    from algobench.formal_reference import load_formal_universe, load_formal_dates
    from algobench.formal_quote_tick_cache import validate_szse_quote_reference_inputs
    from cleanup_wangly_s3 import Objects
    from benchmark_corrected344_factors import verify_preflight_files
    from algobench.formal_factor_production_scope import production_scope, checked_dates
    from algobench.formal_factor_runtime import validate_runtime_acceptance

    def checked_json(path, expected):
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError('incremental acceptance bytes differ: ' + str(path))
        return json.loads(raw)
    parent = checked_json(options.parent_acceptance, options.parent_acceptance_sha256)
    parent_dates=checked_dates(parent['canonical_dates'])
    runtime_sha=parent['runtime_sha256']
    if (not re.fullmatch(r'[0-9a-f]{64}',runtime_sha)
            or parent['progress']['status'] != 'complete' or parent['controller_exit']['exit_codes'] != [0]
            or parent['scope_absent_after_normal_exit'] is not True):
        raise ValueError('incremental production requires a fully accepted frozen parent')
    seed = json.loads(options.parent_preflight.read_text())
    if (seed['revision'] != parent['mathematical_revision']
            or seed['content_sha256'] != content_hash({k:v for k,v in seed.items() if k != 'content_sha256'})):
        raise ValueError('incremental parent preflight differs')
    verify_preflight_files(seed)
    production.current_inputs(seed)
    if hashlib.sha256(Path(seed['fixed_inputs']['runtime']['path']).read_bytes()).hexdigest()!=runtime_sha:
        raise ValueError('增量父批次冻结参数身份不一致')
    runtime_request=json.loads(options.runtime_request.read_text(encoding='utf-8'))
    runtime_acceptance=json.loads(options.runtime_acceptance.read_text(encoding='utf-8'))
    validate_runtime_acceptance(runtime_acceptance,runtime_request,
        required_modules=('numpy','pandas','pyarrow','numba','llvmlite','scipy','psutil','yaml','rqdatac.services.basic'))
    seed={**seed,'incremental_parent_revision':parent['mathematical_revision'],
        'incremental_parent_selection':seed['selected_version'],
        'incremental_execution_compatibility':file_identity(options.execution_compatibility)}
    launch = json.loads(options.parent_launch.read_text())
    args = production_arguments(launch['frozen_production_command'], root, options.task_name,
                                options.phase, resume=options.resume)
    args.expected_revision=options.expected_revision
    resources, overlap_days, pool_days = execution_resources(args,getattr(options,'resource_config',None))
    selection=production.current_selection(args,seed)
    publisher, objects = object_publication_settings(args), Objects(timeout=20)
    inputs, digest = publisher.read_json(options.inputs_complete, with_sha256=True)
    if (digest != options.inputs_complete_sha256
            or inputs['identity']['parent_acceptance']['file_sha256'] != options.parent_acceptance_sha256
            or inputs['identity']['mathematical_revision'] != parent['mathematical_revision']
            or inputs['identity']['runtime_sha256'] != runtime_sha
            or inputs['identity']['dates'] != inputs['dates']):
        raise ValueError('incremental inputs belong to a different accepted parent')
    input_root = options.inputs_complete.parent
    reference_probes={row['file']['path']:row['file']['file_sha256'] for row in runtime_acceptance['parquet_probes']}
    if not any(str(Path(item['path'])) in reference_probes
            and reference_probes[str(Path(item['path']))]==item['sha256']
            and input_root/'reference-output' in Path(item['path']).parents
            for item in inputs['artifacts']):
        raise ValueError('业务环境必须实际读取本轮已签收L1参考Parquet')
    if input_root == args.output_root or parent['progress']['output_root'] == str(args.output_root):
        raise ValueError('incremental factor banks require independent result namespaces')
    paths, input_bytes = set(), 0
    for artifact in inputs['artifacts']:
        path = Path(artifact['path'])
        if path in paths or input_root not in path.parents:
            raise ValueError('incremental input artifact namespace or multiplicity differs')
        if publisher.readback_sha256(path) != artifact['sha256']:
            raise ValueError('incremental reference artifact bytes changed')
        size = objects.head(path.relative_to('/home/wangly/hdd-store').as_posix())['bytes']
        if size != artifact['bytes']:
            raise ValueError('incremental reference artifact size changed')
        paths.add(path); input_bytes += size
    input_bytes += objects.head(options.inputs_complete.relative_to('/home/wangly/hdd-store').as_posix())['bytes']
    qualification = None
    if options.qualification_acceptance is not None:
        qualification = checked_json(options.qualification_acceptance, options.qualification_acceptance_sha256)
    requested=requested_dates(inputs,json.loads(options.dates_file.read_text()) if options.dates_file else None,qualification)
    dates = phase_dates(dict(inputs,dates=requested), options.phase, qualification,
        parent_sha=options.parent_acceptance_sha256, inputs_sha=digest,
        runtime_sha256=runtime_sha,parent_last=parent_dates[-1],execution_revision=options.expected_revision,
        execution_compatibility_sha256=seed['incremental_execution_compatibility']['file_sha256'])
    retained_results={parent['progress']['output_root']:parent['progress']['retained_bytes']}
    retained_inputs={(str(options.inputs_complete),digest):input_bytes}
    collection_ref=None
    if options.result_collection:
        from build_factor_result_collection import load_collection
        collection=load_collection(options.result_collection,hot_root=args.hot_root/'collection-readback')
        expected_science=dict(exchange='XSHE',runtime_content_sha256=seed['runtime_content_sha256'],
            feature_manifest_sha256=seed['feature_manifest_sha256'],replay_parameter_binding=seed['replay_parameter_binding'])
        if collection.science!=expected_science:
            raise ValueError('已验收结果集合与本轮冻结科学身份不一致')
        if set(dates)&set(collection.dates) and not options.resume:
            raise ValueError('请求包含已签收日期；请指定缺口日期或续跑原批次')
        known_results,known_inputs=collection.retained_components()
        for key,size in known_results.items():retained_results[key]=max(retained_results.get(key,0),size)
        for key,size in known_inputs.items():
            if key in retained_inputs and retained_inputs[key]!=size:raise ValueError('本轮输入留存量与原集合不一致')
            retained_inputs[key]=size
        collection_ref=file_identity(options.result_collection)
    if qualification is not None:
        progress, progress_sha = publisher.read_json(Path(qualification['output_root']) / 'production_progress.json', with_sha256=True)
        if (progress_sha != qualification['native_progress_sha256'] or progress['status'] != 'complete'
                or progress['accepted_dates'] != requested[:1]
                or progress['retained_bytes'] != qualification['retained_bytes']):
            raise ValueError('accepted incremental first-day bank changed')
        root=qualification['output_root']
        retained_results[root]=max(retained_results.get(root,0),progress['retained_bytes'])
    retained_results.pop(str(args.output_root),None)
    external=sum(retained_results.values())+sum(retained_inputs.values())
    cfg = load_config(inputs['config']['path'])
    reference_config_only(load_config(seed['config']['path']).raw, cfg.raw, input_root / 'reference-output')
    if load_formal_dates(cfg, start_date=inputs['dates'][0], end_date=inputs['dates'][-1]) != inputs['dates']:
        raise ValueError('incremental formal calendar changed')
    universe = load_formal_universe(cfg, dates)
    coverage = {row['date']:row for row in inputs['coverage']}
    keys = {}
    for day in dates:
        codes = sorted(universe.loc[universe.date.astype(str).eq(day), 'code'].astype(str))
        if len(codes) != len(set(codes)) or len(codes) != coverage[day]['stock_days']:
            raise ValueError('incremental production canonical stock coverage differs')
        keys[day] = content_hash(codes)
        if keys[day] != coverage[day]['stock_keys_sha256']:
            raise ValueError('incremental production canonical stock hash differs')
    quote = validate_szse_quote_reference_inputs(input_root / 'quotes', canonical_dates=inputs['dates'], object_publication=publisher)
    if quote != inputs['quote_input_identity']:
        raise ValueError('incremental quote proof changed')
    frozen=json.loads(Path(seed['fixed_inputs']['runtime']['path']).read_text())
    scope=production_scope(dates,[coverage[day] for day in dates],exchange='XSHE',runtime_sha256=runtime_sha,
        calibration_dates=frozen['kernel_calibration']['dates'],inputs_sha256=digest)
    scope_path=args.state_root/'production-scope.json'
    if scope_path.exists():
        if not options.resume or json.loads(scope_path.read_text())!=scope:
            raise ValueError('增量生产范围已存在或改变')
    else:
        if options.resume:
            raise ValueError('增量恢复缺少原生产范围')
        durable_json(scope_path,scope)
    floor = dict(retained_floor=0, daily_floor=0, completed_floor=0)
    if options.resume:
        previous = publisher.read_json(args.output_root / 'production_progress.json')
        accepted = previous['accepted_dates']
        if (previous['revision'] != options.expected_revision or previous['output_root'] != str(args.output_root)
                or accepted != dates[:len(accepted)] or previous['total_dates'] != len(dates)):
            raise ValueError('incremental resume retained prefix differs')
        floor = dict(retained_floor=previous['retained_bytes'], completed_floor=len(accepted),
                     daily_floor=previous['retained_bytes'] - previous.get('global_inventory', {}).get('bytes', 0))
    else:
        production.require_empty_bank(objects, args.output_root)
    capacity = combined_capacity(production.capacity, external_retained=external, total=len(dates), **floor)
    account = objects.account()
    baseline, baseline_evidence = production.admission_baseline(args, account)
    budget = capacity(account, baseline=baseline, retained=0)
    budget.update(baseline_bytes=baseline, baseline_evidence=baseline_evidence)
    preflight = {k:v for k,v in seed.items() if k not in ('content_sha256', 'selected_date', 'selected_workload',
        'selection_sha256', 'collection_manifest', 'quote_validation_hash')}
    preflight.update(schema_version='corrected-344-production-preflight-v1', revision=options.expected_revision,
        dates=dates, canonical_dates=dates, stock_keys_sha256=keys, config=file_identity(Path(inputs['config']['path'])),
        l1_manifest=file_identity(Path(inputs['l1_manifest']['path'])), quote_tick_validation_root=str(input_root / 'quotes'),
        python_runtime=runtime_acceptance,business_runtime_request=runtime_request,
        production_scope=file_identity(scope_path), held_source_gap_dates={}, registered_source_gap_dates={},
        production_method='v3', overlap_days=overlap_days, resource_config=file_identity(args.resource_config),
        selected_version=selection,
        storage_admission=budget, local_storage_admission=production.local_storage_checkpoint(args),
        incremental_parent_acceptance=file_identity(options.parent_acceptance),
        incremental_inputs_complete=dict(path=str(options.inputs_complete), sha256=digest),
        incremental_requested_dates=requested,incremental_input_retained_bytes=input_bytes,
        incremental_result_collection=collection_ref,
        incremental_phase=options.phase, incremental_control_sources=published,
        incremental_qualification=file_identity(options.qualification_acceptance) if qualification is not None else None)
    preflight['content_sha256'] = content_hash(preflight)
    args.state_root.mkdir(parents=True, exist_ok=True)
    if args.input_preflight.exists():
        saved = json.loads(args.input_preflight.read_text())
        if not options.resume or any(saved[k] != preflight[k] for k in ('dates','config','l1_manifest',
                'incremental_inputs_complete','incremental_phase','incremental_parent_acceptance','incremental_control_sources',
                'incremental_requested_dates','incremental_input_retained_bytes','incremental_result_collection',
                'incremental_qualification',
                'production_scope','python_runtime','business_runtime_request','incremental_execution_compatibility')):
            raise ValueError('incremental production preflight already exists or differs')
    else:
        if options.resume:
            raise ValueError('incremental resume requires its original preflight')
        durable_json(args.input_preflight, preflight)
    bounded = load_helper(options.bounded_helper, 'incremental_bounded_collection')
    compute = load_helper(options.compute_helper, 'incremental_bounded_compute')
    journal_path = args.state_root / ('incremental-journal-' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ') + '.jsonl')
    with journal_path.open('x', encoding='utf-8') as journal:
        def record(**value):
            journal.write(json.dumps(dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(), **value)) + '\n')
            journal.flush()
        def observe(event, day):
            value = observe_scope_resources()
            scope = Path(value['scope'])
            stats = dict(row.split() for row in (scope / 'memory.stat').read_text().splitlines())
            value.update(memory_current_bytes=int((scope / 'memory.current').read_text()),
                         memory_stat={key:int(stats[key]) for key in ('anon','file','shmem','slab')})
            record(event=event, date=day, resources=value)
        record(event='incremental_execution', phase=options.phase, canonical_dates=dates,
            mathematical_revision=options.expected_revision, published_sources=published,
            parent_acceptance_sha256=options.parent_acceptance_sha256, inputs_complete_sha256=digest,
            external_retained_bytes=external, input_retained_bytes=input_bytes, parameter_estimation_calls=0,
            source_memory_budget_bytes=80*1024**3, additional_admission_bytes=40*1024**3,
            actual_in_flight_dates=min(overlap_days,len(dates)), pool_lifetime_dates=pool_days, storage=budget)
        try:
            with capacity_override(production, capacity), bounded.bounded_day_collection(
                    pipeline, compute.bounded_recovery_compute, observe, max_days=overlap_days, pool_days=pool_days):
                result = production.run(args)
            if hashlib.sha256(Path(seed['fixed_inputs']['runtime']['path']).read_bytes()).hexdigest() != runtime_sha:
                raise ValueError('frozen parameter bytes changed during incremental execution')
            record(event='exit', exit_code=result)
            return result
        except BaseException as error:
            record(event='failed', error_type=type(error).__name__, error=str(error))
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source-root','bounded-helper','compute-helper','parent-acceptance','parent-preflight',
                  'parent-launch','inputs-complete','runtime-request','runtime-acceptance','execution-compatibility'):
        parser.add_argument('--' + name, type=Path, required=True)
    for name in ('controller-revision','bounded-helper-revision','compute-helper-revision','expected-revision',
                 'parent-acceptance-sha256','inputs-complete-sha256','task-name'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--phase', choices=('qualification','bulk'), required=True)
    parser.add_argument('--qualification-acceptance', type=Path)
    parser.add_argument('--qualification-acceptance-sha256')
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--dates-file',type=Path,help='已验收输入范围内本轮实际请求的ISO日期JSON列表')
    parser.add_argument('--result-collection',type=Path,help='核对既有日期与累计留存量的已验收结果集合')
    parser.add_argument('--resource-config',type=Path,help='已通过完整样本兼容验收的执行资源配置')
    return run(parser.parse_args())


if __name__ == '__main__':
    raise SystemExit(main())
