from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

import run_sse_public340_calibration as job
from algobench import formal_exactness_native as native
from algobench import formal_sse_production
from algobench.formal_array_native import ArrayNativeExecution, current_array_native_execution


@pytest.mark.parametrize('failed',[False,True])
def test_stock_identity_uses_its_frozen_object_build_and_restores_scope(monkeypatch,failed):
    class Library:
        def hashes(self,series):return np.full(len(series),17,np.uint64)
    library=Library()
    monkeypatch.setattr(native,'load_exact_object_library',lambda path:library)
    monkeypatch.setattr(job,'STATE',dict(exact_object_build='object-build'))
    monkeypatch.setattr(job,'profile_worker_call',lambda phase,function,*args:function(*args))
    values=pd.Series([[{'seq':1}]],dtype=object)
    def stock(code):
        assert not current_array_native_execution().enabled
        assert native.native_object_column_hashes(values).tolist()==[17]
        if failed:raise RuntimeError('collection failed')
        return dict(status='ok',code=code)
    monkeypatch.setattr(job,'stock_worker',stock)
    if failed:
        with pytest.raises(RuntimeError,match='collection failed'):
            job.measured_stock_worker('600000')
    else:
        assert job.measured_stock_worker('600000')['status']=='ok'
    assert native.native_object_column_hashes(values) is None


def test_object_build_identity_keeps_the_frozen_library_digest(monkeypatch):
    expected=dict(library_sha256='object-so',source_sha256='object-source')
    monkeypatch.setattr(native,'load_exact_object_library',lambda path:SimpleNamespace(identity=expected))
    campaign=object.__new__(job.Calibration)
    campaign.a=SimpleNamespace(exact_object_build='object-build')
    assert campaign.exact_object_identity()==dict(build_manifest='object-build',library=expected)


@pytest.mark.parametrize('reference,enabled',[(False,True),(True,True),(False,False)])
def test_sse_stock_only_enables_frozen_arrays_in_candidate(monkeypatch,reference,enabled):
    import sys
    from algobench import formal_worker_memory

    settings=ArrayNativeExecution(enabled=True,build_manifest='arrays/BUILD.json')
    monkeypatch.setattr(formal_sse_production,'_WORKER',dict(native_arrays=settings))
    monkeypatch.setattr(formal_worker_memory,'begin_worker_stock',lambda date:{})
    monkeypatch.setitem(sys.modules,'resource',SimpleNamespace(RUSAGE_CHILDREN=0,getrusage=lambda _: (0.,0.)))
    monkeypatch.setattr(formal_sse_production,'_score_stock',
        lambda *args,**kwargs: dict(arrays=current_array_native_execution()))
    result=formal_sse_production.score_stock(SimpleNamespace(date='2024-10-29',input_rows=0),
        SimpleNamespace(excluded=False),reference=reference,use_native_arrays=enabled)
    assert result['arrays']==(settings if enabled and not reference else ArrayNativeExecution())
    assert not current_array_native_execution().enabled
