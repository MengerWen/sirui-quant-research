import importlib.util
import sys
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[1] / 'run_sse_public340_factor_production.py'
spec = importlib.util.spec_from_file_location('sse_production_test_entry',PATH)
entry = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = entry
spec.loader.exec_module(entry)


@pytest.mark.parametrize('upstream, fixed, admitted', [
    (None, None, True), ('a' * 64, 'a' * 64, True), ('a' * 64, None, False),
    ('a' * 64, 'b' * 64, False),
])
def test_interval_parameters_require_the_signed_fixed_stage_inputs(tmp_path, upstream, fixed, admitted):
    complete_path = tmp_path / 'COMPLETE.json'
    runtime_path = tmp_path / 'runtime_parameters.json'
    day = '2024-10-29'
    identity = dict(timing_only=True, dates=[day], engineering_kernel=upstream, fixed_f40_inputs=fixed)
    identity['content_sha256'] = entry.content_hash(identity)
    complete = dict(schema_version='sse-public340-calibration-complete-v1', dates=[day], timing_only=True,
        engineering_kernel_used_for_second_pass=upstream, acceptance=dict(passed=True),
        identity_sha256=identity['content_sha256'], runtime=dict(path=str(runtime_path), sha256='c' * 64))
    complete['content_sha256'] = entry.content_hash(complete)

    class Store:
        def read_json(self, path, *, with_sha256=False):
            if with_sha256:
                assert path == complete_path
                return complete, 'd' * 64
            assert path == tmp_path / 'run_identity.json'
            return identity

    if admitted:
        assert entry.interval_runtime_reference(Store(), complete_path, 'd' * 64, [day]) == (runtime_path, 'c' * 64, upstream)
    else:
        with pytest.raises(ValueError, match='未绑定固定上游'):
            entry.interval_runtime_reference(Store(), complete_path, 'd' * 64, [day])


@pytest.mark.parametrize('reuse_clock_input', [False, True])
def test_shared_stock_scheduler_backfills_light_stock_before_waiting_heavy_stock(monkeypatch, reuse_clock_input):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    import pandas as pd
    from snapshot.query_plan import RawCodeFrames
    from snapshot.day_pipeline import SharedCompute
    first_finished, light_started = threading.Event(), threading.Event()
    observed, originals = [], {}
    def loader(day, codes, queries, **kwargs):
        for code, count in [('600001',7),('600002',6),('600003',3)]:
            raw = RawCodeFrames(date=day,code=code,order=pd.DataFrame({'seq':range(count)}),
                trade=pd.DataFrame(),cancel=pd.DataFrame())
            originals[code] = raw.order
            yield raw
    def score(item, phase):
        assert item.order is originals[item.code]
        assert phase == item.code
        if item.code == '600001':
            observed.append(light_started.wait(3))
            first_finished.set()
        elif item.code == '600002':
            assert first_finished.is_set()
        else:
            light_started.set()
        return dict(code=item.code,status='computed')
    day='2026-03-12'
    retained_bytes=dict(bytes=500,stocks=3)
    stock_inputs=None
    if reuse_clock_input:
        stock_inputs={item.code:item for item in loader(day,(),[])}
        monkeypatch.setattr(entry,'read_stocks',lambda *a,**kw:pytest.fail('channel clock inputs were fetched again'))
    else:
        monkeypatch.setattr(entry,'read_stocks',loader)
    monkeypatch.setattr(entry,'observed_score_stock',score)
    monkeypatch.setattr(entry,'accepted_stock_result',lambda *a:None)
    resources=dict(schema_version='szse-model328-resources-v1',cpu_cores=16,memory_gib=100,
        date_slots=1,hot_derived_limit_bytes=8*1024**3,shared_compute_budget=True,
        production_pair_sharding=dict(enabled=True,serialize_heavy_stocks=True,minimum_input_rows=6),
        scheduler=dict(extract_workers=1,compute_workers=16,compute_queue_depth=16,
            parser_threads_per_stream=4,streaming_memory_budget_bytes=80*1024**3,
            streaming_memory_bytes_per_input_row=1024**3))
    codes=['600001','600002','600003']
    with ThreadPoolExecutor(max_workers=8) as pool:
        shared=SharedCompute(pool,workers=8,memory_bytes=80*1024**3,large_task_bytes=6*1024**3)
        rows, measured=entry.collect_stock_rows(dict(resources=resources),shared,day,codes,
            {code:code for code in codes},{'stock_rows':{},'retained_stock_input':retained_bytes},[],lambda:None,
            stock_inputs=stock_inputs)
    assert observed == [True]
    assert sorted(row['code'] for row in rows)==codes
    assert measured['submitted_stock_frames']==3
    heavy={row['code']:row for row in measured['heavy_stock_workers']}
    assert set(heavy)=={'600001','600002'}
    assert heavy['600001']['finished_at']<=heavy['600002']['started_at']
    if reuse_clock_input:
        assert stock_inputs=={} and measured['retained_stock_input']==retained_bytes
    assert shared.snapshot()['peak_large_tasks']==1
    assert shared.snapshot()['active_tasks']==shared.snapshot()['reserved_bytes']==0


@pytest.mark.parametrize('grouped_assignment', [False, True])
def test_run_signs_each_day_before_recycling_its_bounded_pool(tmp_path,monkeypatch,grouped_assignment):
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    pools, finalized, preloaded = [], [], []
    def pool_factory(**kwargs):
        assert all(pool._shutdown for pool in pools)
        assert kwargs['initializer'].keywords['f40_grouped_assignment'] is grouped_assignment
        pool=ThreadPoolExecutor(max_workers=2)
        pools.append(pool)
        return pool
    class Store:
        def __init__(self,*args,**kwargs):pass
        def write_json(self,*args):pass
        def load(self,day,source):return dict(completion_timing={})
        def receipt_hash(self,*args):return 'receipt'
    def collect(args,preflight,store,shared,day,tail):
        result=shared.try_submit(1,lambda:day).result()
        tail()
        return dict(day=result,started=0,first={},existing={})
    def save(args,path,value):
        if str(path).startswith('days'):
            assert not pools[-1]._shutdown
            finalized.append(value['date'])
        return value
    monkeypatch.setattr(entry,'ProcessPoolExecutor',pool_factory)
    monkeypatch.setattr(entry.multiprocessing,'get_context',
        lambda _:SimpleNamespace(set_forkserver_preload=preloaded.append))
    monkeypatch.setattr(entry,'ResourceLedger',lambda *a:None)
    monkeypatch.setattr(entry,'ReceiptStore',Store)
    monkeypatch.setattr(entry,'publication',lambda:SimpleNamespace(read_json=lambda *a,**k:None))
    monkeypatch.setattr(entry,'counter',lambda:{})
    monkeypatch.setattr(entry,'delta',lambda *a:{})
    monkeypatch.setattr(entry,'observe_scope_resources',lambda:{})
    monkeypatch.setattr(entry,'check_storage',lambda *a:None)
    monkeypatch.setattr(entry,'collect_day',collect)
    monkeypatch.setattr(entry,'save',save)
    days=['2024-02-22','2024-10-29','2026-03-12']
    args=SimpleNamespace(workers=16,date=days,hot=tmp_path/'hot',control=tmp_path/'control',
        output=tmp_path/'output',expected_revision='a'*40,attempt='bounded')
    resources=dict(production_pair_sharding={},f40_candidate_memory_mib=1,bounded_pool_days=2,
        f40_grouped_assignment=grouped_assignment)
    value=entry.run(args,dict(dates=days,resources=resources,runtime_sha256='runtime',
        runtime_path=None,sources={},manifest={'scope_sha256':'scope'},
        members={day:['600000'] for day in days},content_sha256='preflight'))
    assert finalized==days and len(pools)==2
    assert preloaded==[['algobench.formal_sse_worker_startup']]
    assert all(pool._shutdown for pool in pools)
    assert [row['dates'] for row in value['worker_pools']]==[days[:2],days[2:]]


@pytest.mark.parametrize('overlap_clock_publication', [False, True])
@pytest.mark.parametrize('existing_sources', [(), ('old',), entry.SOURCES])
def test_day_merge_reuses_staged_panels_when_all_sources_were_just_published(
        monkeypatch, tmp_path, existing_sources, overlap_clock_publication):
    from contextlib import nullcontext
    from threading import Event
    from types import SimpleNamespace
    import numpy as np

    day = '2024-10-29'
    published = {}
    features = [dict(source=source, model_column=f'factor_{index}',
        original_column=f'factor_{index}') for index, source in enumerate(entry.SOURCES)]
    features += [dict(source='old', model_column=f'factor_{index}',
        original_column=f'factor_{index}') for index in range(len(features), 340)]
    store = SimpleNamespace(manifest=dict(features=features, scope_sha256='scope'),
        load=lambda day, source: {} if source in existing_sources else None,
        accept=lambda receipt: None, write_json=lambda *args: None)
    args = SimpleNamespace(attempt='attempt', hot=tmp_path)
    preflight = dict(members={day: ['600000']}, phases={day: None},
        resources=dict(scheduler={}, overlap_clock_publication=overlap_clock_publication))
    scoring_started, clock_signed = Event(), Event()

    def clock(*args, on_local_clock=None, **kwargs):
        proof = {'measurement': {}}
        if on_local_clock is not None:
            on_local_clock(proof)
            assert scoring_started.wait(timeout=5)
        clock_signed.set()
        return proof

    monkeypatch.setattr(entry, 'counter', lambda: {})
    monkeypatch.setattr(entry, 'ensure_clock', clock)
    monkeypatch.setattr(entry, 'publication', lambda: None)
    monkeypatch.setattr(entry, 'read_day', lambda *args, **kwargs: None)
    monkeypatch.setattr(entry, 'phase_statuses', lambda *args: None)
    rows = [dict(code='600000', values=np.zeros(340), status='computed', audit=None,
        input_rows=1, cpu_seconds=0., wall_seconds=0.)]
    def collect_stock_rows(*args, **kwargs):
        scoring_started.set()
        return rows, {'priority_codes': []}

    monkeypatch.setattr(entry, 'collect_stock_rows', collect_stock_rows)
    def publish(store, day, source, *args, keep_staged_panel, **kwargs):
        assert clock_signed.is_set()
        published[source] = keep_staged_panel
    monkeypatch.setattr(entry, 'publish_source', publish)

    shared = SimpleNamespace(snapshot=lambda: {}, publication=lambda _: nullcontext())
    collected = entry.collect_day(args, preflight, store, shared, day, lambda: None)
    assert collected.get('use_staged_panels', False) is (not existing_sources)
    assert published == {source: not existing_sources for source in entry.SOURCES
                         if source not in existing_sources}


def test_pending_clock_publication_retries_the_validated_local_artifacts(monkeypatch, tmp_path):
    import json
    from types import SimpleNamespace
    from algobench.sse_channel_sequence import ChannelSequenceIndex

    day = '2024-10-29'
    args = SimpleNamespace(hot=tmp_path/'hot', output=tmp_path/'output')
    directory = entry.clock_root(args)/day
    directory.mkdir(parents=True)
    clock = directory/'equity.npz'
    clock.write_bytes(b'clock')
    clock.with_suffix('.npz.json').write_text('{}', encoding='utf-8')
    proof_path = directory/'clock.json'
    pending = directory/'clock-publication-pending.json'
    pending.write_text('{}', encoding='utf-8')
    proof = dict(date=day, indices={'1':dict(name=clock.name, sha256=entry.sha(clock), identity='clock')},
        phases={'channels':{'1':{'serialize_seconds':0.5}}}, measurement={'wall_seconds':1.0})
    proof_path.write_text(json.dumps(proof), encoding='utf-8')
    published = []
    monkeypatch.setattr(entry, 'validate_equity_channels', lambda *args: None)
    monkeypatch.setattr(ChannelSequenceIndex, 'load', lambda *args, **kwargs: None)
    monkeypatch.setattr(entry, 'publication', lambda: object())

    def publish(source, target, **kwargs):
        assert pending.is_file()
        if not published:
            published.append('failed')
            raise OSError('object publication interrupted')
        assert target.parent == args.output/'clocks'/day
        if source == clock:
            assert kwargs['expected_sha256'] == proof['indices']['1']['sha256']
        published.append(target.name)

    monkeypatch.setattr(entry, 'publish_file', publish)
    with pytest.raises(OSError, match='interrupted'):
        entry.ensure_clock(args, {}, day)
    assert pending.is_file()
    assert json.loads(proof_path.read_text(encoding='utf-8')) == proof

    result = entry.ensure_clock(args, {}, day)
    assert published == ['failed', clock.name, 'equity.npz.json', proof_path.name]
    assert result['indices'] == proof['indices'] and result['measurement'] == proof['measurement']
    assert not pending.exists()


def test_sse_execution_proof_binds_source_code_resources_and_frozen_science(monkeypatch):
    import copy,json
    from types import SimpleNamespace
    from algobench.formal_factor_execution_compatibility import certify_comparison
    profile=json.loads((entry.ROOT/'因子/algobench/configs/sse_public340_resources_v1.json').read_text())
    before=copy.deepcopy(profile)
    before.pop('raw_parent_buffer_limit_bytes');before.pop('bounded_pool_days')
    before['production_pair_sharding'].update(max_shards=15,admission_wait_seconds=3)
    before['production_pair_sharding'].pop('serialize_heavy_stocks')
    science=dict(exchange='XSHG',runtime_sha256='runtime',scope_sha256='scope')
    sample=dict(date='2024-10-29',columns=['factor'],business_correctness_passed=True,
        resource_passed=True,fresh_process=True,complete_business_timing=True,profile_instrumented=False)
    old=dict(sample,identity=dict(revision='old',scientific_identity=science,
        business_code={'scoring_sources_sha256':'old-code','entry_sha256':'old-entry'},resource_configs=before))
    target_code=dict(scoring_sources_sha256='new-code',entry_sha256='new-entry')
    new=dict(sample,identity=dict(revision='new',scientific_identity=science,
        business_code=target_code,resource_configs=profile))
    comparison=dict(status='accepted',date='2024-10-29',compared_columns=1,
        values_exact=True,nan_positions_exact=True,old_scientific_evidence_sha256='evidence')
    proof=certify_comparison(old,new,comparison,source_reference=dict(path='/old',sha256='old'),
        target_reference=dict(path='/new',sha256='new'))
    values={'/proof':(proof,'proof'),'/old':(old,'old'),'/new':(new,'new')}
    monkeypatch.setattr(entry,'publication',lambda:SimpleNamespace(read_json=lambda path,**kwargs:values[Path(path).as_posix()]))
    monkeypatch.setattr(entry,'execution_business_code',lambda:target_code)
    monkeypatch.setattr(entry,'revision_scoring_sources_identity',lambda revision:'old-code')
    preflight=dict(revision='new',runtime_sha256='runtime',resource_profile=profile,resources=profile,
        manifest=dict(scope_sha256='scope',features=[{'model_column':'factor'}]),
        execution_compatibility=dict(path='/proof',sha256='proof'))
    assert entry.validate_execution_compatibility(preflight,source_resources=before,
        source_revision='a'*40,source_scoring_sha256='old-code')==proof
    with pytest.raises(ValueError,match='原单股签收'):
        entry.validate_execution_compatibility(preflight,source_scoring_sha256='unverified')
    with pytest.raises(ValueError,match='凭证'):
        entry.validate_execution_compatibility(dict(preflight,runtime_sha256='changed'))
    changed=copy.deepcopy(before);changed['cpu_cores']=32
    with pytest.raises(ValueError):entry.validate_execution_compatibility(preflight,source_resources=changed)


def test_worker_observation_preserves_result_and_failure_context(tmp_path,monkeypatch):
    import json
    from types import SimpleNamespace
    path=tmp_path/'41.json'
    monkeypatch.setattr(entry,'_WORKER_TRACE',path)
    monkeypatch.setattr(entry,'_WORKER_PHASE_TRACE',True)
    expected=object()
    def score(item,phase,*,on_phase):
        on_phase('main_engine_begin')
        assert json.loads(path.read_text())['stage']=='main_engine_begin'
        return expected
    monkeypatch.setattr(entry,'score_stock',score)
    item=SimpleNamespace(date='2024-12-13',code='600000',input_rows=3)
    assert entry.observed_score_stock(item,None) is expected
    assert json.loads(path.read_text())['stage']=='completed'
    def fail(*args,**kwargs):raise ValueError('input failure')
    monkeypatch.setattr(entry,'score_stock',fail)
    with pytest.raises(ValueError,match='input failure'):entry.observed_score_stock(item,None)
    value=entry.worker_failure_context(SimpleNamespace(_processes={41:SimpleNamespace(exitcode=-11)}),tmp_path)
    assert value['worker_exitcodes']=={'41':-11}
    assert value['worker_contexts'][0]['details']['error_type']=='ValueError'


def test_clock_failure_keeps_current_stock_and_excludes_retired_workers(tmp_path,monkeypatch):
    import json
    from types import SimpleNamespace
    path=tmp_path/'41.json'
    monkeypatch.setattr(entry,'_WORKER_TRACE',path)
    (tmp_path/'40.json').write_text(json.dumps(dict(date='2024-01-02',stage='completed')))
    item=SimpleNamespace(date='2026-05-06',code='600519',input_rows=2026)
    expected=object()
    def clock(value):
        assert json.loads(path.read_bytes())['stage']=='clock_running'
        return expected
    monkeypatch.setattr(entry,'stock_clock_part',clock)
    assert entry.observed_stock_clock_part(item) is expected
    assert json.loads(path.read_bytes())['stage']=='clock_completed'
    def fail(value):raise ValueError('clock source failure')
    monkeypatch.setattr(entry,'stock_clock_part',fail)
    with pytest.raises(ValueError):entry.observed_stock_clock_part(item)
    context=entry.worker_failure_context(SimpleNamespace(_processes={41:SimpleNamespace(exitcode=-11)}),tmp_path)
    assert len(context['worker_contexts'])==1
    assert context['worker_contexts'][0]['date']=='2026-05-06'
    assert context['worker_contexts'][0]['code']=='600519'
    assert context['worker_contexts'][0]['stage']=='clock_failed'


def test_clock_stock_batches_preserve_order_and_admit_heavy_stock_separately():
    from types import SimpleNamespace
    items = [SimpleNamespace(input_rows=size) for size in (100, 130_000, 15, 8, 10)]
    limit = 500 * 1024**2
    parts = list(entry.clock_stock_batches(items, 2, limit))
    assert parts == [
        ((items[0],), 16 * 1024**2),
        ((items[1],), 130_000 * 4096),
        ((items[2], items[3]), 32 * 1024**2),
        ((items[4],), 16 * 1024**2),
    ]


def test_capacity_inventory_schedule_survives_four_day_process_boundaries():
    days=[f'2026-05-{index:02}' for index in range(1,22)]
    due=entry.capacity_inventory_dates(days)
    observed=[day for start in range(0,len(days),4) for day in days[start:start+4] if day in due]
    assert observed==days[:5]+[days[9],days[14],days[19]]


def test_stock_reuses_only_existing_clocks_inside_the_same_task_hot_root(tmp_path):
    from types import SimpleNamespace
    args=SimpleNamespace(command='stock',hot=tmp_path/'task'/'stock',clock_root=tmp_path/'task'/'A'/'clocks')
    assert entry.clock_root(args)==args.clock_root
    with pytest.raises(ValueError,match='先行验收'):entry.ensure_clock(args,{},'2026-07-01')
    args.clock_root=tmp_path/'another-task'/'clocks'
    with pytest.raises(ValueError,match='同一任务'):entry.clock_root(args)
    args.clock_root=tmp_path/'task'/'A'/'clocks';args.command='run'
    with pytest.raises(ValueError,match='自身时钟'):entry.clock_root(args)


def test_clock_hot_release_preserves_every_file_when_any_retained_source_differs(tmp_path,monkeypatch):
    from types import SimpleNamespace
    args=SimpleNamespace(hot=tmp_path/'hot',output=tmp_path/'persistent')
    root=args.hot/'clocks'/'2026-07-01';root.mkdir(parents=True)
    for name in ('equity.npz','clock.json'):(root/name).write_bytes(name.encode())
    monkeypatch.setattr(entry.os,'getuid',lambda:(root/'clock.json').stat().st_uid,raising=False)
    monkeypatch.setattr(entry,'publication',lambda:SimpleNamespace(readback_sha256=lambda path:
        'changed' if path.name=='equity.npz' else entry.sha(root/path.name)))
    with pytest.raises(ValueError,match='保留源'):entry.release_clock_hot_files(args,'2026-07-01')
    assert sorted(path.name for path in root.iterdir())==['clock.json','equity.npz']
    monkeypatch.setattr(entry,'publication',lambda:SimpleNamespace(readback_sha256=lambda path:entry.sha(root/path.name)))
    result=entry.release_clock_hot_files(args,'2026-07-01')
    assert len(result)==2 and not root.exists()


def test_clock_hot_release_refuses_linked_directories_before_readback(tmp_path,monkeypatch):
    from types import SimpleNamespace
    root=tmp_path/'hot'/'clocks'/'2026-07-01'
    original=type(root).is_symlink
    monkeypatch.setattr(type(root),'is_symlink',lambda path:path==root or original(path))
    monkeypatch.setattr(entry,'publication',lambda:pytest.fail('linked directory must be rejected first'))
    with pytest.raises(ValueError,match='链接'):
        entry.release_clock_hot_files(SimpleNamespace(hot=tmp_path/'hot'),'2026-07-01')


def test_abrupt_worker_exit_keeps_the_actual_stock_context(tmp_path):
    import json
    import subprocess
    import sys
    target=tmp_path/'abrupt.json'
    source='''
import importlib.util,os,sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0,str(Path(sys.argv[1]).parent))
spec=importlib.util.spec_from_file_location('observed_entry',sys.argv[1])
module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
module._WORKER_TRACE=Path(sys.argv[2])
module.score_stock=lambda *a,**k:os._exit(17)
module.observed_score_stock(SimpleNamespace(date='2024-12-13',code='600000',input_rows=3),None)
'''
    result=subprocess.run([sys.executable,'-c',source,str(PATH),str(target)],capture_output=True,text=True,encoding='utf-8')
    assert result.returncode==17,result.stderr
    value=json.loads(target.read_text())
    assert (value['date'],value['code'],value['stage'])==('2024-12-13','600000','running')


def test_bounded_entry_rejects_full_period_and_duplicate_or_unordered_days():
    for selected in ([f'2024-01-{n:02}' for n in range(2,6)], ['2024-01-02']*2,
                     ['2024-01-03','2024-01-02']):
        with pytest.raises(ValueError):
            entry.dates(selected)
    assert entry.dates(['2024-01-02','2024-01-03']) == ('2024-01-02','2024-01-03')


def test_formal_gate_requires_an_explicit_unique_date_list(tmp_path):
    import json
    from datetime import date,timedelta
    days=[(date(2024,1,2)+timedelta(days=n)).isoformat() for n in range(601)]
    path=tmp_path/'dates.json';path.write_text(json.dumps(days))
    args=entry.parser().parse_args(['run','--formal-production','--date-file',str(path),
        '--expected-revision','a'*40])
    assert entry.selected_dates(args)==tuple(days)
    args.formal_production=False
    with pytest.raises(ValueError):entry.selected_dates(args)
    args.formal_production=True;args.date=[days[0]]
    with pytest.raises(ValueError):entry.selected_dates(args)
    with pytest.raises(ValueError):entry.dates([days[0]]*2,formal=True)


def test_saved_stock_result_rejects_changed_input_and_restores_float_bits(monkeypatch):
    import hashlib
    import numpy as np
    from types import SimpleNamespace
    vector=np.arange(340,dtype=float);vector[3]=np.nan;vector[4]=-0.
    result=dict(values=entry.cleaned(vector.tolist()),
        factor_values_sha256=hashlib.sha256(vector.astype('<f8').tobytes()).hexdigest())
    value=dict(runtime_sha256='runtime',scope_sha256='scope',scoring_sources_sha256='code',input_sha256='input',result=result)
    value['content_sha256']=entry.content_hash(value)
    preflight=dict(stock_results={'2025-07-16/600930':{'path':'/preserved','sha256':'file'}},
        runtime_sha256='runtime',manifest={'scope_sha256':'scope'})
    monkeypatch.setattr(entry,'publication',lambda:SimpleNamespace(read_json=lambda *a,**k:(value,'file')))
    monkeypatch.setattr(entry,'scoring_sources_identity',lambda:'code')
    monkeypatch.setattr(entry,'stock_input_identity',lambda *a:'changed')
    item=SimpleNamespace(date='2025-07-16',code='600930')
    with pytest.raises(ValueError,match='身份改变'):entry.accepted_stock_result(preflight,item,None)
    monkeypatch.setattr(entry,'stock_input_identity',lambda *a:'input')
    restored=entry.accepted_stock_result(preflight,item,None)
    np.testing.assert_array_equal(restored['values'].view(np.uint64),vector.view(np.uint64))


def test_stock_result_publication_serializes_the_real_numpy_output(monkeypatch):
    import numpy as np
    from types import SimpleNamespace
    written=[]
    monkeypatch.setattr(entry,'stock_input_identity',lambda *a:'input')
    monkeypatch.setattr(entry,'scoring_sources_identity',lambda:'code')
    monkeypatch.setattr(entry,'save',lambda args,name,value:written.append(value) or {'path':'/saved','sha256':'sha'})
    monkeypatch.setattr(entry,'publication',lambda:SimpleNamespace(read_json=lambda *a,**k:None))
    entry.save_stock_result(SimpleNamespace(expected_revision='a'*40,output=Path('/output')),
        dict(runtime_sha256='runtime',manifest={'scope_sha256':'scope'}),
        SimpleNamespace(date='2025-07-16',code='600930'),None,
        dict(values=np.array([np.nan,-0.,1.])))
    assert written[0]['result']['values']==[None,-0.,1.]
    assert written[0]['content_sha256']


def test_hot_release_requires_signed_day_and_exact_persistent_source(tmp_path,monkeypatch):
    from types import SimpleNamespace
    root=tmp_path/'clocks/2024-01-02';root.mkdir(parents=True)
    (root/'clock.json').write_text('{}')
    args=SimpleNamespace(hot=tmp_path,output=Path('/persistent'))
    monkeypatch.setattr(entry,'publication',lambda:SimpleNamespace(readback_sha256=lambda path:'changed'))
    with pytest.raises(ValueError,match='未签收'):
        entry.release_day_hot(args,'2024-01-02',SimpleNamespace(load=lambda *a:None))
    monkeypatch.setattr(entry.os,'getuid',lambda:root.stat().st_uid,raising=False)
    with pytest.raises(ValueError,match='保留源改变'):
        entry.release_day_hot(args,'2024-01-02',SimpleNamespace(load=lambda *a:{'accepted':True}))
    assert (root/'clock.json').exists()


def test_method_receipt_keeps_excluded_measures_unknown_and_rejects_positive_gap():
    computed=dict(code='600000',status='computed',special_positive_gap_edges=0,
        censoring=dict(nodes=10,censored_nodes=1,positive_count_numerator=10.,
            censored_positive_count_numerator=1.,specification_id='f26_adjacent_v2',
            observation='strict_lt_fixed_3.11_seconds',message_axis='Q_equity'))
    rows=[computed,dict(code='600001',status='excluded')]
    value=entry.method_audit('2024-01-02',['600000','600001'],rows)
    assert value['censoring']['passed']
    assert value['stocks'][1]['nodes'] is None
    computed['special_positive_gap_edges']=1
    with pytest.raises(ValueError,match='正 gap'):entry.method_audit('2024-01-02',['600000','600001'],rows)


def test_parameter_resume_reuses_only_exact_local_and_persistent_bytes(tmp_path):
    from types import SimpleNamespace
    path=tmp_path/'runtime.json';path.write_text('{}')
    expected=entry.sha(path)
    pub=SimpleNamespace(readback_sha256=lambda source:expected)
    entry.stage_parameter(pub,Path('/preserved'),path,expected)
    pub.readback_sha256=lambda source:'changed'
    with pytest.raises(ValueError,match='保留源身份改变'):
        entry.stage_parameter(pub,Path('/preserved'),path,expected)


def test_capacity_counts_signed_bytes_once_and_keeps_unaccepted_growth():
    baseline=dict(baseline_account_bytes=100,additional_account_reserve_bytes=10,
        migration_peak_bytes=5,fault_reserve_bytes=15)
    assert entry.capacity_projection(160,baseline,60,60,60)==190
    assert entry.capacity_projection(130,baseline,30,20,60)==200
    assert entry.capacity_projection(180,baseline,60,60,60)==210
    with pytest.raises(ValueError):entry.capacity_projection(100,baseline,10,11,60)


def test_capacity_inventory_retries_the_same_page_after_a_transport_timeout(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from cleanup_wangly_s3 import StorageError
    calls=[];delays=[]
    def page(prefix,*,token=None,limit=1000):
        calls.append((prefix,token))
        if len(calls)==1:raise StorageError(0,'TimeoutError')
        return dict(rows=[dict(bytes=7)],complete=True,next_token=None)
    monkeypatch.setattr(entry,'client',lambda account:SimpleNamespace(page=page))
    monkeypatch.setattr(entry.time,'sleep',delays.append)
    args=SimpleNamespace(output=entry.MOUNT/'outputs/sirui/test',hot=tmp_path,
        control=tmp_path/'control',attempt='test',formal_production=False)
    assert entry.check_storage(args)['persistent_bytes']==7
    assert len(calls)==2 and calls[0]==calls[1] and delays==[1]
    assert list((args.control/'storage_reads').glob('*.json'))


@pytest.mark.parametrize('status,code,attempts,delays',[
    (0,'TimeoutError',3,[1,4]),(403,'AccessDenied',1,[])])
def test_capacity_read_retry_is_bounded_and_permissions_fail_immediately(tmp_path,monkeypatch,status,code,attempts,delays):
    from types import SimpleNamespace
    from cleanup_wangly_s3 import StorageError
    calls=[];observed=[]
    def page(*args,**kwargs):
        calls.append(kwargs.get('token'));raise StorageError(status,code)
    monkeypatch.setattr(entry,'client',lambda account:SimpleNamespace(page=page))
    monkeypatch.setattr(entry.time,'sleep',observed.append)
    args=SimpleNamespace(output=entry.MOUNT/'outputs/sirui/test',hot=tmp_path,
        control=tmp_path/'control',attempt='test',formal_production=False)
    with pytest.raises(StorageError):entry.check_storage(args)
    assert len(calls)==attempts and observed==delays


def test_formal_capacity_uses_small_pages_and_preserves_continuation(tmp_path,monkeypatch):
    from types import SimpleNamespace
    calls=[]
    def page(prefix,*,token=None,limit=1000):
        calls.append((prefix,token,limit))
        assert limit==100
        return dict(rows=[dict(bytes=3 if token is None else 4)],
            complete=token is not None,next_token='second' if token is None else None)
    monkeypatch.setattr(entry,'client',lambda account:SimpleNamespace(page=page))
    args=SimpleNamespace(output=entry.MOUNT/'outputs/sirui/test/A',hot=tmp_path,
        control=tmp_path/'control',attempt='test',formal_production=True)
    result=entry.check_storage(args)
    assert result['persistent_bytes']==7 and result['persistent_objects']==2
    assert calls==[('outputs/sirui/test/',None,100),('outputs/sirui/test/','second',100)]
    import json
    snapshot=json.loads((args.control/'storage-capacity.json').read_text())
    assert snapshot['complete'] and snapshot['prefix']=='outputs/sirui/test/'
    assert snapshot['persistent_bytes']==7 and snapshot['persistent_objects']==2
    assert snapshot['pages']==2 and snapshot['scan_wall_seconds']>=0


@pytest.mark.parametrize('fails',[False,True])
def test_formal_capacity_page_has_a_bounded_read_timeout_without_changing_client_default(tmp_path,fails):
    from types import SimpleNamespace
    from cleanup_wangly_s3 import StorageError
    objects=SimpleNamespace(timeout=30)
    def page(prefix,*,token=None,limit=1000):
        assert objects.timeout==120 and limit==100
        if fails:raise StorageError(403,'AccessDenied')
        return dict(rows=[],complete=True,next_token=None)
    objects.page=page
    args=SimpleNamespace(formal_production=True,control=tmp_path,attempt='capacity')
    if fails:
        with pytest.raises(StorageError):entry.capacity_page(args,objects,'outputs/sirui/test/')
    else:
        assert entry.capacity_page(args,objects,'outputs/sirui/test/')['complete']
    assert objects.timeout==30


def test_resumed_monthly_audit_includes_accepted_prefix_without_loading_earlier_months(monkeypatch,tmp_path):
    from types import SimpleNamespace
    from algobench import formal_production_audit as audit
    canonical=['2025-04-30','2025-05-06','2025-05-07','2025-05-08']
    loaded=[];written=[]
    def load(day,source):
        loaded.append((day,source));return {'status':'accepted'}
    def accepted_day(store,day):
        return dict(content_sha256=day,censoring=dict(nodes=100,censored_nodes=1,
            positive_count_numerator=10.,censored_positive_count_numerator=.5),
            observed_stock_days=1,unavailable_stock_days={},special_positive_gap_edges=0,
            message_axis='Q_equity'),dict(path=day,sha256=day)
    monkeypatch.setattr(audit,'read_accepted_day_audit',accepted_day)
    store=SimpleNamespace(root=tmp_path,publisher=None,identity=dict(canonical_dates=canonical),
        identity_hash='identity',load=load,write_json=lambda path,value:written.append(value))
    scope=next(key for key,market in audit.CURRENT_SCOPES.items() if market=='XSHG')
    preflight=dict(dates=canonical,manifest=dict(scope_sha256=scope))
    journal=entry.resumed_production_journal(store,preflight,['2025-05-08'])
    result=journal.record('2025-05-08')
    assert [row['date'] for row in result['days']]==canonical[1:]
    assert result['censoring']['nodes']==300 and result['passed']
    assert loaded==[(day,'model328') for day in canonical[1:3]]
    assert store.identity['canonical_dates']==canonical


def test_required_bbo_reuse_stops_before_a_missing_side_can_be_recomputed(monkeypatch):
    from algobench import formal_bbo_checkpoint
    original=lambda *a:None
    monkeypatch.setattr(formal_bbo_checkpoint,'load_side',original)
    with entry.require_bbo_reuse(True):
        with pytest.raises(ValueError,match='先核对完整依赖'):
            formal_bbo_checkpoint.load_side({},(0,'B'))
    assert formal_bbo_checkpoint.load_side is original


@pytest.mark.parametrize('extra',[['--bbo-native-build','other/BUILD.json'],
    ['--exact-object-build','other/BUILD.json'],
    ['--f40-cache-root','other/matches'],['--bbo-side-checkpoints'],['--bbo-checkpoint-root','other/parts']])
def test_stock_cannot_override_frozen_execution_dependencies(tmp_path,extra):
    import json
    runtime=tmp_path/'runtime.json';runtime.write_text('{}')
    resources=tmp_path/'resources.json';resources.write_text('{}')
    value=dict(revision='a'*40,runtime_path=str(runtime),runtime_sha256=entry.sha(runtime),
        resource_config_sha256=entry.sha(resources),resources=dict(production_pair_sharding={}),native_bbo=None)
    value['content_sha256']=entry.content_hash(value)
    (tmp_path/'preflight.json').write_text(json.dumps(value))
    args=entry.parser().parse_args(['stock','--date','2025-07-16','--expected-revision','a'*40,
        '--control',str(tmp_path),'--resource-config',str(resources),*extra])
    with pytest.raises(ValueError,match='preflight|预检'):
        entry.load_preflight(args)


def test_stock_and_run_share_one_explicit_resource_and_identity_contract():
    args = entry.parser().parse_args(['stock','--date','2024-10-29','--code','600584',
        '--expected-revision','a'*40])
    assert args.workers == 16 and args.attempt == 'h4-r01'
    assert args.output.is_relative_to(Path('/home/wenjie/hdd-store/outputs/sirui'))


def test_admission_calendar_selects_the_complete_ready_subset_without_losing_source_identity():
    catalog=dict(days={day:dict(requested_codes=['600000']) for day in ('2026-07-10','2026-07-13','2026-07-15')})
    document=dict(dates=['2026-07-10','2026-07-15'])
    actual=entry.admission_calendar(catalog,['2026-07-15'],document)
    assert actual['dates']==document['dates'] and set(actual['members'])==set(document['dates'])
    with pytest.raises(ValueError):entry.admission_calendar(catalog,['2026-07-13'],document)
    with pytest.raises(ValueError):entry.admission_calendar(catalog,['2026-07-15'],dict(dates=['2026-07-16']))


def test_window_inventory_binds_full_canonical_calendar_and_only_ready_day_references():
    days=['2026-07-01','2026-07-02','2026-07-03']
    catalog=dict(days={day:dict(requested_codes=['600000']) for day in days})
    document=dict(dates=days[:2],requested_dates=days)
    assert entry.admission_calendar(catalog,days,document)['dates']==days[:2]
    assert entry.admission_calendar(catalog,days[:1],document)['dates']==days[:2]
    with pytest.raises(ValueError):entry.admission_calendar(catalog,days[2:],document)
    with pytest.raises(ValueError):entry.admission_calendar(catalog,days,dict(document,requested_dates=days[:2]))
    with pytest.raises(ValueError):entry.admission_calendar(catalog,days,dict(document,requested_dates=days+['2026-07-06']))


@pytest.mark.parametrize('command', ['prepare','run'])
def test_bounded_two_day_entry_accepts_shared_clock_inputs(monkeypatch, command):
    days = ['2025-02-10', '2025-02-11']
    monkeypatch.setattr(entry, 'revision', lambda *_: None)
    monkeypatch.setattr(entry, 'prepare', lambda args: (args.date, args.share_day_clock_input))
    monkeypatch.setattr(entry, 'load_preflight', lambda args:
        {'resources': {'shared_day_input_limit_bytes': entry.SHARED_DAY_INPUT_LIMIT}})
    monkeypatch.setattr(entry, 'run', lambda args, preflight: (args.date, args.share_day_clock_input))
    assert entry.main([command, '--expected-revision', 'a'*40, '--share-day-clock-input',
        '--date', days[0], '--date', days[1]]) == (days, True)


@pytest.mark.parametrize('measured',[True,False])
@pytest.mark.parametrize('backend,batches',[
    ('range_index',1), ('packed_slots',1), ('interval_graph',1), ('interval_graph',3), ('interval_csr',3),
])
def test_bbo_diagnostic_cannot_publish_a_factor_stock_result(tmp_path,monkeypatch,measured,backend,batches):
    from types import SimpleNamespace
    from algobench.formal_bbo_side_execution import BboBatchDiagnostic
    from algobench.formal_pair_shard_execution import PairShardExecution
    day,code = '2024-10-29','600839'
    monkeypatch.setattr(entry,'ensure_clock',lambda *a,**k:None)
    def initialize(runtime, sources, clock, ledger, settings, *args, **kwargs):
        execution = PairShardExecution(**settings, ledger=ledger)
        assert execution.bbo_first_batch_diagnostic
        assert execution.bbo_diagnostic_backend == backend
        assert execution.bbo_diagnostic_target == 'own-sell'
        assert execution.bbo_diagnostic_rows == 20000
        assert execution.bbo_diagnostic_batch_count == batches
        assert execution.bbo_diagnostic_cancel_start_percent == 50
    monkeypatch.setattr(entry,'initialize_worker',initialize)
    monkeypatch.setattr(entry,'publication',lambda:None)
    monkeypatch.setattr(entry,'read_day',lambda *a,**k:None)
    monkeypatch.setattr(entry,'phase_statuses',lambda *a,**k:{code:None})
    def read_stocks(day,codes,queries,**kwargs):
        yield SimpleNamespace(code=code,input_rows=576444)
        queries.append({'query_completed':True})
    monkeypatch.setattr(entry,'read_stocks',read_stocks)
    def score(*args,**kwargs):
        if measured:raise BboBatchDiagnostic({'passed':True})
        return {'status':'computed'}
    monkeypatch.setattr(entry,'score_stock',score)
    saved=[]
    monkeypatch.setattr(entry,'save',lambda args,name,value:saved.append((str(name),value)) or value)
    args=SimpleNamespace(date=[day],code=[code],workers=16,hot=tmp_path,stock_mode='bbo-diagnostic',
        bbo_diagnostic_target='own-sell',bbo_diagnostic_rows=20000,bbo_diagnostic_cancel_start_percent=50,attempt='diag',
        bbo_diagnostic_backend=backend,bbo_diagnostic_batch_count=batches,
        bbo_native_build=tmp_path/'BUILD.json' if backend in ('packed_slots','interval_graph','interval_csr') else None)
    preflight=dict(phases={day:None},members={day:[code]},runtime_path=None,sources={},
        resources=dict(production_pair_sharding={},f40_candidate_memory_mib=1))
    if measured:
        value=entry.stock_probe(args,preflight)
        assert value['factor_production_accepted'] is False
        assert value['query_telemetry_complete'] and value['queries']==[{'query_completed':True}]
        assert Path(saved[0][0]).parts[0]=='bbo_diagnostics'
    else:
        with pytest.raises(ValueError,match='没有执行'):entry.stock_probe(args,preflight)
        assert saved==[]


@pytest.mark.parametrize('changed',[None,'runtime_sha256','scope_sha256'])
def test_accepted_stock_reference_binds_parameters_scope_and_exact_values(tmp_path,monkeypatch,changed):
    from types import SimpleNamespace
    import numpy as np
    import pandas as pd
    identity=dict(runtime_sha256='runtime',scope_sha256='scope')
    if changed:identity[changed]='different'
    monkeypatch.setattr(entry,'publication',lambda:SimpleNamespace(read_json=lambda path:identity))
    class Store:
        def __init__(self,root,hot,identity,manifest,**kwargs):self.hot_root=hot
        def load(self,day,source):return {'artifacts':[{'role':'panel','sha256':'panel-sha'}]}
        def read_json(self,path):return {'stocks':[{'code':'600839','status':'computed','audit':{'content_sha256':'audit'}}]}
        def receipt_hash(self,*args):return 'accepted-receipt'
    monkeypatch.setattr(entry,'ReceiptStore',Store)
    frame=pd.DataFrame(dict(code=['600839'],positive=[1.],zero=[-0.],missing=[np.nan]))
    monkeypatch.setattr(entry,'source_panel_frame',lambda *a,**k:frame)
    args=SimpleNamespace(stock_baseline_output=tmp_path/'accepted',hot=tmp_path/'hot')
    preflight=dict(runtime_sha256='runtime',manifest=dict(scope_sha256='scope',
        features=[{'model_column':name} for name in ('positive','zero','missing')]))
    if changed:
        with pytest.raises(ValueError,match='不一致'):entry.accepted_stock_reference(args,preflight,'2024-10-29','600839')
    else:
        result=entry.accepted_stock_reference(args,preflight,'2024-10-29','600839')
        assert result['baseline_reused'] and result['accepted_receipt_sha256']=='accepted-receipt'
        np.testing.assert_array_equal(result['values'].view(np.uint64),frame.iloc[0,1:].to_numpy(dtype=np.float64).view(np.uint64))
