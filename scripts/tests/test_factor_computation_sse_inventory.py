from pathlib import Path
import sys
from types import SimpleNamespace
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import inspect_factor_computation_sse_inputs as inventory


def test_admission_includes_known_writes_and_preserves_all_control_reservations(monkeypatch):
    monkeypatch.setattr(inventory,'local_bytes',lambda _:0)
    monkeypatch.setattr(inventory,'quota',lambda:dict(available_bytes=inventory.REQUIRED_FREE+8*1024**2))
    objects=SimpleNamespace(page=lambda prefix,**kw:dict(rows=[dict(key=prefix+'one',bytes=100)],complete=True),
        account=lambda:dict(size=1000,details=dict(quota=dict(quota=100_000_000_000))))
    result=inventory.storage_inventory(objects)
    assert result['admitted'] and result['known_write_bytes']==200
    assert result['conservative_peak_bytes']==1000+200+16*1024**2+72_000_000_000
    monkeypatch.setattr(inventory,'quota',lambda:dict(available_bytes=inventory.REQUIRED_FREE))
    assert not inventory.storage_inventory(objects)['admitted']


def test_inventory_rejects_repeated_object_pages():
    objects=SimpleNamespace(page=lambda prefix,**kw:dict(rows=[dict(key=prefix+'one',bytes=1)],
        complete=False,next_token='same'))
    with pytest.raises(ValueError,match='invalid objects'):inventory.storage_inventory(objects)


def test_h2_control_reservation_counts_retained_and_remaining_bytes_once(monkeypatch):
    retained=20*1024**2
    monkeypatch.setattr(inventory,'local_bytes',lambda path:retained if path==inventory.CONTROL.parent else 0)
    monkeypatch.setattr(inventory,'quota',lambda:dict(available_bytes=inventory.REQUIRED_FREE-retained))
    objects=SimpleNamespace(page=lambda prefix,**kw:dict(rows=[],complete=True),
        account=lambda:dict(size=1000,details=dict(quota=dict(quota=100_000_000_000))))
    args=dict(task_budget=5_000_000_000,control_budget=100*1024**2,control_within_h2=True)
    assert inventory.storage_inventory(objects,**args)['admitted']
    monkeypatch.setattr(inventory,'quota',lambda:dict(available_bytes=inventory.REQUIRED_FREE-retained-1))
    assert not inventory.storage_inventory(objects,**args)['admitted']
