"""Prepare and run a bounded 2–3 day production matrix after matched T1 and Z3-D acceptance."""
from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import asdict
from contextlib import ExitStack
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
for directory in ('因子/algobench/src', 'lv2_snapshot_workspace/src', 'scripts'):
    sys.path.insert(0, str(ROOT/directory))

VARIANTS = ((1, False), (1, True), (2, False), (2, True))
RETAINED_BYTES = 4*1024**3


def capacity_reference(matrix):
    path = Path(matrix['account_capacity_evidence'])
    if path.stat().st_size > 1024**2:
        raise ValueError('matrix account evidence exceeds one MiB')
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != matrix['expected_capacity_sha256']:
        raise ValueError('matrix account evidence changed')
    document = json.loads(raw)
    if not isinstance(document, dict):
        raise ValueError('matrix account evidence must be an existing budget document')
    storage = document.get('storage') or {}
    if not isinstance(storage, dict):
        raise ValueError('matrix account storage evidence must be an object')
    candidates = (document, document.get('budget', {}), storage, storage.get('budget', {}))
    budget = next((value for value in candidates if isinstance(value, dict)
        and 'conservative_bytes' in value and 'quota_bytes' in value), None)
    if (document.get('passed') is False or budget is None
            or type(budget['conservative_bytes']) is not int or type(budget['quota_bytes']) is not int
            or not 0 < budget['conservative_bytes'] < budget['quota_bytes']
            or type(budget.get('planned_peak_bytes', 0)) is not int
            or budget.get('planned_peak_bytes', budget['conservative_bytes']) > budget['quota_bytes']):
        raise ValueError('matrix requires an accepted existing conservative account budget')
    return dict(path=str(path), sha256=matrix['expected_capacity_sha256'],
        conservative_bytes=budget['conservative_bytes'], quota_bytes=budget['quota_bytes'],
        recorded_time=document.get('time', budget.get('time')))


def matrix_capacity_budget(account, retained, reference):
    from run_corrected344_factor_production import TEMPORARY_BUDGET, RESERVE
    quota = account['details']['quota']['quota']
    if reference['quota_bytes'] != quota or not 0 <= retained <= RETAINED_BYTES:
        raise ValueError('matrix account quota or retained envelope differs')
    used = max(account['size'], reference['conservative_bytes']+retained)
    planned = used+RETAINED_BYTES-retained+TEMPORARY_BUDGET+RESERVE
    if planned > quota:
        raise ValueError('matrix retained/account budget exceeded')
    return dict(account_bytes=account['size'], conservative_bytes=used,
        planned_peak_bytes=planned, quota_bytes=quota, account_capacity_reference=reference,
        pending_peak_bytes=TEMPORARY_BUDGET, reserve_bytes=RESERVE)


def guarded_command(*, name, manifest, log, settings, body):
    return [sys.executable, str(ROOT/'scripts/run_guarded.py'), '--name', name,
        '--memory-max', '100G', '--memory-swap-max', '0', '--cpu-quota', '1600%',
        '--lock-name', 'heavy_task', '--trading-window', 'freeze', '--manifest-pointer', '--manifest-out', str(manifest),
        '--watchdog-cpu-progress', '--watchdog-timeout', str(settings.get('watchdog_idle_seconds', 600)),
        '--watchdog-check-interval', str(settings.get('watchdog_check_seconds', 30)),
        '--log', str(log), '--', *body]


def selected_dates(calendar, dates):
    if len(dates) not in (2, 3) or len(set(dates)) != len(dates):
        raise ValueError('matrix requires two or three distinct consecutive trading dates')
    try:
        start = calendar.index(dates[0])
    except ValueError:
        raise ValueError('matrix dates are outside the frozen calendar') from None
    if calendar[start:start+len(dates)] != dates:
        raise ValueError('matrix dates must follow the frozen trading calendar without a gap')
    return dates


def execution_variants(resources):
    from algobench.formal_pair_shard_execution import PairShardExecution
    from algobench.formal_model328_sources import resource_settings
    rows = []
    for overlap, enabled in VARIANTS:
        config = deepcopy(resources)
        config['production_pair_sharding'] = dict(PairShardExecution().metadata(),
            **config.get('production_pair_sharding', {}))
        config['production_pair_sharding']['enabled'] = enabled
        resource_settings(config)
        rows.append(dict(name=f'days{overlap}-shards{int(enabled)}', overlap_days=overlap,
            resources=config))
    return rows


def storage_checkpoint(matrix):
    from cleanup_wangly_s3 import Objects
    from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
    from _storage_reads import storage_read
    from _open5m_t1_storage import local_bytes, T1RetainedInventory
    output, control, hot = (Path(matrix[name]) for name in ('output_root', 'state_root', 'hot_root'))
    if (Path.home() != Path('/home/wangly') or output.parent != Path.home()/'hdd-store/outputs/sirui'
            or not re.fullmatch(r'pair-shard-matrix-\d{8}(?:-[a-z0-9]+)?', output.name)
            or control != Path.home()/'.local/state/sirui'/output.name
            or hot != Path('/tmp')/('wangly-'+output.name)):
        raise ValueError('matrix roots must stay in their owned wangly task namespace')
    quota = subprocess.check_output(['quota', '-w'], text=True, stderr=subprocess.PIPE)
    row = next((line.split() for line in quota.splitlines() if re.match(r'\s*/dev/', line)), None)
    if row is None:
        raise ValueError('matrix system-disk quota is unavailable')
    free = (int(row[3])-int(row[1]))*1024
    control_size, hot_size = local_bytes(control), local_bytes(hot)
    if free < SYSTEM_FREE_RESERVE_BYTES or control_size > 64*1024**2 or hot_size > 8*1024**3:
        raise ValueError('matrix system/control/hot budget exceeded')
    objects = Objects(timeout=20)
    prefix = output.relative_to(Path.home()/'hdd-store').as_posix()+'/'
    inventory = T1RetainedInventory(objects, prefix, prefix)
    inventory.refresh()
    retained = sum(inventory.sizes.values())
    account = storage_read(objects.account)
    budget = matrix_capacity_budget(account, retained, capacity_reference(matrix))
    return dict(system_free_bytes=free, control_bytes=control_size, hot_bytes=hot_size,
        retained_bytes=retained, retained_budget_bytes=RETAINED_BYTES,
        **budget)


def load_matrix(path):
    from algobench.formal_model328_manifest import content_hash
    document = json.loads(path.read_text())
    if (document.get('schema_version') != 'production-pair-day-matrix-v1'
            or document.get('content_sha256') != content_hash(
                {key:value for key, value in document.items() if key != 'content_sha256'})):
        raise ValueError('matrix manifest identity differs')
    return document


def verify_selection(matrix):
    from benchmark_corrected344_factors import verify_preflight_files
    from run_corrected344_factor_production import revision, current_inputs, current_selection
    from algobench.formal_model328_manifest import content_hash
    revision(matrix['revision'])
    seed = json.loads(Path(matrix['seed_preflight']).read_text())
    if seed.get('content_sha256') != content_hash({k:v for k,v in seed.items() if k != 'content_sha256'}):
        raise ValueError('matrix seed preflight hash differs')
    verify_preflight_files(seed)
    runtime, manifest, binding = current_inputs(seed)
    args = argparse.Namespace(resource_config=Path(matrix['base_resource_config']),
        complete_process_sample=Path(matrix['complete_process_sample']),
        expected_sample_sha256=matrix['expected_sample_sha256'],
        object_publication_prefix=matrix['object_publication_prefix'],
        object_publication_mount=Path(matrix['object_publication_mount']))
    selected = current_selection(args, seed)
    selected_dates(runtime['kernel_calibration']['dates'], matrix['dates'])
    return seed, runtime, manifest, binding, selected


def prepare(args):
    from algobench.config import load_config
    from algobench.formal_reference import load_formal_universe
    from algobench.formal_quote_tick_cache import load_cached_quote_tick_validations
    from algobench.formal_model328_manifest import content_hash
    from algobench.formal_raw_bank_startup import file_identity, python_runtime_identity
    from algobench.ml.artifacts import atomic_write_json
    if args.state_root.exists() or args.hot_root.exists():
        raise ValueError('matrix requires fresh control and hot directories')
    matrix = dict(schema_version='production-pair-day-matrix-v1', revision=args.expected_revision,
        dates=args.dates, seed_preflight=str(args.seed_preflight), base_resource_config=str(args.resource_config),
        complete_process_sample=str(args.complete_process_sample), expected_sample_sha256=args.expected_sample_sha256,
        account_capacity_evidence=str(args.account_capacity_evidence),
        expected_capacity_sha256=args.expected_capacity_sha256,
        object_publication_prefix=args.object_publication_prefix, object_publication_mount=str(args.object_publication_mount),
        state_root=str(args.state_root), output_root=str(args.output_root), hot_root=str(args.hot_root))
    seed, runtime, manifest, binding, selection = verify_selection(matrix)
    matrix['account_capacity_reference'] = capacity_reference(matrix)
    matrix['storage_admission'] = storage_checkpoint(matrix)
    if matrix['storage_admission']['retained_bytes']:
        raise ValueError('matrix output prefix must be empty')
    cfg = load_config(seed['config']['path'])
    universe = load_formal_universe(cfg, args.dates)
    quotes = load_cached_quote_tick_validations(universe, args.dates,
        root=seed['quote_tick_validation_root'], window_token='win_0930_0935')
    keys = {day:content_hash(sorted(universe.loc[universe.date.astype(str).eq(day), 'code'].astype(str)))
        for day in args.dates}
    variants = execution_variants(json.loads(args.resource_config.read_text()))
    args.state_root.mkdir(parents=True, exist_ok=False)
    matrix['selection'] = selection
    matrix['variants'] = []
    for row in variants:
        control = args.state_root/row['name']
        control.mkdir()
        resource = control/'resources.json'
        atomic_write_json(resource, row['resources'])
        preflight = dict(seed, schema_version='production-pair-bounded-day-input-v1', revision=args.expected_revision,
            dates=args.dates, stock_keys_sha256=keys, resource_config=file_identity(resource),
            python_runtime=python_runtime_identity(),
            quote_validation_hashes={day:quotes[day]['validation_hash'] for day in args.dates})
        preflight.pop('selected_date', None)
        preflight.pop('content_sha256', None)
        preflight['content_sha256'] = content_hash(preflight)
        path = control/'input-preflight.json'
        atomic_write_json(path, preflight)
        matrix['variants'].append(dict(name=row['name'], overlap_days=row['overlap_days'],
            resources=file_identity(resource), input_preflight=file_identity(path),
            output_root=str(args.output_root/row['name']), hot_root=str(args.hot_root/row['name']),
            guard_path=str(control/'guard.path'), log=str(control/'business.log')))
    matrix['content_sha256'] = content_hash(matrix)
    path = args.state_root/'matrix.json'
    atomic_write_json(path, matrix)
    lines = ['#!/usr/bin/env bash', 'set -euo pipefail', 'cd '+shlex.quote(str(ROOT)),
        'source scripts/server-env.sh',
        'export NUMPY_MADVISE_HUGEPAGE=0 MIMALLOC_ALLOW_THP=0 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1 NUMBA_NUM_THREADS=1',
        'export SIRUI_GUARD_RUNTIME_ROOT='+shlex.quote(str(args.state_root/'guard-runtime'))]
    for row in matrix['variants']:
        settings = json.loads(Path(row['resources']['path']).read_text())
        command = guarded_command(name='pair-matrix-'+row['name'], manifest=row['guard_path'],
            log=row['log'], settings=settings, body=[sys.executable, str(Path(__file__).resolve()),
                'run', '--matrix', str(path), '--variant', row['name']])
        lines.append(shlex.join(command))
    comparison_control = args.state_root/'comparison'
    comparison_control.mkdir()
    lines.append(shlex.join(guarded_command(name='pair-matrix-comparison',
        manifest=comparison_control/'guard.path', log=comparison_control/'business.log', settings=settings,
        body=[sys.executable, str(Path(__file__).resolve()), 'compare', '--matrix', str(path)])))
    (args.state_root/'run-matrix.sh').write_text('\n'.join(lines)+'\n', encoding='utf-8')
    print(json.dumps(dict(matrix=str(path), command='bash '+shlex.quote(str(args.state_root/'run-matrix.sh')),
        dates=args.dates, variants=4, launches_performed=0)))


def run(args):
    import ctypes
    if os.name != 'posix' or ctypes.CDLL(None).prctl(41, 1, 0, 0, 0) != 0:
        raise ValueError('matrix requires Linux THP-disabled processes')
    from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES, business_clock
    from algobench.formal_factor_resources import observe_scope_resources
    from algobench.formal_model328_sources import source_adapters, merge_day
    from algobench.formal_factor_day_pipeline import collect_factor_days
    from algobench.formal_model328_manifest import content_hash
    from algobench.formal_raw_bank_startup import file_identity, object_publication_settings, native_allocation_environment
    from algobench.ml.artifacts import atomic_write_json
    from run_corrected344_factor_production import counters
    from run_szse_model328_factor_benchmark import complete_current_source
    from release_model328_order_audits import finalize_accepted_day
    matrix = load_matrix(args.matrix)
    _, _, manifest, binding, selection = verify_selection(matrix)
    row = next(value for value in matrix['variants'] if value['name'] == args.variant)
    for name in ('resources', 'input_preflight'):
        if file_identity(Path(row[name]['path'])) != row[name]:
            raise ValueError('matrix variant input file changed')
    preflight = json.loads(Path(row['input_preflight']['path']).read_text())
    resources = json.loads(Path(row['resources']['path']).read_text())
    native_allocation_environment(require_no_thp=True)
    observe_scope_resources()
    storage_checkpoint(matrix)
    work = argparse.Namespace(input_preflight=Path(row['input_preflight']['path']),
        resource_config=Path(row['resources']['path']), output_root=Path(row['output_root']),
        hot_root=Path(row['hot_root']), scratch_root=Path(row['hot_root'])/'scratch',
        feature_manifest=Path(preflight['feature_manifest']['path']), attempt='matrix-r01',
        expected_revision=matrix['revision'],
        object_publication_prefix=matrix['object_publication_prefix'],
        object_publication_mount=Path(matrix['object_publication_mount']))
    if work.hot_root.exists() or work.output_root.exists():
        raise ValueError('matrix variant requires a fresh output and hot root')
    identity = dict(schema_version='production-pair-bounded-day-run-v1', revision=matrix['revision'],
        canonical_dates=matrix['dates'], priority_dates=[], performance_policy='record_only',
        model_columns=[feature['model_column'] for feature in manifest['features']],
        resource_configs=resources, stock_keys_sha256=preflight['stock_keys_sha256'],
        scientific_identity=dict(runtime_content_sha256=preflight['runtime_content_sha256'],
            feature_manifest_sha256=manifest['content_sha256'], replay_parameter_binding=binding),
        business_code=selection['business_code'], selected_trial=selection['complete_process_sample'],
        overlap_days=row['overlap_days'], input_preflight_content_sha256=preflight['content_sha256'],
        bounded_matrix_content_sha256=matrix['content_sha256'])
    store = ReceiptStore(work.output_root, work.hot_root, identity, manifest,
        publisher=object_publication_settings(work))
    store.root.mkdir(parents=True, exist_ok=False)
    store.write_json('run_identity.json', identity)
    shared = row['overlap_days'] == 2 or resources['production_pair_sharding']['enabled']
    started, before = business_clock(), counters()
    days = []
    with ExitStack() as stack:
        if shared:
            collection = collect_factor_days(work, identity, manifest, store, matrix['dates'],
                admit=lambda day:storage_checkpoint(matrix), counters=counters,
                complete_source=complete_current_source, overlap_days=row['overlap_days'])
            stack.callback(collection.close)
            scheduled = ((item.day, item) for item in collection)
        else:
            scheduled = ((day, None) for day in matrix['dates'])
        for day, item in scheduled:
            if item is not None:
                with item.shared_compute.external(1):
                    receipt = store.accept_completed_day(merge_day(item.args)(day, work.attempt, store),
                        started=item.started, fresh_sources=item.fresh_sources,
                        finalize=partial(finalize_accepted_day, shared_worker_runtime=True))
            else:
                storage_checkpoint(matrix)
                day_started = business_clock()
                adapters = source_adapters(work, identity, manifest)
                try:
                    for source in SOURCES:
                        complete_current_source(store, adapters, day, source, work.attempt)
                    receipt = store.accept_completed_day(merge_day(work)(day, work.attempt, store),
                        started=day_started, fresh_sources=True, finalize=finalize_accepted_day)
                finally:
                    store.write_json(Path('production_days')/day/'resource_history.json', work._model_sources.close())
            days.append(dict(date=day, receipt_sha256=store.receipt_hash(day, 'model328'),
                business_wall_seconds=receipt['business_wall_seconds']))
            store.write_json('matrix_progress.json', dict(completed_dates=days))
    wall, after = business_clock()-started, counters()
    result = dict(schema_version='production-pair-day-variant-result-v1', status='accepted',
        name=row['name'], identity=identity, completed_dates=days, wall_seconds=wall,
        cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],
        effective_cores=(after['cpu_seconds']-before['cpu_seconds'])/wall,
        resources=observe_scope_resources(), storage=storage_checkpoint(matrix))
    store.write_json('matrix_result.json', result)
    atomic_write_json(args.matrix.parent/row['name']/'result.json', result)
    print(json.dumps(result), flush=True)


def compare(args):
    import pyarrow as pa
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    from algobench.formal_factor_run_schedule import ReceiptStore
    from algobench.formal_model328_sources import source_panel_frame
    from algobench.formal_raw_bank_startup import object_publication_settings
    from algobench.ml.artifacts import atomic_write_json
    from compare_production_pair_stock import frame_bit_comparison
    from algobench.formal_factor_performance_contract import guard_business_acceptance
    from algobench.formal_model328_manifest import content_hash
    from build_szse_model328_performance_gate import scientific_audits
    matrix = load_matrix(args.matrix)
    _, _, manifest, _, _ = verify_selection(matrix)
    storage_checkpoint(matrix)
    publication = object_publication_settings(argparse.Namespace(
        object_publication_prefix=matrix['object_publication_prefix'],
        object_publication_mount=Path(matrix['object_publication_mount'])))
    stores, measurements = [], {}
    for row in matrix['variants']:
        result = publication.read_json(Path(row['output_root'])/'matrix_result.json')
        if result.get('status') != 'accepted' or [day['date'] for day in result['completed_dates']] != matrix['dates']:
            raise ValueError('matrix variant is incomplete')
        guard_path = Path(Path(row['guard_path']).read_text().strip())
        guard = json.loads(guard_path.read_text())
        process_seconds = guard_business_acceptance(guard, result['identity'])
        measurements[row['name']] = dict(result=result, guard_manifest=guard, guard_path=str(guard_path),
            complete_process_active_wall_seconds=process_seconds)
        stores.append(ReceiptStore(Path(row['output_root']), Path(row['hot_root']), result['identity'], manifest, publisher=publication))
    comparisons = []
    for day in matrix['dates']:
        frames, evidence = [], []
        for store in stores:
            receipt = store.load(day, 'model328')
            artifact = next(value for value in receipt['artifacts'] if value['role'] == 'panel')
            frames.append(source_panel_frame(store, artifact).sort_values(['date', 'code'], kind='stable').reset_index(drop=True))
            evidence.append(scientific_audits(dict(date=day, output_root=str(store.root),
                object_publication=asdict(publication))))
        for row, frame, science in zip(matrix['variants'][1:], frames[1:], evidence[1:]):
            comparisons.append(dict(date=day, candidate=row['name'],
                scientific_receipts_equal=bool(evidence[0].get('exactness')) and evidence[0] == science,
                scientific_receipt_sha256=dict(baseline=content_hash(evidence[0]), candidate=content_hash(science)),
                **frame_bit_comparison(frames[0], frame)))
    science = [value['result']['identity']['scientific_identity'] for value in measurements.values()]
    passed = all(value['passed'] and value['columns'] == 346 and value['scientific_receipts_equal']
        for value in comparisons) and all(value == science[0] for value in science)
    result = dict(schema_version='production-pair-day-matrix-comparison-v1', passed=passed,
        baseline=matrix['variants'][0]['name'], dates=matrix['dates'], comparisons=comparisons,
        scientific_identities_equal=all(value == science[0] for value in science), measurements=measurements)
    atomic_write_json(args.matrix.parent/'comparison.json', result)
    output = args.matrix.parent/'comparison.json'
    target = Path(matrix['output_root'])/'comparison.json'
    if storage_checkpoint(matrix)['retained_bytes']+output.stat().st_size > RETAINED_BYTES:
        raise ValueError('matrix comparison exceeds its retained envelope')
    publication.upload(output, target)
    from algobench.ml.artifacts import sha256_file
    if publication.readback_sha256(target) != sha256_file(output):
        raise ValueError('matrix comparison durable readback differs')
    print(json.dumps(dict(passed=passed, report=str(args.matrix.parent/'comparison.json'))))
    if not passed:
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    prep = sub.add_parser('prepare')
    for name in ('seed-preflight', 'resource-config', 'complete-process-sample', 'account-capacity-evidence', 'state-root',
                 'output-root', 'hot-root', 'object-publication-mount'):
        prep.add_argument('--'+name, type=Path, required=True)
    for name in ('expected-sample-sha256', 'expected-capacity-sha256', 'expected-revision', 'object-publication-prefix'):
        prep.add_argument('--'+name, required=True)
    prep.add_argument('--dates', nargs='+', required=True)
    for action in ('run', 'compare'):
        command = sub.add_parser(action)
        command.add_argument('--matrix', type=Path, required=True)
        if action == 'run':
            command.add_argument('--variant', choices=[f'days{n}-shards{int(v)}' for n,v in VARIANTS], required=True)
    args = parser.parse_args()
    {'prepare':prepare, 'run':run, 'compare':compare}[args.action](args)


if __name__ == '__main__':
    main()
