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
    for code in saved.get('range_priority_codes',()):argv.extend(['--range-priority-code',code])
    argv.extend(['--object-publication-prefix',args.object_publication_prefix,
        '--object-publication-mount',str(args.object_publication_mount)])
    return argv


def raw_recovery_mode(saved, result, revision, day):
    if saved['business_revision'] != revision or result.get('business_revision') != revision or result.get('dates') != [day]:
        raise ValueError('raw recovery requires the frozen source execution and date')
    if result.get('passed') is True:
        return 'accept_completed'
    if result.get('error_type') == 'ConnectionResetError':
        return 'resume_interrupted'
    raise ValueError('raw recovery requires completed output or interrupted readback')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root',type=Path,required=True)
    parser.add_argument('--controller-revision',required=True)
    parser.add_argument('--launch',type=Path,required=True)
    parser.add_argument('--date',required=True)
    parser.add_argument('--receipt',type=Path,required=True)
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
    from algobench.formal_model328_sources import ModelSources, publish_source
    from algobench.formal_factor_resources import observe_scope_resources
    from algobench.durable_control import durable_json
    from build_szse_model328_performance_gate import read_reference
    from run_szse_model328_factor_benchmark import complete_current_source
    from benchmark_corrected344_factors import verify_preflight_files
    from run_corrected344_factor_production import current_inputs
    native_allocation_environment(require_no_thp=True)
    scope=observe_scope_resources()
    if scope['memory_max_bytes']!=100*1024**3 or scope['cpu_cores']!=16 or scope['swap_current_bytes']:
        raise ValueError('recovery requires the accepted 16-core,100GiB,zero-swap guard')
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
    from algobench.formal_model328_sources import resource_settings
    from algobench.formal_raw_bank_startup import raw_bank_scheduler_factory, close_idle_raw_bank_workers
    from snapshot.day_pipeline import SharedCompute
    from algobench.formal_source_cpu import SourceCpuConsumer, worker_cpu_summary
    contexts=ExitStack()
    settings=resource_settings(execution['resource_configs'])
    base_factory=raw_bank_scheduler_factory()
    executor=contexts.enter_context(base_factory(settings).compute_executor_factory(
        max_workers=settings.streaming_compute_workers_after_extraction))
    args.shared_compute=SharedCompute(executor,workers=settings.streaming_compute_workers_after_extraction,
        memory_bytes=settings.streaming_memory_budget_bytes)
    def measured_factory(settings, *, telemetry_sink):
        scheduler=base_factory(settings,telemetry_sink=telemetry_sink)
        register=scheduler.register
        def register_measured(name,handler,**kwargs):
            return register(name,SourceCpuConsumer(handler),**kwargs)
        scheduler.register=register_measured
        scheduler.compute_executor_factory=args.shared_compute.borrow
        scheduler.shared_compute=args.shared_compute
        return scheduler
    sources=ModelSources(args,execution,manifest);day=options.date;attempt=args.attempt
    sources.begin(day)
    raw=store.root/'old256/runs'/day/attempt;hot=store.hot_root/'old256/runs'/day/attempt
    before={name:store.receipt_hash(day,name) for name in SOURCES if store.load(day,name) is not None}
    record=dict(schema_version='corrected344-source-day-recovery-v1',date=day,attempt=attempt,
        controller_revision=options.controller_revision,controller_sha256=hashlib.sha256(controller).hexdigest(),
        mathematical_revision=args.expected_revision,original_run_identity_sha256=store.identity_hash,
        preexisting_source_receipts=before,steps=[],performance_sample=False)
    try:
        if store.load(day,'old') is None:
            saved=publisher.read_json(raw/'effective_config.json')
            result=publisher.read_json(raw/'result.json')
            mode=raw_recovery_mode(saved,result,args.expected_revision,day)
            durable_json(options.receipt.with_name(options.receipt.stem+'-original-result.json'),result)
            import run_open5m_raw_bank as runner
            observed_tasks=[]
            def capture_cpu(date_record,tasks,settings):
                if date_record.date!=day:raise ValueError('raw recovery CPU date differs')
                observed_tasks.extend(tasks)
            def old_adapter(*_):
                if mode=='resume_interrupted':
                    runner.main(raw_resume_arguments(args,saved,sources.resources,raw,hot,day),
                        scheduler_factory=measured_factory,day_finalizer=capture_cpu)
                resumed=publisher.read_json(raw/'result.json')
                record['raw_reused_dates']=resumed.get('reused_dates',[])
                record['raw_processed_dates']=resumed.get('processed_dates',[])
                record['raw_execution_reused']=mode=='accept_completed'
                cpu_path=Path('production_days')/day/'worker_cpu.json'
                if mode=='resume_interrupted':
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
    except Exception as error:
        record.update(status='failed',error_type=type(error).__name__,error=str(error));raise
    finally:
        try:
            record['resource_history']=sources.close()
            record['compute']=args.shared_compute.snapshot()
            durable_json(options.receipt,record)
        finally:
            contexts.close()
            close_idle_raw_bank_workers()
    print(json.dumps(record,ensure_ascii=False),flush=True)


if __name__=='__main__':main()
