import json
from pathlib import Path
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import recover_corrected344_source_day as recovery
import run_open5m_raw_bank as raw_runner


@pytest.mark.parametrize('independent_scope', [False, True])
def test_resume_arguments_preserve_frozen_scheduler_and_stock_priority(monkeypatch, tmp_path,independent_scope):
    root = Path(__file__).resolve().parents[2]
    resources = json.loads((root / '因子/algobench/configs/szse_model328_resources_speed_v6.json').read_text())
    saved = dict(base_config=dict(path='base.yaml'), feature_manifest=dict(path='scope.json'),
        runtime=dict(path='runtime.json'), quote_tick_validation_root='quotes',
        scratch_root='scratch', range_priority_codes=['300059', '000001'])
    if independent_scope:
        saved['production_scope']=dict(path=str(tmp_path/'production-scope.json'),file_sha256='a'*64)
    day='2026-07-02' if independent_scope else '2024-07-31'
    args = SimpleNamespace(expected_revision='frozen', object_publication_prefix='alias/bucket',
        object_publication_mount=tmp_path / 'mount')
    monkeypatch.setattr(raw_runner, 'run', lambda parsed: parsed)
    parsed = raw_runner.main(recovery.raw_resume_arguments(args, saved, resources,
        tmp_path / 'raw', tmp_path / 'hot', day))
    assert parsed.resume and parsed.date == day
    assert parsed.production_scope==(tmp_path/'production-scope.json' if independent_scope else None)
    assert parsed.production_scope_sha256==('a'*64 if independent_scope else None)
    assert parsed.expected_revision == 'frozen'
    assert parsed.range_priority_code == saved['range_priority_codes']
    assert parsed.compute_workers == parsed.compute_workers_after_extraction == 16
    assert parsed.compute_memory_budget_gib * 1024**3 == resources['scheduler']['streaming_memory_budget_bytes']
    assert parsed.parser_threads == resources['scheduler']['parser_threads_per_stream']
    assert parsed.order_audit_storage == resources['order_audit_storage']
    assert parsed.stock_scoring_mode == resources['stock_scoring_mode']
    assert parsed.streaming_day_bucket_bytes == resources['streaming_day_bucket_bytes']
    assert parsed.local_spool_root == tmp_path / 'hot/spool'


def test_production_arguments_keep_existing_business_attempt(tmp_path):
    script = str(tmp_path / 'scripts/run_corrected344_factor_production.py')
    argv = ['python', script, 'run', '--method', 'v3', '--resume-existing']
    for name in ('input-preflight', 'resource-config', 'output-root', 'hot-root', 'scratch-root', 'object-publication-mount'):
        argv.extend(['--' + name, name])
    argv.extend(['--attempt', 'production-r07', '--expected-revision', 'frozen',
        '--object-publication-prefix', 'alias/bucket'])
    args = recovery.production_arguments(argv, tmp_path)
    assert args.attempt == 'production-r07' and args.expected_revision == 'frozen'
    assert args.input_preflight == Path('input-preflight')
    with pytest.raises(ValueError):
        recovery.production_arguments(argv, tmp_path / 'different-checkout')


def test_completed_unsigned_output_is_accepted_without_recomputing():
    saved = dict(business_revision='frozen')
    result = dict(business_revision='frozen', dates=['2024-07-31'], passed=True)
    assert recovery.raw_recovery_mode(saved, result, 'frozen', '2024-07-31') == 'accept_completed'
    result.update(passed=False, error_type='ConnectionResetError')
    assert recovery.raw_recovery_mode(saved, result, 'frozen', '2024-07-31') == 'resume_interrupted'
    result['error_type'] = 'ValueError'
    with pytest.raises(ValueError):
        recovery.raw_recovery_mode(saved, result, 'frozen', '2024-07-31')
    result['passed'] = True
    with pytest.raises(ValueError):
        recovery.raw_recovery_mode(saved, result, 'different', '2024-07-31')


def guard_rebuild_case():
    command = ['python', 'run_guarded.py', '--name', 'production-r11', '--', 'python', 'production.py', 'run']
    launch = dict(revision='frozen', commands=[command], guard_scope_prefix='guard-production-r11-')
    guard = dict(argv=command[command.index('--')+1:], git_revision='frozen', killed_by_guard=True,
        termination_reason='memory_max_guard_cleanup', scope_empty_after_cleanup=True,
        scope_unit='guard-production-r11-owned.scope', memory_max='100G',
        scope_memory_peak_bytes=100*1024**3, scope=dict(events_delta=dict(max=5, oom=0, oom_kill=0)))
    return guard, launch


def test_guard_rebuild_requires_the_owned_terminated_memory_scope():
    guard, launch = guard_rebuild_case()
    recovery.validate_guard_rebuild(guard, launch, expected_revision='frozen')


@pytest.mark.parametrize('change', [
    {'git_revision': 'different'}, {'argv': ['other']}, {'scope_empty_after_cleanup': False},
    {'killed_by_guard': False}, {'termination_reason': 'watchdog'}, {'memory_max': '128G'},
    {'scope_unit': 'guard-unrelated-owned.scope'}, {'scope': {'events_delta': {'max': 0, 'oom': 0, 'oom_kill': 0}}},
])
def test_guard_rebuild_rejects_unrelated_or_live_execution(change):
    guard, launch = guard_rebuild_case()
    guard.update(change)
    with pytest.raises(ValueError):
        recovery.validate_guard_rebuild(guard, launch, expected_revision='frozen')


def test_recovery_memory_budget_is_an_additional_bound():
    resources = {'scheduler': {'streaming_memory_budget_bytes': 80*1024**3}}
    assert recovery.recovery_memory_budget(resources, None) == 80*1024**3
    assert recovery.recovery_memory_budget(resources, 40) == 40*1024**3
    for invalid in (0, -1, 81, True, 2.5):
        with pytest.raises(ValueError):
            recovery.recovery_memory_budget(resources, invalid)


def test_recovery_capacity_separates_signed_credit_from_unsigned_temporary_bytes():
    values = dict(account_bytes=100, quota_bytes=500, baseline=200, completed_retained=40,
        unsigned_retained=10, envelope=100, temporary=20, reserve=30)
    assert recovery.recovery_capacity(**values)['planned_peak_bytes'] == 350
    assert recovery.recovery_capacity(**{**values, 'account_bytes': 400})['planned_peak_bytes'] == 500
    assert recovery.recovery_capacity(**{**values, 'completed_retained': 100})['planned_peak_bytes'] == 350
    for changes in ({'unsigned_retained': 21}, {'completed_retained': 101}, {'account_bytes': 401}):
        with pytest.raises(ValueError):
            recovery.recovery_capacity(**{**values, **changes})


def test_additional_admission_preserves_the_matching_source_ledger_and_releases_leases():
    release, completed = threading.Event(), threading.Event()
    with ThreadPoolExecutor(max_workers=2) as executor:
        shared = recovery.bounded_recovery_compute(executor, workers=2, source_bytes=80, admission_bytes=40)
        first = shared.try_submit(30, lambda:release.wait(2))
        first.add_done_callback(lambda _:completed.set())
        assert shared.workers == 2 and shared.memory_bytes == 80
        assert shared.try_submit(20, lambda:None) is None
        with pytest.raises(ValueError):
            shared.try_submit(41, lambda:None)
        release.set()
        first.result(timeout=2)
        assert completed.wait(2)
        assert shared.try_submit(20, lambda:7).result(timeout=2) == 7
        state = shared.snapshot()
        assert state['memory_budget_bytes'] == 80
        assert state['recovery_admission']['memory_budget_bytes'] == 40
        assert state['recovery_admission']['peak_reserved_bytes'] <= 40


def test_additional_admission_releases_failed_stock_reservations():
    def failed():
        raise RuntimeError('stock failed')
    completed = threading.Event()
    with ThreadPoolExecutor(max_workers=2) as executor:
        shared = recovery.bounded_recovery_compute(executor, workers=2, source_bytes=80, admission_bytes=40)
        future = shared.try_submit(30, failed)
        future.add_done_callback(lambda _:completed.set())
        with pytest.raises(RuntimeError, match='stock failed'):
            future.result(timeout=2)
        assert completed.wait(2)
        state = shared.snapshot()
        assert state['active_tasks'] == state['reserved_bytes'] == 0
        assert state['recovery_admission']['active_tasks'] == state['recovery_admission']['reserved_bytes'] == 0


def test_recovery_admission_shares_stock_and_child_cpu_and_memory_leases(tmp_path):
    from snapshot.resource_ledger import ResourceLedger
    ledger = ResourceLedger(str(tmp_path/'ledger'), 3, 80)
    release = threading.Event()
    with ThreadPoolExecutor(max_workers=3) as executor:
        shared = recovery.bounded_recovery_compute(executor, workers=3, source_bytes=80,
            admission_bytes=40, resource_ledger=ledger)
        future = shared.try_submit(30, lambda:release.wait(3))
        try:
            assert ledger.snapshot()['active_slots'] == 1
            with ledger.child_admission() as token:
                children = ledger.acquire(2, 20, label='children', allow_fewer=True, admission_token=token)
                assert children is not None and children.slots == 2
            try:
                assert ledger.snapshot()['active_slots'] == 3
                assert shared.try_submit(5, lambda:None) is None
                assert ledger.snapshot()['reserved_bytes'] == 70
            finally:
                children.release()
        finally:
            release.set()
        future.result(timeout=3)
    assert ledger.snapshot()['active_slots'] == ledger.snapshot()['reserved_bytes'] == 0


@pytest.mark.parametrize('admission_bytes',[10,20])
def test_streaming_backfills_with_the_actual_admission_budget(admission_bytes):
    import pandas as pd
    from snapshot.query_plan import QueryPlan,RawCodeFrames
    from snapshot.scheduler import ConsumerOutput,DailyScheduler,ResourceQuota,SchedulerSettings
    small_started=threading.Event();observed=[];mutex=threading.Lock()
    active=peak=0
    def loader(plan,**kwargs):
        for code,rows in [('000001',7),('000002',6),('000003',3)]:
            yield RawCodeFrames(date=plan.date,code=code,order=pd.DataFrame({'seq':range(rows)}),
                trade=pd.DataFrame(),cancel=pd.DataFrame())
    def consume(item):
        nonlocal active,peak
        with mutex:
            active+=item.input_rows;peak=max(peak,active)
        try:
            if item.code=='000001':observed.append(small_started.wait(2))
            if item.code=='000003':small_started.set()
            return ConsumerOutput()
        finally:
            with mutex:active-=item.input_rows
    with ThreadPoolExecutor(max_workers=3) as pool:
        shared=recovery.bounded_recovery_compute(pool,workers=3,source_bytes=20,
            admission_bytes=admission_bytes)
        settings=SchedulerSettings(ResourceQuota(4,64),compute_workers=3,compute_queue_depth=4,
            parser_threads_per_stream=1,streaming_priority_lookahead=3,
            streaming_memory_budget_bytes=20,streaming_memory_bytes_per_input_row=1)
        scheduler=DailyScheduler(settings,streaming_loader=loader,shared_compute=shared)
        scheduler.register('stock',consume)
        result=scheduler._consume_code_stream(QueryPlan.create('2024-01-02',['000001','000002','000003'],
            table_parallelism=3),compute_executor=shared,admission=shared,failure_path=None,progress_path=None)
    assert observed==[True], 'fitting small stock must run before the large reservation is released'
    assert peak<=admission_bytes and active==0
    assert len(result.consume.records)==3 and all(row.status=='done' for row in result.consume.records)


def test_raw_guard_interruption_requires_a_verified_frozen_guard():
    saved = {'business_revision': 'frozen'}
    assert recovery.raw_recovery_mode(saved, None, 'frozen', '2026-01-08',
        guard_verified=True) == 'resume_guard_interrupted'
    with pytest.raises(ValueError):
        recovery.raw_recovery_mode(saved, None, 'frozen', '2026-01-08')
    with pytest.raises(ValueError):
        recovery.raw_recovery_mode(saved, None, 'different', '2026-01-08', guard_verified=True)
    with pytest.raises(ValueError):
        recovery.raw_recovery_mode(saved, {'business_revision': 'frozen', 'dates': ['2026-01-08'],
            'error_type': 'ValueError'}, 'frozen', '2026-01-08', guard_verified=True)


@pytest.mark.parametrize('accepted', ['old', 'cancel_buy', 'cancel_sell', 'depth', 'model328'])
def test_rebuild_refuses_any_existing_signed_source(accepted):
    store = SimpleNamespace(load=lambda day, source: {'status': 'accepted'} if source == accepted else None)
    with pytest.raises(ValueError):
        recovery.require_unsigned_day(store, '2026-01-08')


def test_signed_recovery_finishes_canonical_audit_without_recomputing_or_replacing_panel():
    calls = []
    merged = dict(source_receipts={'old':'signed'}, business_correctness_passed=True, resource_passed=True)
    store = SimpleNamespace(identity=dict(canonical_dates=['first','second']), load=lambda *_:merged)
    class Journal:
        def __init__(self, current):
            assert current is store
            self.days = []
        def record(self, day):
            assert day == store.identity['canonical_dates'][len(self.days)]
            self.days.append(day)
            calls.append(('audit', day))
    def merge(*args):
        pytest.fail('signed calculation must not merge or recompute')
    result = recovery.finish_recovery_day(store, 'second', 'existing', 0, merge=merge,
        finalize=lambda current, day:calls.append(('finalize', day)), audit_factory=Journal)
    assert result is merged
    assert calls == [('finalize','second'),('audit','first'),('audit','second')]


def test_completed_execution_requires_all_signed_sources_and_finished_model():
    hashes = dict(old='old',cancel_buy='buy',cancel_sell='sell',depth='depth')
    receipt = dict(status='failed',error_type='ValueError',
        error='production audit dates must advance once in canonical order', mathematical_revision='frozen',
        original_run_identity_sha256='identity', source_receipts=hashes)
    merged = dict(business_correctness_passed=True,resource_passed=True,source_receipts=hashes,
        completion_timing=dict(finalization_pending=False))
    assert recovery.completed_source_execution(receipt,merged,hashes,revision='frozen',identity='identity') is receipt
    for current in (None, {**merged,'source_receipts':{}}, {**merged,'completion_timing':{'finalization_pending':True}}):
        with pytest.raises(ValueError):
            recovery.completed_source_execution(receipt,current,hashes,revision='frozen',identity='identity')
