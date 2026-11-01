from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import sys
import threading
import weakref
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import recover_corrected344_source_day as recovery
import resume_corrected344_bounded as bounded
import run_corrected344_factor_production as production


def test_large_stock_waits_before_dispatch_while_small_stock_finishes(tmp_path):
    import json
    import pandas as pd
    from snapshot.query_plan import QueryPlan, RawCodeFrames
    from snapshot.scheduler import ConsumerOutput, DailyScheduler, ResourceQuota, SchedulerSettings

    small_started = threading.Event()
    heavy_lock = threading.Lock()
    observed = []
    config = tmp_path/'resources.json'
    config.write_text(json.dumps(dict(production_pair_sharding=dict(enabled=True,
        serialize_heavy_stocks=True, minimum_input_rows=6),
        scheduler=dict(streaming_memory_bytes_per_input_row=1024**3))))
    module = SimpleNamespace(SharedCompute=object())

    def loader(plan, **kwargs):
        for code, rows in [('000001', 7), ('000002', 6), ('000003', 3)]:
            yield RawCodeFrames(date=plan.date, code=code,
                order=pd.DataFrame({'seq':range(rows)}), trade=pd.DataFrame(), cancel=pd.DataFrame())

    def consume(item):
        if item.input_rows >= 6:
            with heavy_lock:
                if item.code == '000001':
                    observed.append(small_started.wait(2))
        else:
            small_started.set()
        return ConsumerOutput()

    def original(args, identity, manifest, store, dates, **kwargs):
        with ThreadPoolExecutor(max_workers=2) as pool:
            shared = module.SharedCompute(pool, workers=2, memory_bytes=80*1024**3)
            scheduler = DailyScheduler(SchedulerSettings(ResourceQuota(4, 100),
                compute_workers=2, compute_queue_depth=4, parser_threads_per_stream=1,
                streaming_priority_lookahead=3, streaming_memory_budget_bytes=80*1024**3,
                streaming_memory_bytes_per_input_row=1024**3), streaming_loader=loader,
                shared_compute=shared)
            scheduler.register('stock', consume)
            result = scheduler._consume_code_stream(QueryPlan.create(dates[0],
                ['000001','000002','000003'], table_parallelism=3), compute_executor=shared,
                admission=shared, failure_path=None, progress_path=None)
            yield SimpleNamespace(result=result, shared=shared)

    module.collect_factor_days = original
    with bounded.bounded_day_collection(module, recovery.bounded_recovery_compute, lambda *_:None):
        works = list(module.collect_factor_days(SimpleNamespace(resource_config=config), None,
            None, None, ['2026-07-03'], overlap_days=1))
    assert observed == [True], '普通股票应越过等待中的重股，在首只重股结束前完成'
    records = works[0].result.consume.records
    assert len(records) == 3 and all(row.status == 'done' for row in records)
    state = works[0].shared.snapshot()
    assert state['peak_large_tasks'] == 1 and state['active_large_tasks'] == 0


def test_canonical_finalization_keeps_its_pool_until_the_next_day():
    pools, observed, intervals = [], [], []
    module = SimpleNamespace(SharedCompute=object())

    def original(args, identity, manifest, store, dates, *, overlap_days, **kwargs):
        assert overlap_days == 1 and len(dates) == 1
        assert all(pool._shutdown for pool in pools)
        with ThreadPoolExecutor(max_workers=2) as executor:
            pools.append(executor)
            shared = module.SharedCompute(executor, workers=2, memory_bytes=80*1024**3)
            value = shared.try_submit(1, lambda:dates[0]).result()
            intervals.append(('collected', value))
            yield SimpleNamespace(day=value, executor=executor, shared_compute=shared)
            intervals.append(('finalized', value))

    module.collect_factor_days = original
    previous_compute = module.SharedCompute
    with bounded.bounded_day_collection(module, recovery.bounded_recovery_compute,
            lambda phase, day:observed.append((phase, day))):
        for work in module.collect_factor_days(None, None, None, None, ['a', 'b'], overlap_days=2):
            assert not work.executor._shutdown
            assert work.shared_compute.memory_bytes == 80*1024**3
            assert work.shared_compute.snapshot()['recovery_admission']['memory_budget_bytes'] == 40*1024**3
            with work.shared_compute.external(2):
                intervals.append(('signing', work.day))
    assert all(pool._shutdown for pool in pools)
    assert intervals == [(phase, day) for day in ('a', 'b') for phase in ('collected', 'signing', 'finalized')]
    assert observed == [(phase, day) for day in ('a', 'b') for phase in ('before_day', 'after_worker_shutdown')]
    assert module.collect_factor_days is original and module.SharedCompute is previous_compute


def test_bounded_epoch_advances_a_later_day_during_a_tail_and_recycles_its_pool():
    import threading
    from algobench.formal_factor_day_overlap import CanonicalFactorPipeline
    release, later = threading.Event(), threading.Event()
    batches, pools = [], []
    module = SimpleNamespace(SharedCompute=object())
    def original(args, identity, manifest, store, dates, *, overlap_days, **kwargs):
        assert all(pool._shutdown for pool in pools)
        batches.append(list(dates))
        pipeline = CanonicalFactorPipeline(max_days=overlap_days)
        with ThreadPoolExecutor(max_workers=2) as pool:
            pools.append(pool)
            def work(day, tail):
                tail()
                if day == 'a':assert release.wait(3)
                if day == 'b':later.set()
                return SimpleNamespace(day=day, args=SimpleNamespace())
            for result in pipeline.map(dates,work):yield result.value
    module.collect_factor_days = original
    with bounded.bounded_day_collection(module,recovery.bounded_recovery_compute,lambda *_:None,
            max_days=2,pool_days=2):
        stream = module.collect_factor_days(None,None,None,None,['a','b','c','d'],overlap_days=2)
        with ThreadPoolExecutor(max_workers=1) as consumer:
            first = consumer.submit(next,stream)
            try:
                assert later.wait(2)
                assert not first.done()
            finally:release.set()
            assert first.result(timeout=3).day == 'a'
            assert [row.day for row in stream] == ['b','c','d']
    assert batches == [['a','b'],['c','d']] and all(pool._shutdown for pool in pools)


def test_failed_finalization_closes_the_current_pool_and_restores_the_entry():
    closed = []

    def original(*args, **kwargs):
        try:
            yield 'a'
        finally:
            closed.append(True)

    module = SimpleNamespace(collect_factor_days=original, SharedCompute=object())
    with pytest.raises(RuntimeError, match='signing failed'):
        with bounded.bounded_day_collection(module, recovery.bounded_recovery_compute, lambda *_:None):
            iterator = module.collect_factor_days(None, None, None, None, ['a', 'b'], overlap_days=2)
            try:
                assert next(iterator) == 'a'
                raise RuntimeError('signing failed')
            finally:
                iterator.close()
    assert closed == [True] and module.collect_factor_days is original


def test_finalized_source_objects_are_released_before_the_next_day():
    references, signed, observed = {}, [], []

    class Source:
        def __init__(self, args, day):
            self.args, self.day = args, day
            self.payload = bytearray(16384)
            self.references = [self]

    def original(args, identity, manifest, store, dates, **kwargs):
        day_args = SimpleNamespace()
        source = Source(day_args, dates[0])
        day_args._model_sources = source
        references[dates[0]] = weakref.ref(source)
        yield SimpleNamespace(args=day_args)

    def observe(phase, day):
        if phase == 'after_worker_shutdown':
            assert references[day]() is None
            observed.append(day)

    module = SimpleNamespace(collect_factor_days=original, SharedCompute=object())
    with bounded.bounded_day_collection(module, recovery.bounded_recovery_compute, observe):
        for work in module.collect_factor_days(None, None, None, None, ['a', 'b', 'c'], overlap_days=2):
            signed.append(work.args._model_sources.day)
    assert signed == observed == ['a', 'b', 'c']


def test_teardown_failure_preserves_source_state_for_error_handling():
    source = object()
    day_args = SimpleNamespace(_model_sources=source)

    def original(*args, **kwargs):
        yield SimpleNamespace(args=day_args)
        raise RuntimeError('worker teardown failed')

    module = SimpleNamespace(collect_factor_days=original, SharedCompute=object())
    with pytest.raises(RuntimeError, match='worker teardown failed'):
        with bounded.bounded_day_collection(module, recovery.bounded_recovery_compute, lambda *_:None):
            list(module.collect_factor_days(None, None, None, None, ['a'], overlap_days=2))
    assert day_args._model_sources is source
    assert module.collect_factor_days is original


def qualification():
    launch = dict(controller_revision='control', controller_sha256='sha')
    receipt = dict(date='2026-01-08', status='accepted', mathematical_revision='frozen',
        original_run_identity_sha256='identity', **launch,
        compute=dict(workers=16, memory_budget_bytes=80*1024**3,
            recovery_admission=dict(memory_budget_bytes=40*1024**3)),
        merged_day=dict(columns=344, business_correctness_passed=True, resource_passed=True),
        cleanup_errors=[], scope_after_worker_shutdown=dict(cpu_cores=16, memory_max_bytes=100*1024**3,
            memory_peak_bytes=50*1024**3, swap_current_bytes=0, events=dict(max=0, oom=0, oom_kill=0)))
    return receipt, launch, dict(exit_codes=[0])


def test_qualification_requires_actual_accepted_single_day():
    receipt, launch, exit_record = qualification()
    assert bounded.validate_qualification(receipt, launch, exit_record,
        expected_revision='frozen', identity_sha256='identity') == '2026-01-08'


def test_audit_completion_preserves_the_original_calculation_resource_measurement():
    receipt, launch, exit_record = qualification()
    receipt['source_execution'] = deepcopy(receipt)
    receipt['compute'] = dict(workers=16, memory_budget_bytes=80*1024**3, active_tasks=0)
    receipt['scope_after_worker_shutdown'] = dict(memory_peak_bytes=1024)
    assert bounded.validate_qualification(receipt, launch, exit_record,
        expected_revision='frozen', identity_sha256='identity') == '2026-01-08'
    receipt['source_execution']['scope_after_worker_shutdown']['events']['max'] = 1
    with pytest.raises(ValueError):
        bounded.validate_qualification(receipt, launch, exit_record,
            expected_revision='frozen', identity_sha256='identity')


def test_retained_coverage_and_remaining_envelope_survive_partial_revalidation():
    capacity = bounded.retained_capacity(production.capacity, retained=32_000_000_000,
        daily_bytes=31_999_000_000, completed=490)
    account = dict(size=296_000_000_000, details=dict(quota=dict(quota=500_000_000_000)))
    value = capacity(account, baseline=410_773_425_621, retained=100_000_000,
        completed=2, daily_bytes=99_000_000, total=601)
    assert value['retained_task_bytes'] == 32_000_000_000 and value['completed_dates'] == 490
    assert value['planned_peak_bytes'] == 498_773_425_621
    assert value['projected_retained_bytes'] < 60_000_000_000
    account['size'] = 499_000_000_000
    with pytest.raises(ValueError, match='account capacity'):
        capacity(account, baseline=410_773_425_621, retained=100_000_000)


@pytest.mark.parametrize('path,value', [
    (('status',), 'failed'), (('mathematical_revision',), 'other'),
    (('original_run_identity_sha256',), 'other'), (('controller_sha256',), 'other'),
    (('compute', 'recovery_admission', 'memory_budget_bytes'), 80*1024**3),
    (('compute', 'memory_budget_bytes'), 40*1024**3), (('compute', 'workers'), 32),
    (('merged_day', 'business_correctness_passed'), False), (('merged_day', 'columns'), 343),
    (('merged_day', 'resource_passed'), False), (('cleanup_errors',), ['still alive']),
    (('scope_after_worker_shutdown', 'events', 'max'), 1),
    (('scope_after_worker_shutdown', 'events', 'max'), None),
    (('scope_after_worker_shutdown', 'swap_current_bytes'), 1),
    (('scope_after_worker_shutdown', 'memory_peak_bytes'), 100*1024**3),
])
def test_failed_resource_or_identity_qualification_is_rejected(path, value):
    receipt, launch, exit_record = deepcopy(qualification())
    target = receipt
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValueError):
        bounded.validate_qualification(receipt, launch, exit_record,
            expected_revision='frozen', identity_sha256='identity')
