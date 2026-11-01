"""复用正式恢复及验收接口，补齐单个未签收日的四来源。"""
from __future__ import annotations
import argparse
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def production_arguments(command, source_root):
    marker = str(source_root / 'scripts/run_corrected344_factor_production.py')
    values = command[command.index(marker) + 1:]
    parser = argparse.ArgumentParser(add_help=False)
    for name in ('input-preflight', 'resource-config', 'output-root', 'hot-root', 'scratch-root', 'object-publication-mount'):
        parser.add_argument('--'+name, type=Path, required=True)
    for name in ('expected-revision', 'attempt', 'object-publication-prefix'):
        parser.add_argument('--'+name, required=True)
    parser.add_argument('--state-root', type=Path)
    args, _ = parser.parse_known_args(values)
    return args


def raw_resume_arguments(args, saved, resources, raw, hot, day):
    scheduler = resources['scheduler']
    argv = ['--config', saved['base_config']['path'], '--feature-manifest', saved['feature_manifest']['path'],
        '--runtime-parameters', saved['runtime']['path'], '--quote-tick-validation-root', saved['quote_tick_validation_root'],
        '--output-root', str(raw), '--scratch-root', saved['scratch_root'],
        '--expected-revision', args.expected_revision, '--date', day,
        '--local-temp-root', str(hot/'temp'), '--local-spool-root', str(hot/'spool'), '--local-derived-scratch',
        '--compute-memory-budget-gib', str(scheduler['streaming_memory_budget_bytes']//1024**3),
        '--compute-memory-bytes-per-input-row', str(scheduler['streaming_memory_bytes_per_input_row']),
        '--derived-bucket-count', str(resources.get('derived_bucket_count',64)),
        '--order-audit-storage', resources.get('order_audit_storage','full'),
        '--stock-scoring-mode', resources.get('stock_scoring_mode','reference'),
        '--f40-candidate-memory-mib', str(resources.get('f40_candidate_memory_mib',16)),
        '--pair-batch-workers', str(resources.get('pair_batch_workers',1)), '--resume']
    for flag, key in [('extract-workers','extract_workers'),('compute-workers','compute_workers'),
        ('compute-queue-depth','compute_queue_depth'),('parser-threads','parser_threads_per_stream'),
        ('materialized-day-limit','materialized_day_limit'),('publication-workers','derived_publication_workers')]:
        argv.extend(['--'+flag,str(scheduler[key])])
    if scheduler.get('streaming_compute_workers_after_extraction'):
        argv.extend(['--compute-workers-after-extraction',str(scheduler['streaming_compute_workers_after_extraction'])])
    if scheduler.get('streaming_next_day_after_extraction'):
        argv.append('--streaming-next-day-after-extraction')
    for key in ('share_depth_replay','f40_candidate_spool','compress_day_manifests','release_worker_memory'):
        if resources.get(key):argv.append('--'+key.replace('_','-'))
    if not resources.get('persist_f40_matching_cache',True):argv.append('--no-persist-f40-matching-cache')
    if resources.get('worker_reclaim_threshold_mib',0):
        argv.extend(['--worker-reclaim-threshold-mib',str(resources['worker_reclaim_threshold_mib'])])
    if resources.get('streaming_day_bucket_bytes',0):
        argv.extend(['--streaming-day-bucket-bytes',str(resources['streaming_day_bucket_bytes'])])
    for code in saved.get('range_priority_codes',()):argv.extend(['--range-priority-code',code])
    if saved.get('production_scope'):
        scope=saved['production_scope']
        argv.extend(['--production-scope',scope['path'],'--production-scope-sha256',scope['file_sha256']])
    argv.extend(['--object-publication-prefix',args.object_publication_prefix,
        '--object-publication-mount',str(args.object_publication_mount)])
    return argv


def raw_recovery_mode(saved, result, revision, day, *, guard_verified=False):
    if saved['business_revision'] != revision:
        raise ValueError('raw recovery requires the frozen source execution and date')
    if guard_verified:
        if result is not None:
            raise ValueError('memory guard recovery requires its unfinished raw state without a later result')
        return 'resume_guard_interrupted'
    if result is None or result.get('business_revision') != revision or result.get('dates') != [day]:
        raise ValueError('raw recovery requires the frozen source execution and date')
    if result.get('passed') is True:
        return 'accept_completed'
    if result.get('error_type') == 'ConnectionResetError':
        return 'resume_interrupted'
    raise ValueError('raw recovery requires completed output or interrupted readback')


def validate_guard_rebuild(guard, launch, *, expected_revision):
    command = launch.get('commands', [[]])[-1]
    expected = command[command.index('--')+1:] if '--' in command else None
    prefix = launch.get('guard_scope_prefix')
    events = guard.get('scope', {}).get('events_delta', {})
    if (not expected or launch.get('revision') != expected_revision
            or guard.get('git_revision') != expected_revision or guard.get('argv') != expected
            or guard.get('killed_by_guard') is not True
            or guard.get('termination_reason') != 'memory_max_guard_cleanup'
            or guard.get('scope_empty_after_cleanup') is not True
            or not prefix or not guard.get('scope_unit', '').startswith(prefix)
            or guard.get('memory_max') != '100G'
            or guard.get('scope_memory_peak_bytes') != 100*1024**3
            or events.get('max', 0) <= 0 or events.get('oom', 0) or events.get('oom_kill', 0)):
        raise ValueError('rebuild requires the matching terminated 100GiB memory guard')


def recovery_memory_budget(resources, requested_gib):
    maximum = resources['scheduler']['streaming_memory_budget_bytes']
    if requested_gib is None:
        return maximum
    if type(requested_gib) is not int or not 0 < requested_gib*1024**3 <= maximum:
        raise ValueError('recovery shared memory must fit the frozen source budget')
    return requested_gib*1024**3


def bounded_recovery_compute(executor, *, workers, source_bytes, admission_bytes, resource_ledger=None,
                             large_task_bytes=0):
    """保留源配置账本，并复用其租约实现收紧股票派发。"""
    from snapshot.day_pipeline import SharedCompute
    if not 0 < admission_bytes <= source_bytes:
        raise ValueError('recovery admission must fit the matching source ledger')
    if admission_bytes == source_bytes:
        return SharedCompute(executor, workers=workers, memory_bytes=source_bytes,
            resource_ledger=resource_ledger,large_task_bytes=large_task_bytes)
    class RecoveryCompute(SharedCompute):
        def __init__(self):
            super().__init__(executor, workers=workers, memory_bytes=source_bytes,
                resource_ledger=resource_ledger,large_task_bytes=large_task_bytes)
            self.recovery_admission = SharedCompute(executor, workers=workers, memory_bytes=admission_bytes)

        @property
        def dispatch_memory_bytes(self):
            return self.recovery_admission.memory_bytes

        def _submit(self, fn, args, kwargs, size, wait):
            if not self.recovery_admission._reserve(size, wait=wait):
                return None
            try:
                future = super()._submit(fn, args, kwargs, size, wait)
            except BaseException:
                self.recovery_admission._release(size)
                raise
            if future is None:
                self.recovery_admission._release(size)
            else:
                future.add_done_callback(lambda _:self.recovery_admission._release(size))
            return future

        def snapshot(self):
            return {**super().snapshot(), 'recovery_admission':self.recovery_admission.snapshot()}
    return RecoveryCompute()


def recovery_capacity(*, account_bytes, quota_bytes, baseline, completed_retained,
                      unsigned_retained, envelope, temporary, reserve):
    if (min(account_bytes, baseline, quota_bytes) <= 0 or not 0 <= completed_retained <= envelope
            or not 0 <= unsigned_retained <= temporary or min(temporary, reserve) < 0):
        raise ValueError('recovery retained coverage or temporary envelope differs')
    retained = completed_retained + unsigned_retained
    remaining_temporary = temporary - unsigned_retained
    peak = max(account_bytes, baseline+retained) + envelope-completed_retained + remaining_temporary + reserve
    if peak > quota_bytes:
        raise ValueError('recovery capacity exceeds the original account quota')
    return dict(account_bytes=account_bytes, quota_bytes=quota_bytes, baseline_bytes=baseline,
        completed_retained_bytes=completed_retained, unsigned_retained_bytes=unsigned_retained,
        retained_task_bytes=retained, retained_budget_bytes=envelope, temporary_budget_bytes=temporary,
        remaining_temporary_bytes=remaining_temporary, reserve_bytes=reserve, planned_peak_bytes=peak)


def require_unsigned_day(store, day):
    if any(store.load(day, source) is not None for source in ('old', 'cancel_buy', 'cancel_sell', 'depth', 'model328')):
        raise ValueError('rebuild requires a day without any signed source')


def finish_recovery_day(store, day, attempt, started, *, merge, finalize, audit_factory):
    merged = store.load(day, 'model328')
    if merged is None:
        merged = store.accept_completed_day(merge(day, attempt, store), started=started,
            fresh_sources=True, finalize=finalize)
    else:
        finalize(store, day)
        merged = store.load(day, 'model328')
    journal = audit_factory(store)
    for previous in store.identity['canonical_dates'][:store.identity['canonical_dates'].index(day)+1]:
        journal.record(previous)
    return merged


def completed_source_execution(receipt, merged, source_hashes, *, revision, identity):
    if (receipt.get('status') != 'failed' or receipt.get('error_type') != 'ValueError'
            or receipt.get('error') != 'production audit dates must advance once in canonical order'
            or receipt.get('mathematical_revision') != revision
            or receipt.get('original_run_identity_sha256') != identity
            or receipt.get('source_receipts') != source_hashes
            or merged is None or merged.get('business_correctness_passed') is not True
            or merged.get('resource_passed') is not True
            or merged.get('source_receipts') != source_hashes
            or merged.get('completion_timing', {}).get('finalization_pending') is not False):
        raise ValueError('audit completion requires the matching signed calculation')
    return receipt


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root',type=Path,required=True)
    parser.add_argument('--controller-revision',required=True)
    parser.add_argument('--launch',type=Path,required=True)
    parser.add_argument('--date',required=True)
    parser.add_argument('--receipt',type=Path,required=True)
    parser.add_argument('--guard-manifest',type=Path)
    parser.add_argument('--shared-memory-gib',type=int)
    parser.add_argument('--finalize-day',action='store_true')
    parser.add_argument('--partial-inventory',type=Path)
    parser.add_argument('--checkpoint-sha256')
    parser.add_argument('--check-only',action='store_true')
    parser.add_argument('--completed-recovery-launch',type=Path)
    options=parser.parse_args();root=options.source_root.resolve()
    def git(*argv):return subprocess.check_output(['git','-C',str(root),*argv],text=True).strip()
    controller=subprocess.check_output(['git','-C',str(root),'show',options.controller_revision+':scripts/recover_corrected344_source_day.py'])
    if controller != Path(__file__).read_bytes():raise ValueError('recovery controller differs from its published Git blob')
    launch=json.loads(options.launch.read_text());args=production_arguments(launch['commands'][-1],root)
    if (git('rev-parse','HEAD')!=args.expected_revision or git('branch','--show-current')!='main'
        or git('status','--porcelain=v1','--untracked-files=all')):
        raise ValueError('recovery requires the unchanged clean source checkout')
    for name in ('scripts','因子/algobench/src','lv2_snapshot_workspace/src'):
        sys.path.insert(0,str(root/name))
    from algobench.formal_factor_run_schedule import ReceiptStore, SOURCES
    from algobench.formal_corrected344_manifest import CURRENT_METHOD_SCOPE, load_corrected344_manifest
    from algobench.formal_raw_bank_startup import object_publication_settings, native_allocation_environment
    from algobench.formal_factor_continuation import attempt_execution
    from algobench.formal_factor_performance_contract import business_code_identity
    from algobench.formal_model328_sources import source_adapters, publish_source, merge_day
    from algobench.formal_factor_resources import observe_scope_resources
    from algobench.durable_control import durable_json
    from build_szse_model328_performance_gate import read_reference
    from run_szse_model328_factor_benchmark import complete_current_source
    from benchmark_corrected344_factors import verify_preflight_files
    from run_corrected344_factor_production import current_inputs, register_attempts, registered_day_inventory, file_identity
    native_allocation_environment(require_no_thp=True)
    scope=observe_scope_resources()
    if scope['memory_max_bytes']!=100*1024**3 or scope['cpu_cores']!=16 or scope['swap_current_bytes']:
        raise ValueError('recovery requires the accepted 16-core,100GiB,zero-swap guard')
    def residency():
        from multiprocessing import active_children
        import os
        value = observe_scope_resources()
        folder = Path(value['scope'])
        stats = dict(line.split() for line in (folder/'memory.stat').read_text().splitlines())
        value['memory_stat'] = {name:int(stats[name]) for name in ('anon', 'file', 'shmem', 'slab')}
        value['process_rss_bytes'] = {}
        for pid in (os.getpid(), *(child.pid for child in active_children())):
            try:
                status = (Path('/proc')/str(pid)/'status').read_text().splitlines()
                value['process_rss_bytes'][str(pid)] = int(next(line.split()[1] for line in status if line.startswith('VmRSS:')))*1024
            except (OSError, StopIteration) as error:
                value['process_rss_bytes'][str(pid)] = dict(unavailable=type(error).__name__)
        return value
    preflight=json.loads(args.input_preflight.read_text());verify_preflight_files(preflight);current_inputs(preflight)
    args.feature_manifest=CURRENT_METHOD_SCOPE
    manifest=load_corrected344_manifest(CURRENT_METHOD_SCOPE);publisher=object_publication_settings(args)
    original=publisher.read_json(args.output_root/'run_identity.json')
    store=ReceiptStore(args.output_root,args.hot_root,original,manifest,publisher=publisher)
    execution=attempt_execution(store,args.attempt,read_receipt=read_reference)
    if (execution['revision']!=args.expected_revision or
        execution['business_code']!=business_code_identity(root,execution['resource_configs']) or
        options.date not in execution['canonical_dates']):
        raise ValueError('recovery source execution or date differs')
    rebuilt = bool(options.guard_manifest)
    if not rebuilt and (options.finalize_day or options.shared_memory_gib is not None
            or options.partial_inventory is not None or options.checkpoint_sha256 or options.check_only
            or options.completed_recovery_launch is not None):
        raise ValueError('guard rebuild options require an explicit memory guard')
    memory = recovery_memory_budget(execution['resource_configs'], options.shared_memory_gib)
    rebuild_evidence = None
    capacity_evidence = None
    attempts = None
    source_execution = None
    if rebuilt:
        if hashlib.sha256(args.input_preflight.read_bytes()).hexdigest() != launch.get('preflight_sha256'):
            raise ValueError('memory recovery preflight differs from the interrupted launch')
        if options.shared_memory_gib is None or memory >= execution['resource_configs']['scheduler']['streaming_memory_budget_bytes']:
            raise ValueError('memory guard rebuild requires a stricter shared budget')
        if args.state_root is None:
            raise ValueError('guard rebuild requires its original production state root')
        if options.completed_recovery_launch is None:
            require_unsigned_day(store, options.date)
        elif not options.finalize_day or options.check_only:
            raise ValueError('completed calculation requires explicit day finalization')
        from cleanup_precheck_prediction_exports import read_document
        from cleanup_wangly_s3 import Objects
        mount = Path(args.object_publication_mount)
        relative = options.guard_manifest.relative_to(mount).as_posix()
        if not relative.startswith('outputs/sirui/algobench/reports/guard/'):
            raise ValueError('guard rebuild evidence is outside the registered guard root')
        reader = Objects()
        guard, guard_sha = read_document(reader, reader.head(relative))
        validate_guard_rebuild(guard, launch, expected_revision=args.expected_revision)
        if json.loads(Path(launch['controller_exit_path']).read_text())['exit_codes'] != [4]:
            raise ValueError('memory guard controller has not terminated')
        if options.completed_recovery_launch is None:
            raw_target = store.root/'old256/runs'/options.date/args.attempt
            raw_identity = store.publisher.read_json(raw_target/'run_identity.json')
            if (raw_identity.get('business_revision') != args.expected_revision
                    or raw_identity.get('dates') != [options.date]
                    or raw_identity.get('runtime_content_sha256') != execution['scientific_identity']['runtime_content_sha256']):
                raise ValueError('interrupted raw identity differs from the frozen day')
        else:
            prior_launch = json.loads(options.completed_recovery_launch.read_text())
            prior_raw = Path(prior_launch['receipt']).read_bytes()
            source_execution = completed_source_execution(json.loads(prior_raw), store.load(options.date, 'model328'),
                {name:store.receipt_hash(options.date, name) for name in SOURCES},
                revision=args.expected_revision, identity=store.identity_hash)
            if (source_execution.get('date') != options.date
                    or source_execution.get('controller_revision') != prior_launch['controller_revision']
                    or source_execution.get('controller_sha256') != prior_launch['controller_sha256']
                    or json.loads(Path(prior_launch['exit_path']).read_text())['exit_codes'] != [1]):
                raise ValueError('completed source execution provenance differs')
            prior_log = Path(prior_launch['log']).read_text()
            prior_guard_path = Path(next(row.split('=',1)[1] for row in reversed(prior_log.splitlines()) if row.startswith('GUARD_MANIFEST=')))
            prior_guard, prior_guard_sha = read_document(reader, reader.head(prior_guard_path.relative_to(mount).as_posix()))
            command = prior_launch['command']
            if (prior_guard.get('argv') != command[command.index('--')+1:]
                    or prior_guard.get('git_revision') != args.expected_revision
                    or prior_guard.get('termination_reason') != 'command_nonzero_exit'
                    or prior_guard.get('exit_code') != 1 or prior_guard.get('killed_by_guard') is not False
                    or any(prior_guard.get('scope',{}).get('events_delta',{}).get(name) != 0 for name in ('max','oom','oom_kill'))):
                raise ValueError('completed source execution guard differs')
            source_execution['provenance'] = dict(receipt_path=prior_launch['receipt'],
                receipt_sha256=hashlib.sha256(prior_raw).hexdigest(), launch_path=str(options.completed_recovery_launch),
                guard_path=str(prior_guard_path), guard_sha256=prior_guard_sha, resource_usage=prior_guard['resource_usage'])
        attempts = register_attempts(store, args.state_root, args.attempt)
        if options.partial_inventory is None or not options.checkpoint_sha256:
            raise ValueError('memory guard rebuild requires its retained checkpoint and partial inventory')
        checkpoint_path = args.state_root/'progress-before-memory-recovery.json'
        checkpoint_raw = checkpoint_path.read_bytes()
        if hashlib.sha256(checkpoint_raw).hexdigest() != options.checkpoint_sha256:
            raise ValueError('recovery checkpoint content identity differs')
        checkpoint = json.loads(checkpoint_raw)
        accepted = checkpoint['accepted_dates']
        dates = execution['canonical_dates']
        if (checkpoint.get('revision') != args.expected_revision or checkpoint.get('output_root') != str(store.root)
                or checkpoint.get('attempt') != args.attempt or accepted != dates[:len(accepted)]
                or checkpoint.get('completed_dates') != len(accepted) or not accepted
                or dates.index(options.date) < len(accepted)):
            raise ValueError('recovery checkpoint coverage or execution differs')
        if store.load(accepted[-1], 'model328') is None:
            raise ValueError('recovery checkpoint has no durable final signed day')
        completed_bytes = checkpoint['retained_bytes']
        for previous in dates[len(accepted):dates.index(options.date)]:
            if store.load(previous, 'model328') is None:
                raise ValueError('recovery must start at the first unsigned date')
            completed_bytes += registered_day_inventory(reader, store, previous, attempts)['bytes']
        if source_execution is not None:
            completed_bytes += registered_day_inventory(reader, store, options.date, attempts)['bytes']
        partial = json.loads(options.partial_inventory.read_text())['partial_raw_days']
        if (not 1 <= len(partial) <= 4 or len({row['date'] for row in partial}) != len(partial)
                or options.date not in {row['date'] for row in partial}):
            raise ValueError('memory recovery partial-day coverage differs')
        unsigned_bytes = 0
        partial_facts = []
        bank_key = store.root.relative_to(mount).as_posix()
        for row in partial:
            date = row['date']
            if date not in dates:
                raise ValueError('partial day is outside the frozen calendar')
            if store.load(date, 'model328') is not None:
                continue
            for suffix in (f'old256/runs/{date}/{args.attempt}/', f'day_receipts/{date}/',
                    f'attempts/{args.attempt}/source_states/{date}/', f'production_days/{date}/'):
                prefix = bank_key+'/'+suffix
                token = None
                count = size = 0
                for page_number in range(20):
                    page = reader.page(prefix, token=token)
                    count += len(page['rows'])
                    size += sum(item['bytes'] for item in page['rows'])
                    if page['complete']:
                        break
                    token = page['next_token']
                else:
                    raise ValueError('partial recovery inventory exceeds its bounded prefix')
                unsigned_bytes += size
                partial_facts.append(dict(prefix=prefix, objects=count, bytes=size, pages=page_number+1))
        admission = preflight['storage_admission']
        baseline_evidence = admission.get('baseline_evidence')
        if baseline_evidence is not None and file_identity(Path(baseline_evidence['path'])) != baseline_evidence:
            raise ValueError('recovery account baseline evidence changed')
        account = reader.account()
        capacity_evidence = recovery_capacity(account_bytes=account['size'],
            quota_bytes=account['details']['quota']['quota'],
            baseline=max(admission['account_bytes'], admission.get('baseline_bytes', admission['account_bytes'])),
            completed_retained=completed_bytes, unsigned_retained=unsigned_bytes,
            envelope=admission['retained_budget_bytes'], temporary=admission['temporary_budget_bytes'], reserve=admission['reserve_bytes'])
        capacity_evidence.update(checkpoint_sha256=options.checkpoint_sha256, partial_prefixes=partial_facts,
            account_summary_without_watermark=True)
        rebuild_evidence = dict(interrupted_attempt=args.attempt, rebuild_same_attempt=True,
            guard_manifest=dict(path=str(options.guard_manifest), sha256=guard_sha),
            source_memory_budget_bytes=execution['resource_configs']['scheduler']['streaming_memory_budget_bytes'],
            shared_memory_budget_bytes=memory, in_flight_dates=1)
    from algobench.formal_model328_sources import resource_settings
    from algobench.formal_raw_bank_startup import raw_bank_scheduler_factory, close_idle_raw_bank_workers
    from algobench.formal_source_cpu import SourceCpuConsumer, worker_cpu_summary
    contexts=ExitStack()
    settings=resource_settings(execution['resource_configs'])
    base_factory=raw_bank_scheduler_factory()
    executor=contexts.enter_context(base_factory(settings).compute_executor_factory(
        max_workers=settings.streaming_compute_workers_after_extraction))
    args.shared_compute=bounded_recovery_compute(executor, workers=settings.streaming_compute_workers_after_extraction,
        source_bytes=settings.streaming_memory_budget_bytes, admission_bytes=memory)
    def measured_factory(settings, *, telemetry_sink):
        scheduler=base_factory(settings,telemetry_sink=telemetry_sink)
        register=scheduler.register
        def register_measured(name,handler,**kwargs):
            return register(name,SourceCpuConsumer(handler),**kwargs)
        scheduler.register=register_measured
        scheduler.compute_executor_factory=args.shared_compute.borrow
        scheduler.shared_compute=args.shared_compute
        return scheduler
    source_adapters(args,execution,manifest)
    sources=args._model_sources;day=options.date;attempt=args.attempt
    if options.check_only:
        record = dict(schema_version='corrected344-memory-recovery-admission-v1', status='admitted',
            date=day, mathematical_revision=args.expected_revision, controller_revision=options.controller_revision,
            controller_sha256=hashlib.sha256(controller).hexdigest(), original_run_identity_sha256=store.identity_hash,
            guard_rebuild=rebuild_evidence, capacity_admission=capacity_evidence, performance_sample=False,
            source_initialization_passed=True, compute=args.shared_compute.snapshot())
        try:
            sources.close()
        finally:
            contexts.close()
            close_idle_raw_bank_workers()
        record['scope_after_worker_shutdown'] = residency()
        durable_json(options.receipt, record)
        print(json.dumps(record,ensure_ascii=False),flush=True)
        return 0
    from algobench.formal_factor_run_schedule import business_clock
    started = business_clock()
    sources.begin(day)
    raw=store.root/'old256/runs'/day/attempt;hot=store.hot_root/'old256/runs'/day/attempt
    before={name:store.receipt_hash(day,name) for name in SOURCES if store.load(day,name) is not None}
    record=dict(schema_version='corrected344-source-day-recovery-v1',date=day,attempt=attempt,
        controller_revision=options.controller_revision,controller_sha256=hashlib.sha256(controller).hexdigest(),
        mathematical_revision=args.expected_revision,original_run_identity_sha256=store.identity_hash,
        preexisting_source_receipts=before,steps=[],performance_sample=False)
    record['scope_before_work'] = residency()
    if source_execution is not None:
        record['source_execution'] = source_execution
    if rebuilt:
        record['guard_rebuild'] = rebuild_evidence
        record['capacity_admission'] = capacity_evidence
    try:
        if store.load(day,'old') is None:
            saved=publisher.read_json(raw/'effective_config.json')
            result=publisher.read_json(raw/'result.json', optional=rebuilt)
            mode=raw_recovery_mode(saved,result,args.expected_revision,day,guard_verified=rebuilt)
            durable_json(options.receipt.with_name(options.receipt.stem+'-original-result.json'),result)
            import run_open5m_raw_bank as runner
            observed_tasks=[]
            def capture_cpu(date_record,tasks,settings):
                if date_record.date!=day:raise ValueError('raw recovery CPU date differs')
                observed_tasks.extend(tasks)
            def old_adapter(*_):
                if mode in ('resume_interrupted', 'resume_guard_interrupted'):
                    runner.main(raw_resume_arguments(args,saved,sources.resources,raw,hot,day),
                        scheduler_factory=measured_factory,day_finalizer=capture_cpu)
                resumed=publisher.read_json(raw/'result.json')
                record['raw_reused_dates']=resumed.get('reused_dates',[])
                record['raw_processed_dates']=resumed.get('processed_dates',[])
                record['raw_execution_reused']=mode=='accept_completed'
                cpu_path=Path('production_days')/day/'worker_cpu.json'
                if mode in ('resume_interrupted', 'resume_guard_interrupted'):
                    if rebuilt and (not observed_tasks or record['raw_reused_dates'] or record['raw_processed_dates'] != [day]):
                        raise ValueError('memory guard recovery requires measured raw recomputation of its unsigned day')
                    if not observed_tasks and day not in record['raw_reused_dates']:
                        raise ValueError('raw recovery lacks measured tasks or a verified reused date')
                    cpu=worker_cpu_summary(day,observed_tasks)
                    cpu.update(measurement_scope='raw-bank resume consumer tasks only',performance_sample=False,
                        reused_dates=record['raw_reused_dates'],original_interrupted_cpu_available=False)
                    store.write_json(cpu_path,cpu)
                else:
                    cpu=store.read_json(cpu_path)
                    if cpu.get('date')!=day or cpu.get('schema_version')!='factor-source-worker-cpu-v1':
                        raise ValueError('completed raw recovery lacks its measured CPU record')
                return sources.publish_accepted_old(day,attempt,store,raw,hot/'source-recovery'/options.receipt.stem)
            complete_current_source(store,{'old':old_adapter},day,'old',attempt)
            record['steps'].append('old_accepted')
        pending={}
        def cancel(side):
            if side not in pending:
                from run_open5m_cancel_phase_directions import compute_factor_only_day
                directions=tuple(value for value in ('buy','sell') if store.load(day,'cancel_'+value) is None)
                panels,audits,accepted,measured=compute_factor_only_day(day,sources.codes(day),sources.settings,
                    store.hot_root/'cancel-directions'/day/attempt,directions=directions,
                    source_gap_registry=sources.source_gap_registry,replay_options=sources.replay_options,
                    scheduler_factory=measured_factory)
                for value in directions:
                    pending[value]=publish_source(store,day,'cancel_'+value,attempt,
                        panels[value],audits[value],accepted[value],measured,sources.resources)
            return pending.pop(side)
        def depth(*_):
            from run_open5m_depth_match_panel import compute_factor_only_day
            panel,audit,accepted,measured=compute_factor_only_day(day,sources.codes(day),sources.settings,
                store.hot_root/'depth24/scheduler'/day/attempt,source_gap_registry=sources.source_gap_registry,
                replay_options=sources.replay_options,scheduler_factory=measured_factory)
            return publish_source(store,day,'depth',attempt,panel,audit,accepted,measured,sources.resources)
        adapters={'cancel_buy':lambda *_:cancel('buy'),'cancel_sell':lambda *_:cancel('sell'),'depth':depth}
        for name in ('cancel_buy','cancel_sell','depth'):
            complete_current_source(store,adapters,day,name,attempt);record['steps'].append(name+'_accepted')
        for name,digest in before.items():
            if store.receipt_hash(day,name)!=digest:raise ValueError('accepted source changed during recovery')
        record.update(status='accepted',source_receipts={name:store.receipt_hash(day,name) for name in SOURCES})
        if options.finalize_day:
            from release_model328_order_audits import finalize_accepted_day
            from algobench.formal_production_audit import ProductionAuditJournal
            from cleanup_wangly_s3 import Objects
            with args.shared_compute.external(4):
                merged = finish_recovery_day(store, day, attempt, started, merge=merge_day(args),
                    finalize=lambda current, date:finalize_accepted_day(current, date, shared_worker_runtime=True),
                    audit_factory=ProductionAuditJournal)
                inventory = registered_day_inventory(Objects(), store, day, attempts)
            record['merged_day'] = dict(receipt_sha256=store.receipt_hash(day, 'model328'),
                columns=len(merged['columns']), business_correctness_passed=merged['business_correctness_passed'],
                resource_passed=merged['resource_passed'], completion_timing=merged.get('completion_timing'), inventory=inventory)
    except Exception as error:
        record.update(status='failed',error_type=type(error).__name__,error=str(error));raise
    finally:
        active_error = sys.exc_info()[1]
        cleanup_errors = []
        try:
            record['resource_history']=sources.close()
            record['compute']=args.shared_compute.snapshot()
            record['scope_before_worker_shutdown']=residency()
        finally:
            for cleanup in (contexts.close, close_idle_raw_bank_workers):
                try:
                    cleanup()
                except Exception as error:
                    cleanup_errors.append(dict(type=type(error).__name__, message=str(error)))
            record['scope_after_worker_shutdown']=residency()
            record['cleanup_errors']=cleanup_errors
            if cleanup_errors:
                record['status']='failed'
            durable_json(options.receipt,record)
            if cleanup_errors and active_error is None:
                raise RuntimeError('recovery worker cleanup failed: '+repr(cleanup_errors))
    print(json.dumps(record,ensure_ascii=False),flush=True)


if __name__=='__main__':main()
