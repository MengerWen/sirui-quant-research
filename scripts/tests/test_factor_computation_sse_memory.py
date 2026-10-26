from pathlib import Path
import sys
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import verify_factor_computation_sse_inputs as check


def test_stock_comparison_checks_missing_extra_and_changed_rows(monkeypatch):
    reference=pd.DataFrame(dict(code=['600000','600000'],seq=[1,2],quantity=[2.,4.]))
    monkeypatch.setattr(check,'OLD',reference)
    monkeypatch.setattr(check,'GROUPS',reference.groupby('code').indices)
    monkeypatch.setattr(check,'DTYPES',reference.dtypes.to_dict())
    monkeypatch.setattr(check,'TABLE','test')
    monkeypatch.setitem(check.FIELDS,'test',tuple(reference.columns))
    monkeypatch.setattr(check,'NEW',{'600000':reference.iloc[::-1]})
    assert check.compare_stock('600000')['equal']
    monkeypatch.setattr(check,'NEW',{})
    assert not check.compare_stock('600000')['equal']
    monkeypatch.setattr(check,'NEW',{'600001':reference.assign(code='600001')})
    assert not check.compare_stock('600001')['equal']
    monkeypatch.setattr(check,'NEW',{'600000':reference.assign(quantity=3.)})
    assert not check.compare_stock('600000')['equal']


def test_reference_cleanup_preserves_unregistered_files(tmp_path, monkeypatch):
    monkeypatch.setattr(check,'HOT',tmp_path)
    day='2024-10-08';directory=tmp_path/day;directory.mkdir()
    unexpected=directory/'unregistered';unexpected.write_bytes(b'preserve')
    with pytest.raises(ValueError,match='unregistered'):
        check.release_reference_day(None,day,dict(pages=[dict(date=day,table='order',sha256='x')]))
    assert unexpected.read_bytes()==b'preserve'
