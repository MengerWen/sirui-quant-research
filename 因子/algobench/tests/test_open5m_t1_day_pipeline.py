from contextlib import closing, nullcontext
import json
import threading

import pytest
from test_open5m_selected_collection import runner, arguments, ROOT


def test_t1_pipeline_overlaps_source_tail_and_accepts_in_date_order(tmp_path):
    module = runner()
    second = threading.Event()
    completed = []
    def worker(day, cancelled, source_complete):
        source_complete()
        if day == "first":
            assert second.wait(5)
        else:
            second.set()
        completed.append(day)
        return day
    state = tmp_path / 'pipeline.json'
    assert list(module._ordered_t1_collection(['first', 'second'], worker, state_path=state)) == [
        ('first', 'first'), ('second', 'second')]
    receipt = json.loads(state.read_text())
    assert completed == ['second', 'first']
    assert receipt['peak_days'] == 2 and receipt['accepted'] == ['first', 'second']
    assert receipt['unaccepted'] == []


def test_t1_publication_failure_cancels_unsigned_children(tmp_path):
    module = runner()
    started, cancelled_child = threading.Event(), threading.Event()
    def worker(day, cancelled, source_complete):
        source_complete()
        if day == 'first':
            assert started.wait(5)
            return day
        started.set()
        assert cancelled.wait(5)
        cancelled_child.set()
        raise RuntimeError('cancelled')
    state = tmp_path / 'pipeline.json'
    with pytest.raises(ValueError, match='publication failed'):
        with closing(module._ordered_t1_collection(['first','second','third'],worker,state_path=state)) as results:
            assert next(results)[0] == 'first'
            raise ValueError('publication failed')
    receipt = json.loads(state.read_text())
    assert cancelled_child.is_set() and receipt['accepted'] == []
    assert receipt['dispatched'] == ['first','second']
    assert {row['item'] for row in receipt['unaccepted']} == {'first','second'}


def test_t1_collection_stages_children_and_publishes_only_on_parent(tmp_path, monkeypatch):
    module = runner()
    import _open5m_t1_storage as storage
    import algobench.formal_parallel_structural_pairs as slots
    args = module.parse_args(arguments(tmp_path))
    args.config = ROOT / '因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v8.yaml'
    args.collection_only_date = None
    args.collection_only_dates = list(module.read_selected_dates(args.dates_file,
        expected_sha256=args.expected_dates_sha256, expected_count=200)[-2:])
    args.collection_day_concurrency = 2
    args.stop_after_collection = True
    raw = module.day_runner._load_raw_config(args.config)
    raw['structural_calibration']['preserve_failed_day'] = True
    monkeypatch.setenv('SIRUI_STRUCTURAL_CHILD_RUNS_IN_SCRATCH','1')
    monkeypatch.setenv('SIRUI_STRUCTURAL_CPU_SLOT_ROOT', str(tmp_path/'slots'))
    monkeypatch.setenv('SIRUI_STRUCTURAL_CPU_SLOT_CAPACITY','16')
    monkeypatch.setattr(module,'validate_collection_resources',lambda *a:None)
    monkeypatch.setattr(slots,'structural_cpu_slot',lambda *a,**k:nullcontext())
    class Budget:
        def __init__(self,**kw): pass
        def checkpoint(self,*a,**kw): assert threading.current_thread() is threading.main_thread()
    monkeypatch.setattr(storage,'T1StorageBudget',Budget)
    monkeypatch.setattr(module.day_runner,'_load_raw_config',lambda path:raw)
    monkeypatch.setattr(module.day_runner,'_git_revision',lambda:args.expected_revision)
    monkeypatch.setattr(module.day_runner,'load_calibration_kernels',lambda path:(None,None))
    monkeypatch.setattr(module.day_runner,'validate_run_contract',lambda **kw:None)
    monkeypatch.setattr(module.day_runner,'bind_calibration_dependencies',lambda *a:None)
    monkeypatch.setattr(module,'_load_context',lambda cfg,dates:(None,dates))
    monkeypatch.setattr(module,'_expected_day_identity',lambda **kw:({},{}))
    monkeypatch.setattr(module,'_priority_codes_from_completed',lambda *a:())
    accepted=[]
    monkeypatch.setattr(module,'_validate_completed_day',lambda **kw: {'bytes':1} if kw['day'] in accepted else None)
    second=threading.Event()
    def child(**kw):
        assert kw['daily_output_root'] is None
        assert args.scratch_root in kw['child_root'].parents
        assert kw['log_path'].parent == kw['child_root']
        kw['log_path'].parent.mkdir(parents=True)
        kw['log_path'].write_text('complete')
        kw['source_complete']()
        if kw['day']==args.collection_only_dates[0]: assert second.wait(5)
        else: second.set()
        return .1
    monkeypatch.setattr(module,'_run_child',child)
    def publish(**kw):
        assert threading.current_thread() is threading.main_thread()
        assert kw.get('daily_output_root') is None
        accepted.append(kw['day'])
        return {'bytes':1,'universe_hash':'u'}
    monkeypatch.setattr(module,'_publish_child_day',publish)
    monkeypatch.setattr(module,'_summarize_run',lambda **kw:{'scratch_orphan_files':[]})
    monkeypatch.setattr(module.result_builder,'build_selected_date_bundle',lambda **kw:pytest.fail('benchmark merged full period'))
    assert module.run(args)==0
    assert accepted==args.collection_only_dates
    assert json.loads((args.progress_path.parent/'date_pipeline.json').read_text())['accepted']==accepted


def test_t1_overlap_requires_owned_children_and_shared_slots(monkeypatch):
    module=runner()
    config=module.day_runner._load_raw_config(ROOT/'因子/algobench/configs/formal_real_data_calibration_open5m_corrected_344_v8.yaml')
    monkeypatch.delenv('SIRUI_STRUCTURAL_CPU_SLOT_ROOT',raising=False)
    with pytest.raises(ValueError,match='local children'):
        module.validate_t1_collection(config,2,True)
    with pytest.raises(ValueError,match='structural-only'):
        module.validate_t1_collection(config,1,False)
