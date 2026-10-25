from pathlib import Path
from types import SimpleNamespace
import sys
import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from run_sse_adapter_acceptance import compare_input
from run_sse_adapter_acceptance import public_sequence_mapping
from algobench.event_prestate import _PostStateFrame


def test_native_codes_keep_original_decode_split_and_missing_semantics():
    from run_sse_adapter_acceptance import normalized_native_codes
    samples=[[b'600001.XSHG','600001.XSHG',600001,'688001',b'688001'],
        [None,np.nan,pd.NA,'600001'],[],['600001']*100]
    for values in samples:
        source=pd.Series(values,index=np.arange(len(values))*3,name='code',dtype=object)
        expected=source.map(lambda x:(x.decode() if isinstance(x,bytes) else str(x)).split('.')[0])
        actual=normalized_native_codes(source)
        pd.testing.assert_series_equal(actual,expected,check_names=False)


def test_parallel_certified_page_decoding_keeps_order_schema_and_values(tmp_path):
    from run_sse_adapter_acceptance import read_certified_pages
    frames=[pd.DataFrame(dict(code=[b'600001',b'688001'],seq=np.array([i*2,i*2+1],dtype=np.int64),
        qty=np.array([2**53+1,7],dtype=np.int64))) for i in range(19)]
    paths=[tmp_path/f'{i}.parquet' for i in range(len(frames))]
    for frame,path in zip(frames,paths):
        frame.to_parquet(path,index=False)
    expected=pd.concat([pd.read_parquet(p) for p in paths],ignore_index=True)
    pd.testing.assert_frame_equal(read_certified_pages(paths),expected,check_exact=True)


def test_parallel_hot_validation_keeps_audit_order_and_sequential_missing_restore(monkeypatch,tmp_path):
    pytest.importorskip('resource')
    import hashlib
    import certify_sse_native_replay_r2 as certification
    day='2026-06-30';folder=tmp_path/day;folder.mkdir()
    pages=[];expected={};missing=3
    for i in range(9):
        table=('order','trade','cancel')[i%3]
        body=('certified-page-'+str(i)).encode()
        path=folder/f'{table}-{i:04}.parquet'
        if i!=missing:path.write_bytes(body)
        pages.append(dict(date=day,table=table,bytes=len(body),sha256=hashlib.sha256(body).hexdigest()))
        expected.setdefault(table,[]).append(path)
    restored=tmp_path/'restored.parquet';restored.write_bytes(b'certified-page-3')
    calls=[]
    def read(entry,hot):
        calls.append(entry)
        return restored,'verified_test_source'
    monkeypatch.setattr(certification,'read_verified',read)
    assert dict(certification.stage_day(day,{'pages':pages},tmp_path,verify_workers=4))==expected
    assert calls==[pages[missing]]
    pages[7]={**pages[7],'sha256':'0'*64}
    with pytest.raises(certification.CacheIntegrityError,match='hot source differs'):
        certification.stage_day(day,{'pages':pages},tmp_path,verify_workers=4)
    assert len(calls)==1


def value():
    frame = pd.DataFrame(dict(order_id=[1,2], scalar=[0.,np.nan], depth=[[1,2],[]],
        children=[[dict(seq=3,qty=4)],[]], missing=pd.array([1,None],dtype='Int64')))
    pre = frame.copy(deep=True)
    post = frame.copy(deep=True)
    pre.attrs = dict(contract='public',szse_post_state_frame=_PostStateFrame(post))
    return SimpleNamespace(events=frame.copy(),lifecycle=frame.copy(),event_prestate=pre)


def test_batched_identity_keeps_bits_nested_cells_null_masks_attrs_and_poststate():
    a,b = value(),value()
    assert all(v['equal'] for v in compare_input(a,b).values())
    b.events.loc[0,'scalar'] = -0.
    b.lifecycle.loc[1,'missing'] = 1
    b.event_prestate.attrs['contract'] = 'other'
    b.event_prestate.attrs['szse_post_state_frame'].frame.at[0,'children'] = [dict(seq=3,qty=5)]
    result = compare_input(a,b)
    assert result['events']['changed_columns'] == ['scalar']
    assert result['lifecycle']['changed_columns'] == ['missing']
    assert result['event_prestate']['attrs_changed'] == ['contract']
    assert result['poststate']['changed_columns'] == ['children']


def test_batched_identity_reports_index_column_order_and_dtype_separately():
    a,b = value(),value()
    b.events.index = [4,5]
    b.lifecycle['order_id'] = b.lifecycle.order_id.astype('int32')
    b.event_prestate = b.event_prestate.loc[:,list(reversed(b.event_prestate.columns))]
    result = compare_input(a,b)
    assert not result['events']['index_equal'] and result['events']['changed_columns'] == []
    assert result['lifecycle']['dtype_differences'] == dict(order_id=['int64','int32'])
    assert not result['event_prestate']['column_order']


def test_channel_coverage_is_checked_once_for_all_stock_endpoints():
    calls = []
    class Equity:
        def map_sequence(self, values):
            calls.append(values.tolist())
            return np.array([1,3,3,4],dtype=np.int64)
    truth = SimpleNamespace(map_sequence=lambda values:values//2)
    replay = SimpleNamespace(events=pd.DataFrame(dict(seq=[2,6,7,8])),
        orders={1:SimpleNamespace(initial_trades=[]), 2:SimpleNamespace(initial_trades=[(6,None,100,10)])})
    assert public_sequence_mapping(replay,truth,Equity()) == {1:1,3:3,4:4,2:2}
    assert calls == [[2,6,7,8]]


def test_smoke_reports_retired_inputs_before_loading_any_cache(tmp_path, monkeypatch):
    import pytest
    import run_sse_adapter_acceptance as runner
    monkeypatch.setattr(runner,'ROOT',tmp_path)
    (tmp_path/'storage-closeout.json').write_text('{"state":"retired_inputs"}')
    with pytest.raises(ValueError,match='验收输入已退役'):
        runner.smoke(SimpleNamespace())


def test_phase_wall_union_counts_parallel_intervals_once():
    from summarize_sse_adapter_acceptance import phase_summary
    rows = [dict(phases=dict(reconstruction=dict(cpu_seconds=4.,wall_seconds=4.,started_monotonic=1.,ended_monotonic=5.))),
            dict(phases=dict(reconstruction=dict(cpu_seconds=3.,wall_seconds=3.,started_monotonic=3.,ended_monotonic=6.))),
            dict(engine=dict(cpu_seconds=2.,wall_seconds=2.,started_monotonic=10.,ended_monotonic=12.))]
    result = phase_summary(rows)
    assert result['reconstruction']['cpu_seconds'] == 7.
    assert result['reconstruction']['wall_union_seconds'] == 5.
    assert result['reconstruction']['summed_worker_wall_seconds'] == 7.
    assert result['engine']['wall_union_seconds'] == 2.


def budget_task(code):
    import time
    if code == 'slow':
        time.sleep(5.)
    return dict(code=code,status='completed')


def test_budget_keeps_completed_result_and_terminates_only_its_worker_pool():
    import os
    import pytest
    import time
    from concurrent.futures import ProcessPoolExecutor
    from run_sse_adapter_acceptance import pool_run
    if os.name!='posix' or not hasattr(ProcessPoolExecutor,'terminate_workers'):
        pytest.skip('requires wenjie Python 3.14 guarded cgroup')
    start = time.monotonic()
    rows,timing = pool_run(budget_task,['fast','slow'],budget=.4)
    assert {r['code']:r['status'] for r in rows} == {'fast':'completed','slow':'error'}
    assert timing['completed_tasks'] == timing['budget_incomplete'] == 1
    assert time.monotonic()-start < 3.
