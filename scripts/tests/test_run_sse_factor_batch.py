import importlib.util
from pathlib import Path

import pytest

spec=importlib.util.spec_from_file_location('sse_batch',Path(__file__).parents[1]/'run_sse_factor_batch.py')
entry=importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)


def test_exclusive_f40_admission_uses_the_stock_graph_instead_of_worker_high_water():
    assert not entry.f40_exclusive_required(dict(f40_maximum_side_edges=100,
        calibration_f40_peak_rss_bytes=100*1024**3))
    assert entry.f40_exclusive_required(dict(f40_maximum_side_edges=2523898249))


def test_batch_schedule_keeps_all_dates_and_the_cached_extreme_day():
    from datetime import date,timedelta
    days=[(date(2024,1,2)+timedelta(days=n)).isoformat() for n in range(601)]
    value=dict(a_dates=days,b_dates=[],stocks=[])
    value['content_sha256']=entry.content_hash(value)
    assert entry.validate_schedule(value)==value
    value['b_dates']=[days[0]]
    value['content_sha256']=entry.content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    with pytest.raises(ValueError):entry.validate_schedule(value)


def test_f40_input_capture_cannot_publish_bbo_checkpoints(tmp_path):
    from types import SimpleNamespace
    batch=object.__new__(entry.Batch)
    batch.args=SimpleNamespace(expected_revision='a'*40,control=tmp_path,hot=tmp_path/'hot',
        output=Path('/persistent'),attempt='r01',native_build=tmp_path/'BUILD.json')
    batch.cache_roots=[];batch.result_roots=[]
    facts=batch.common('facts',['2025-07-16'],checkpoints=False)
    full=batch.common('stock',['2025-07-16'])
    assert '--bbo-checkpoint-root' not in facts and '--bbo-side-checkpoints' not in facts
    assert '--bbo-checkpoint-root' in full and '--bbo-side-checkpoints' in full


def test_guarded_stage_watches_its_own_control_and_hot_roots(tmp_path,monkeypatch):
    from types import SimpleNamespace
    batch=object.__new__(entry.Batch)
    batch.args=SimpleNamespace(batch='B',attempt='r01',control=tmp_path/'control',hot=tmp_path/'hot')
    batch.stages=[];batch.state=lambda *args,**kwargs:None
    captured=[]
    monkeypatch.setattr(entry.subprocess,'run',lambda argv,**kwargs:
        captured.append(argv) or SimpleNamespace(returncode=0))
    stage_control=batch.args.control/'stock';stage_hot=batch.args.hot/'stock'
    batch.guarded('score',['python','stock.py','--control',str(stage_control),'--hot',str(stage_hot)])
    argv=captured[0]
    watched=[Path(argv[i+1]) for i,value in enumerate(argv) if value=='--watchdog-path']
    assert watched==[stage_control,stage_hot]
    assert '--watchdog-cpu-progress' in argv
    assert argv[argv.index('--memory-max')+1]=='100G'


@pytest.mark.parametrize('root_option',['--control','--hot'])
def test_guarded_stage_requires_child_work_directories(tmp_path,monkeypatch,root_option):
    from types import SimpleNamespace
    batch=object.__new__(entry.Batch)
    batch.args=SimpleNamespace(batch='B',attempt='r01',control=tmp_path/'control',hot=tmp_path/'hot')
    batch.stages=[];batch.state=lambda *args,**kwargs:None
    monkeypatch.setattr(entry.subprocess,'run',lambda *args,**kwargs:pytest.fail('invalid stage launched'))
    command=['python','stock.py','--control',str(batch.args.control/'stock'),
        '--hot',str(batch.args.hot/'stock')]
    command[command.index(root_option)+1]=str(batch.args.control if root_option=='--control' else batch.args.hot)
    with pytest.raises(ValueError,match='阶段'):batch.guarded('score',command)


def test_formal_batch_bounds_processes_and_accepts_the_full_calendar(tmp_path,monkeypatch):
    import json
    from types import SimpleNamespace
    from algobench import formal_factor_run_schedule as schedule
    days=[f'2026-05-{day:02}' for day in range(6,16)]
    batch=object.__new__(entry.Batch)
    batch.args=SimpleNamespace(batch='B',attempt='r01',control=tmp_path,hot=tmp_path/'hot',
        output=Path('/output'),skip_date=None)
    batch.schedule=dict(stocks=[],b_dates=days);batch.cache_roots=[];batch.result_roots=[]
    batch.pub=SimpleNamespace(read_json=lambda path:dict(canonical_dates=days))
    batch.common=lambda *args,**kwargs:['--attempt','r01']
    dispatched=[];loaded=[];states=[]
    def guard(label,command):
        if label.startswith('batch-run'):
            selected=json.loads(Path(command[command.index('--date-file')+1]).read_bytes())
            dispatched.append(selected)
    batch.guarded=guard;batch.state=lambda *args,**kwargs:states.append((args,kwargs))
    monkeypatch.setattr(entry.production,'production_manifest',lambda:{})
    monkeypatch.setattr(schedule,'ReceiptStore',lambda *args,**kwargs:
        SimpleNamespace(load=lambda day,source:loaded.append((day,source)) or {}))
    batch.run()
    assert list(map(len,dispatched))==[4,4,2]
    assert [day for chunk in dispatched for day in chunk]==days
    assert set(day for day,source in loaded)==set(days)
    assert states[-1][1]['accepted_count']==10
