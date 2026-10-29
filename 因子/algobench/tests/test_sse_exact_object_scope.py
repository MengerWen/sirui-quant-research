import os

import numpy as np
import pandas as pd
import pytest

from algobench.formal_array_native import current_array_native_execution
from algobench.formal_exactness import frame_exactness_identity
from algobench import formal_exactness_native as native


def test_object_scope_restores_after_error_and_keeps_array_settings(monkeypatch):
    class Library:
        def hashes(self,series):return np.full(len(series),17,np.uint64)
    library=Library()
    monkeypatch.setattr(native,'load_exact_object_library',lambda path:library)
    values=pd.Series([[{'quantity':1}],[]],dtype=object)
    assert native.native_object_column_hashes(values) is None
    with pytest.raises(RuntimeError),native.exact_object_execution('frozen-build'):
        assert not current_array_native_execution().enabled
        assert native.native_object_column_hashes(values).tolist()==[17,17]
        with native.exact_object_execution(None):
            assert native.native_object_column_hashes(values) is None
        raise RuntimeError('collector error')
    assert native.native_object_column_hashes(values) is None


def test_object_only_scope_preserves_complete_v1_identity():
    path=os.environ.get('SIRUI_EXACT_OBJECT_NATIVE_MANIFEST')
    if not path:pytest.skip('requires the frozen Linux object build')
    frame=pd.DataFrame(dict(ids=np.arange(4),events=pd.Series([
        [],[{'seq':np.int64(7),'ts':pd.Timestamp('2026-06-30 09:30:00')}],None,
        {'quantity':-0.,'text':'中😀'}],dtype=object),side=['B','S','B','S']))
    expected=frame_exactness_identity(frame)
    with native.exact_object_execution(path):
        assert not current_array_native_execution().enabled
        assert frame_exactness_identity(frame)==expected
