import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_guarded_request as runner


def request(tmp_path):
    root=tmp_path/'repo';(root/'scripts').mkdir(parents=True)
    entry=root/'scripts/business.py';entry.write_text('print(1)')
    command=['python',str(root/'scripts/run_guarded.py'),'--memory-max','100G',
        '--memory-swap-max','0','--cpu-quota','1600%','--trading-window','freeze',
        '--lock-name','heavy_task','--watchdog-check-interval','30','--watchdog-cpu-progress',
        '--','python',str(entry)]
    value=dict(command=command,execution_revision='revision',launch_path=str(tmp_path/'launch.json'),
        exit_path=str(tmp_path/'exit.json'),environment={'OMP_NUM_THREADS':'1'})
    path=tmp_path/'request.json';path.write_text(json.dumps(value))
    return root,path,value


@pytest.mark.parametrize('flag,value',[('--memory-max','128G'),('--cpu-quota','3200%'),
    ('--trading-window','none'),('--watchdog-check-interval','600')])
def test_stage_requires_the_formal_shared_resource_and_monitoring_contract(tmp_path,flag,value):
    root,path,document=request(tmp_path)
    document['command'][document['command'].index(flag)+1]=value
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError,match='配置不一致'):runner.checked_request(path,root)


@pytest.mark.parametrize('exit_code',[0,7])
def test_stage_records_its_exact_command_and_actual_exit(tmp_path,monkeypatch,exit_code):
    root,path,document=request(tmp_path)
    monkeypatch.setattr(runner,'ROOT',root)
    def output(command,**kwargs):
        return 'revision\n' if command[1]=='rev-parse' else 'main\n' if command[1]=='branch' else ''
    monkeypatch.setattr(runner.subprocess,'check_output',output)
    seen=[]
    def run(command,**kwargs):
        seen.append(command);assert kwargs['env']['OMP_NUM_THREADS']=='1'
        return SimpleNamespace(returncode=exit_code)
    monkeypatch.setattr(runner.subprocess,'run',run)
    assert runner.execute(path)==exit_code
    launch=json.loads(Path(document['launch_path']).read_text())
    stopped=json.loads(Path(document['exit_path']).read_text())
    assert launch['command']==seen[0]==document['command']
    assert stopped['exit_codes']==[exit_code] and stopped['request_sha256']==launch['request_sha256']
    with pytest.raises(ValueError,match='独立'):runner.execute(path)


def test_stage_binds_a_shared_fifteen_slot_allocation_to_its_guard(tmp_path):
    root,path,document=request(tmp_path)
    document['cpu_slots']=15
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError,match='配置不一致'):runner.checked_request(path,root)
    document['command'][document['command'].index('--cpu-quota')+1]='1500%'
    path.write_text(json.dumps(document))
    assert runner.checked_request(path,root)[0]['cpu_slots']==15
    document['cpu_slots']=17
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError,match='共享CPU槽'):runner.checked_request(path,root)
