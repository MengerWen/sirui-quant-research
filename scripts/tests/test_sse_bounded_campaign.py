import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PATH=Path(__file__).resolve().parents[1]/'run_sse_bounded_campaign.py'
spec=importlib.util.spec_from_file_location('bounded_sse_test',PATH)
entry=importlib.util.module_from_spec(spec);sys.modules[spec.name]=entry;spec.loader.exec_module(entry)


def request(tmp_path,index,days):
    path=tmp_path/f'{index}.request.json'
    value=dict(execution_revision='revision',command=['python','guard','--','python',
        str(entry.production.ROOT/'scripts/run_sse_public340_factor_production.py'),'run',
        '--expected-revision','revision','--control','control','--hot','hot','--output','output',
        '--attempt',str(index),'--formal-production',*[part for day in days for part in ('--date',day)]],
        launch_path=str(tmp_path/f'{index}.launch.json'),exit_path=str(tmp_path/f'{index}.exit.json'),
        log=str(tmp_path/f'{index}.log'))
    path.write_text(json.dumps(value))
    return path,value,str(index),days


def plan(tmp_path,days,requests):
    value=dict(execution_revision='revision',control='control',hot='hot',output='output',
        controller=str(tmp_path/'controller'),dates=days,requests=[str(row[0]) for row in requests])
    path=tmp_path/'plan.json';path.write_text(json.dumps(value))
    return path,value


def test_plan_rejects_overlap_reordering_and_more_than_four_days(tmp_path,monkeypatch):
    days=[f'2026-05-{day:02}' for day in range(6,12)]
    rows=[request(tmp_path,0,days[:4]),request(tmp_path,1,days[4:])]
    path,_=plan(tmp_path,days,rows)
    def checked(path):
        row=next(row for row in rows if row[0]==Path(path))
        return row[1],row[2]
    monkeypatch.setattr(entry.guarded,'checked_request',checked)
    assert entry.checked_plan(path)[0]['dates']==days
    rows[1][1]['command']+=['--date',days[0]]
    with pytest.raises(ValueError):entry.checked_plan(path)
    rows[:]=[request(tmp_path,0,days)]
    path,_=plan(tmp_path,days,rows)
    with pytest.raises(ValueError,match='四日'):entry.checked_plan(path)


def test_child_failure_stops_queue_and_signed_recovery_does_not_recompute(tmp_path):
    days=['2026-05-06','2026-05-07']
    rows=[request(tmp_path,0,days[:1]),request(tmp_path,1,days[1:])]
    _,value=plan(tmp_path,days,rows)
    accepted=set();calls=[]
    store=SimpleNamespace(load=lambda day,source:{} if day in accepted else None)
    def execute(path):
        row=next(row for row in rows if row[0]==path)
        calls.append(path)
        if row is rows[1]:return 17
        Path(row[1]['launch_path']).write_text(json.dumps(dict(request_sha256=row[2])))
        Path(row[1]['exit_path']).write_text(json.dumps(dict(request_sha256=row[2],exit_codes=[0])))
        accepted.update(row[3]);return 0
    with pytest.raises(RuntimeError,match='17'):entry.execute_requests(value,'plan',rows,store,execute=execute)
    assert calls==[row[0] for row in rows]
    calls.clear()
    with pytest.raises(RuntimeError):entry.execute_requests(value,'plan',rows,store,execute=execute)
    assert calls==[rows[1][0]]
    accepted.clear()
    with pytest.raises(ValueError,match='完整签收'):entry.execute_requests(value,'plan',rows,store,execute=execute)
    assert calls==[rows[1][0]]


def test_inflight_request_is_not_started_twice(tmp_path):
    rows=[request(tmp_path,0,['2026-05-06'])]
    _,value=plan(tmp_path,rows[0][3],rows)
    Path(rows[0][1]['launch_path']).write_text('{}')
    def execute(path):raise AssertionError('ambiguous stage must not be relaunched')
    with pytest.raises(ValueError,match='禁止重复启动'):
        entry.execute_requests(value,'plan',rows,None,execute=execute)
