from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pandas as pd

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import benchmark_factor_day_prefetch as benchmark
import run_sse_adapter_acceptance as acceptance


def test_persistent_comparison_pool_keeps_certified_stock_and_table_identities(monkeypatch):
    verify=benchmark.verify
    frame=pd.DataFrame({'code':['600001','600002','600001'],
        'seq':pd.Series([2**53+7,2**53+9,2**53+8],dtype='int64'), 'volume':[1.,float('nan'),-0.]})
    fields=tuple(frame.columns)
    monkeypatch.setattr(verify,'FIELDS',{'order':fields})
    monkeypatch.setattr(acceptance,'read_certified_pages',lambda paths:frame.copy())
    monkeypatch.setattr(acceptance,'scope_sample',lambda:dict(wall=time.perf_counter(),
        cpu_seconds=time.process_time(),memory_bytes=0,memory_peak_bytes=123))
    current={code:part.iloc[::-1].copy() for code,part in frame.groupby('code')}
    raw=SimpleNamespace(table_frames={'order':current})
    expected=[]
    for code,part in sorted(current.items()):
        identity=verify.stock_row_identity(part,fields,frame.dtypes.to_dict())
        expected.append((code,identity))
    with ThreadPoolExecutor(max_workers=2) as pool:
        result=verify.compare_table(raw,[], 'order',executor=pool,executor_workers=2)
    assert result['equal'] and result['current_sha256']==verify.content_hash(expected)
    assert result['current_rows']==3 and result['workers']==2
    assert verify.NEW is None and verify.OLD is None
