from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import _factor_speed_storage as storage


def test_bounded_task_reserves_its_own_control_and_keeps_the_system_and_failure_margins(monkeypatch):
    base=dict(conservative_peak_bytes=220_000_000_000,admitted=False,
        account={'details':{'quota':{'quota':644_245_094_400}}},
        system_quota={'available_bytes':4*1024**3},hot_bytes=100)
    monkeypatch.setattr(storage,'storage_inventory',lambda *a,**k:base)
    monkeypatch.setattr(storage,'local_bytes',lambda _:1000)
    objects=SimpleNamespace(page=lambda *a,**k:dict(rows=[dict(key='proof.json',bytes=100)],complete=True))
    monkeypatch.setattr(storage,'client',lambda _:objects)
    result=storage.benchmark_storage(storage.HOT_ROOT/'case')
    assert result['admitted'] and result['required_system_free_bytes']==3*1024**3+storage.CONTROL_LIMIT-1000
    assert result['conservative_peak_bytes']==220_000_000_100
    base['system_quota']['available_bytes']=3*1024**3
    assert not storage.benchmark_storage(storage.HOT_ROOT/'case')['admitted']
    with pytest.raises(ValueError,match='namespace'):
        storage.benchmark_storage('/unregistered')
