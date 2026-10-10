import importlib.util
from pathlib import Path
import pandas as pd
import numpy as np
import pytest

spec=importlib.util.spec_from_file_location('compare_exact',Path(__file__).resolve().parents[3]/'scripts/compare_raw_bank_exact.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_exact_comparison_covers_tiny_changes_nans_infinities_and_large_integers():
    a=pd.DataFrame(dict(date=['2026-06-30']*4,code=['000001','000002','000003','000004'],
        factor=[1.,np.nan,np.inf,0.],diag__seq=[2**60]*4))
    b=a.copy()
    b.loc[0,'factor']=np.nextafter(1.,2.)
    b.loc[1,'factor']=0.
    b.loc[2,'factor']=-np.inf
    b.loc[3,'diag__seq']+=1
    summary,values=module.compare(a,b)
    assert len(values)==4 and summary.nan_mismatch.sum()==1
    assert set(values.column)=={'factor','diag__seq'}
    _,unchanged=module.compare(a,a.iloc[::-1])
    assert unchanged.empty


def test_exact_comparison_requires_all_keys_and_all_numeric_columns():
    a=pd.DataFrame(dict(date=['2026-06-30'],code=['000001'],diag__x=[1.]))
    with pytest.raises(ValueError,match='keys'):
        module.compare(a,a.assign(code='000002'))
    with pytest.raises(ValueError,match='columns'):
        module.compare(a,a.drop(columns='diag__x'))
