from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from compare_open5m_registered_panels import compare_registered


def panel(values):
    return pd.DataFrame(dict(date=['2026-03-19']*len(values),code=[str(i).zfill(6) for i in range(len(values))],value=values))


def test_bitwise_mode_detects_signed_zero_and_one_ulp_without_tolerance():
    left=panel([0.,1.,np.nan]);right=panel([-0.,np.nextafter(1.,2.),np.nan])
    row=compare_registered(left,right,['value'],relative_tolerance=0,bitwise=True)[0]
    assert row['exact_cells']==1 and row['accepted_cells']==1 and row['outside_tolerance_cells']==2
    assert row['nan_mismatches']==0 and row['max_absolute_change']==np.nextafter(1.,2.)-1.
    assert compare_registered(left,right,['value'])[0]['accepted_cells']==3


def test_missing_state_and_stock_key_alignment_are_exact():
    left=panel([1.,np.nan]);right=panel([1.,2.]).iloc[::-1]
    row=compare_registered(left,right,['value'],relative_tolerance=0,bitwise=True)[0]
    assert row['nan_mismatches']==1 and row['outside_tolerance_cells']==1
    right.loc[right.index[0],'code']='999999'
    with pytest.raises(ValueError,match='keys differ'):
        compare_registered(left,right,['value'],relative_tolerance=0,bitwise=True)


def test_bitwise_mode_rejects_tolerance_and_infinite_values():
    with pytest.raises(ValueError,match='zero tolerance'):
        compare_registered(panel([1.]),panel([1.]),['value'],bitwise=True)
    with pytest.raises(ValueError,match='finite or NaN'):
        compare_registered(panel([1.]),panel([np.inf]),['value'],relative_tolerance=0,bitwise=True)
