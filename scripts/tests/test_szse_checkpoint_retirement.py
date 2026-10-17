from pathlib import Path
import gzip
import json
import os
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import retire_szse_replay_checkpoints as module


def payload(path,value):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_bytes(gzip.compress(json.dumps(value).encode(),mtime=0))


def fixture(root):
    for name,value in (('impact-full',1.),('impact-full-r02',2.)):
        part=root/(name+'-part.json.gz')
        payload(part,dict(records=[dict(code='000725',values={'A':[0.],'ACB':[value],'B':[value]})]))
        payload(root/(name+'.json.gz'),dict(complete=True,errors=[],mode='impact',scope='full',stocks=1,
            temporal_state_contract='current' if name.endswith('r02') else None,columns=['factor'],
            parts=[dict(path=str(part),sha256=module.digest(part),stocks=1)]))
    for name,value in (('B-canary-checkpoints',1.),('impact-pilot-r03-checkpoints',2.)):
        payload(root/name/'000725.json.gz',dict(columns=['factor'],record=dict(code='000725',values={'B':[value]})))


def test_checkpoint_retirement_verifies_both_contracts_and_redirects_before_replay(tmp_path,monkeypatch):
    root=tmp_path.resolve();fixture(root)
    monkeypatch.setattr(os,'getuid',lambda:root.stat().st_uid,raising=False)
    monkeypatch.setattr(module,'no_references',lambda *args,**kwargs:None)
    result=module.retire(root,expected_stocks=1)
    assert result['retired_checkpoints']==2 and result['removed_logical_bytes']>0
    target=root/'B-canary-checkpoints/000725.json.gz'
    assert not target.exists()
    with pytest.raises(ValueError,match='已退役.*impact-full-r02'):
        module.read_checkpoint(target)
    again=module.retire(root,expected_stocks=1)
    assert again==result
    registry=root/'checkpoint-retirement.json'
    value=json.loads(registry.read_text(encoding='utf-8'));value['targets'][0]['sha256']='changed'
    registry.write_text(json.dumps(value),encoding='utf-8')
    with pytest.raises(ValueError,match='摘要不符'):
        module.read_checkpoint(target)


def test_changed_or_unregistered_checkpoint_is_preserved(tmp_path,monkeypatch):
    root=tmp_path.resolve();fixture(root)
    monkeypatch.setattr(os,'getuid',lambda:root.stat().st_uid,raising=False)
    monkeypatch.setattr(module,'no_references',lambda *args,**kwargs:None)
    target=root/'B-canary-checkpoints/000725.json.gz'
    payload(target,dict(columns=['factor'],record=dict(code='000725',values={'B':[99.]})))
    with pytest.raises(ValueError,match='数值'):
        module.retire(root,expected_stocks=1)
    assert target.exists() and not (root/'checkpoint-retirement.json').exists()
    with pytest.raises(FileNotFoundError):
        module.read_checkpoint(root/'unknown-checkpoints/000001.json.gz')
