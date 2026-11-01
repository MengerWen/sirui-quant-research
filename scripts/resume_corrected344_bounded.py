"""沿用冻结生产入口，以有界工作池和附加字节准入续算缺口。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import datetime
import gc
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys


@contextmanager
def bounded_day_collection(module, compute_factory, observe, *, max_days=1, pool_days=1):
    """保留逐日签收，并在有界日期批次后关闭共享工作池。"""
    if (type(max_days) is not int or max_days not in (1, 2)
            or type(pool_days) is not int or not max_days <= pool_days <= 8):
        raise ValueError('有界工作池要求一至两日在途，且批次最多八日')
    original_collect, original_compute = module.collect_factor_days, module.SharedCompute
    dispatch_limits = {}

    def compute(executor, *, workers, memory_bytes, resource_ledger=None):
        return compute_factory(executor, workers=workers, source_bytes=memory_bytes,
            admission_bytes=40*1024**3,
            **dispatch_limits,
            **(dict(resource_ledger=resource_ledger) if resource_ledger is not None else {}))

    def collect(args, identity, manifest, store, dates, *, overlap_days, **kwargs):
        resource_path = getattr(args, 'resource_config', None)
        resources = json.loads(Path(resource_path).read_text()) if resource_path is not None else {}
        shards = resources.get('production_pair_sharding', {})
        if shards.get('enabled') and shards.get('serialize_heavy_stocks'):
            rows = shards['minimum_input_rows']
            row_bytes = resources['scheduler']['streaming_memory_bytes_per_input_row']
            if type(rows) is not int or rows <= 0 or type(row_bytes) is not int or row_bytes <= 0:
                raise ValueError('重股派发需要正整数输入行门槛和每行字节预算')
            dispatch_limits['large_task_bytes'] = rows*row_bytes
        else:
            dispatch_limits.clear()
        dates = list(dates)
        for offset in range(0, len(dates), pool_days):
            batch = dates[offset:offset+pool_days]
            observe('before_day', batch[0])
            iterator = original_collect(args, identity, manifest, store, batch,
                overlap_days=min(max_days,len(batch)), **kwargs)
            collected = []
            completed = False
            try:
                for current in iterator:
                    collected.append(current)
                    yield current
                completed = True
            finally:
                iterator.close()
                if completed:
                    for current in collected:
                        day_args = getattr(current, 'args', None)
                        if day_args is not None and hasattr(day_args, '_model_sources'):
                            del day_args._model_sources
                    gc.collect()
                collected.clear()
                observe('after_worker_shutdown', batch[-1])

    module.SharedCompute, module.collect_factor_days = compute, collect
    try:
        yield
    finally:
        module.collect_factor_days, module.SharedCompute = original_collect, original_compute


def validate_qualification(receipt, launch, exit_record, *, expected_revision, identity_sha256):
    merged = receipt.get('merged_day', {})
    measured = receipt.get('source_execution', receipt)
    after = measured.get('scope_after_worker_shutdown', {})
    events = after.get('events', {})
    if (exit_record.get('exit_codes') != [0] or receipt.get('status') != 'accepted'
            or receipt.get('mathematical_revision') != expected_revision
            or receipt.get('original_run_identity_sha256') != identity_sha256
            or receipt.get('controller_revision') != launch.get('controller_revision')
            or receipt.get('controller_sha256') != launch.get('controller_sha256')
            or measured.get('mathematical_revision') != expected_revision
            or measured.get('original_run_identity_sha256') != identity_sha256
            or measured.get('compute', {}).get('workers') != 16
            or measured.get('compute', {}).get('memory_budget_bytes') != 80*1024**3
            or measured.get('compute', {}).get('recovery_admission', {}).get('memory_budget_bytes') != 40*1024**3
            or merged.get('columns') != 344 or merged.get('business_correctness_passed') is not True
            or merged.get('resource_passed') is not True or receipt.get('cleanup_errors') != []
            or measured.get('cleanup_errors') != []
            or after.get('memory_max_bytes') != 100*1024**3
            or after.get('cpu_cores') != 16
            or not 0 < after.get('memory_peak_bytes', 0) < 100*1024**3
            or any(events.get(name) != 0 for name in ('max', 'oom', 'oom_kill'))
            or after.get('swap_current_bytes') != 0):
        raise ValueError('bounded continuation requires accepted single-day resource qualifications')
    return receipt['date']


def retained_capacity(original, *, retained, daily_bytes, completed):
    """已有留存覆盖不随本轮核验计数归零，并始终预留剩余成果包络。"""
    if not 0 <= daily_bytes <= retained or completed <= 0:
        raise ValueError('bounded continuation retained coverage differs')

    def capacity(account, **kwargs):
        kwargs['retained'] = max(retained, kwargs['retained'])
        kwargs['daily_bytes'] = max(daily_bytes, kwargs.get('daily_bytes', 0))
        kwargs['completed'] = max(completed, kwargs.get('completed', 0))
        kwargs['reserve_full_run'] = False
        kwargs['reserve_remaining'] = True
        value = original(account, **kwargs)
        value['retained_coverage_floor_dates'] = completed
        return value
    return capacity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--controller-revision', required=True)
    parser.add_argument('--compute-helper', type=Path, required=True)
    parser.add_argument('--compute-helper-revision', required=True)
    parser.add_argument('--launch', type=Path, required=True)
    parser.add_argument('--qualification-launch', type=Path, action='append', required=True)
    parser.add_argument('--journal', type=Path, required=True)
    parser.add_argument('--checkpoint-sha256', required=True)
    options = parser.parse_args()
    root = options.source_root.resolve()

    def git(*args):
        return subprocess.check_output(['git', '-C', str(root), *args])

    def published(path, revision, relative):
        blob = git('show', revision+':'+relative)
        if path.read_bytes() != blob:
            raise ValueError('bounded controller differs from its published Git blob')
        return hashlib.sha256(blob).hexdigest()

    controller_sha = published(Path(__file__), options.controller_revision, 'scripts/resume_corrected344_bounded.py')
    helper_sha = published(options.compute_helper, options.compute_helper_revision, 'scripts/recover_corrected344_source_day.py')
    launch = json.loads(options.launch.read_text())
    revision = launch['revision']
    if (git('rev-parse', 'HEAD').decode().strip() != revision
            or git('branch', '--show-current').decode().strip() != 'main'
            or git('status', '--porcelain=v1', '--untracked-files=all')):
        raise ValueError('bounded continuation requires the unchanged clean source checkout')
    spec = importlib.util.spec_from_file_location('bounded_source_recovery', options.compute_helper)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    for relative in ('scripts', '因子/algobench/src', 'lv2_snapshot_workspace/src'):
        sys.path.insert(0, str(root/relative))
    import algobench.formal_factor_day_pipeline as pipeline
    from algobench.formal_factor_resources import observe_scope_resources
    from algobench.formal_raw_bank_startup import object_publication_settings
    from algobench.formal_model328_manifest import content_hash
    from cleanup_calibration_storage import no_references
    import run_corrected344_factor_production as production

    command = launch['commands'][-1]
    marker = str(root/'scripts/run_corrected344_factor_production.py')
    args = helper.production_arguments(command, root)
    publisher = object_publication_settings(args)
    identity = publisher.read_json(args.output_root/'run_identity.json')
    identity_sha = content_hash(identity)
    qualified = []
    qualification_inventory = []
    for path in options.qualification_launch:
        current = json.loads(path.read_text())
        receipt = json.loads(Path(current['receipt']).read_text())
        exit_record = json.loads(Path(current['exit_path']).read_text())
        qualified.append(validate_qualification(receipt, current, exit_record,
            expected_revision=revision, identity_sha256=identity_sha))
        qualification_inventory.append(receipt['merged_day']['inventory']['bytes'])
    if sorted(qualified) != ['2026-01-08', '2026-01-09']:
        raise ValueError('bounded continuation requires both interrupted dates to be qualified')
    if hashlib.sha256(args.input_preflight.read_bytes()).hexdigest() != launch['preflight_sha256']:
        raise ValueError('bounded continuation preflight changed')
    checkpoint_raw = (args.state_root/'progress-before-memory-recovery.json').read_bytes()
    if hashlib.sha256(checkpoint_raw).hexdigest() != options.checkpoint_sha256:
        raise ValueError('bounded continuation retained checkpoint changed')
    checkpoint = json.loads(checkpoint_raw)
    retained_dates = checkpoint['accepted_dates'] + sorted(qualified)
    if (checkpoint['revision'] != revision or checkpoint['output_root'] != str(args.output_root)
            or checkpoint['attempt'] != args.attempt
            or retained_dates != identity['canonical_dates'][:len(retained_dates)]):
        raise ValueError('bounded continuation retained coverage identity differs')
    retained = checkpoint['retained_bytes'] + sum(qualification_inventory)
    daily_bytes = retained-checkpoint['global_inventory']['bytes']
    original_capacity = production.capacity
    production.capacity = retained_capacity(original_capacity, retained=retained,
        daily_bytes=daily_bytes, completed=len(retained_dates))
    no_references([args.output_root, args.hot_root])
    options.journal.parent.mkdir(parents=True, exist_ok=True)
    journal = options.journal.open('x', encoding='utf-8')

    def record(value):
        journal.write(json.dumps(dict(utc=datetime.datetime.now(datetime.timezone.utc).isoformat(), **value),
            ensure_ascii=False)+'\n')
        journal.flush()

    def observe(phase, day):
        value = observe_scope_resources()
        folder = Path(value['scope'])
        stats = dict(row.split() for row in (folder/'memory.stat').read_text().splitlines())
        value['memory_current_bytes'] = int((folder/'memory.current').read_text())
        value['memory_stat'] = {key:int(stats[key]) for key in ('anon', 'file', 'shmem', 'slab')}
        record(dict(event=phase, date=day, resources=value))

    record(dict(event='bounded_continuation', mathematical_revision=revision,
        controller_revision=options.controller_revision, controller_sha256=controller_sha,
        compute_helper_revision=options.compute_helper_revision, compute_helper_sha256=helper_sha,
        original_run_identity_sha256=identity_sha, source_memory_budget_bytes=80*1024**3,
        additional_admission_bytes=40*1024**3, actual_in_flight_dates=1,
        worker_pool_lifetime='one canonical date through finalization', qualified_dates=qualified,
        retained_coverage_floor_dates=len(retained_dates), retained_coverage_floor_bytes=retained,
        checkpoint_sha256=options.checkpoint_sha256))
    previous_argv = sys.argv
    try:
        sys.argv = [marker, *command[command.index(marker)+1:]]
        with bounded_day_collection(pipeline, helper.bounded_recovery_compute, observe):
            result = production.main()
        record(dict(event='exit', exit_code=result))
        return result
    except BaseException as error:
        record(dict(event='failed', error_type=type(error).__name__, error=str(error)))
        raise
    finally:
        sys.argv = previous_argv
        production.capacity = original_capacity
        journal.close()


if __name__ == '__main__':
    raise SystemExit(main())
