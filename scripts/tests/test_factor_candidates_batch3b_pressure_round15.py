import json
import subprocess
from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import run_factor_candidates_batch3b_pressure_round15 as pressure


def test_pressure_entry_imports_with_only_its_trading_and_storage_dependencies():
    code = '''import builtins,sys
sys.path.insert(0,'scripts')
original=builtins.__import__
def trading_import(name,*args,**kwargs):
    if name.startswith('sklearn') or name.startswith('algobench.ml') or name=='prepare_szse344_model_inputs':
        raise ImportError('pressure import requested a model dependency: '+name)
    return original(name,*args,**kwargs)
builtins.__import__=trading_import
import run_factor_candidates_batch3b_pressure_round15
'''
    result=subprocess.run([sys.executable,'-B','-c',code],cwd=Path(__file__).resolve().parents[2],
                          capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stderr


def test_diagnostic_query_uses_one_approved_day_and_etf_with_limit_and_no_time_filter():
    for code in pressure.PROBE_CODES:
        sql = pressure.diagnostic_sql(code)
        assert "date = '2026-06-30'" in sql and sql.endswith('LIMIT 5')
        assert f"code >= '{code}' AND code <= '{code}'" in sql
        assert not any(x in sql.upper() for x in ('ORDER BY','OFFSET',' IN (','COUNT(', 'SUM('))
        assert 'data_time >=' not in sql
    with pytest.raises(ValueError,match='unapproved'):
        pressure.diagnostic_sql('159915')


def test_two_empty_trade_probes_establish_absence_and_preserve_one_query_for_clock_followup(tmp_path,monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(pressure,'require',lambda args:{'status':'passed'})
    monkeypatch.setattr(pressure,'native_readback',lambda *a:None)
    calls=[]
    def query(sql,columns,budget,*,stage,day):
        calls.append(sql)
        budget.reserve()
        budget.record(dict(query_count=1,bytes_read=0,read_rows=0,retained_rows=0))
        return pd.DataFrame(columns=columns)
    monkeypatch.setattr(pressure,'bounded_snapshot_sql',query)
    pressure.diagnose(SimpleNamespace(root=tmp_path,revision='revision',account='wenjie'))
    proof=json.loads((tmp_path/'diagnostic.json').read_text(encoding='utf-8'))
    assert proof['status']=='confirmed_absence_in_probed_ETFs'
    assert proof['diagnostic_queries']==2 and proof['remaining_diagnostic_queries']==1
    assert len(calls)==2 and all('FROM trade' in sql for sql in calls)
    assert all(r['source_time_basis'] is None and r['run_id'] is None for r in proof['probes'])
    ledger=[json.loads(line) for line in (tmp_path/'diagnostic-budget/queries.jsonl').read_text(encoding='utf-8').splitlines()]
    assert len(ledger)==2 and all(r['table']=='trade' for r in ledger)


def test_empty_window_ceiling_uses_all_764_times_nine_etf_days_and_excludes_known_direction_days():
    rows = [dict(date='2026-07-15',empty_window=True)]*343
    assert not pressure.empty_stop(rows)['stop']
    rows += [dict(date='2026-07-13',empty_window=True)]*9
    assert not pressure.empty_stop(rows)['stop']
    rows += [dict(date='2026-07-14',empty_window=True)]*9
    assert pressure.empty_stop(rows)['empty_etf_days'] == 343
    rows += [dict(date='2026-07-16',empty_window=True)]
    assert pressure.empty_stop(rows)['stop']


def test_verified_trade_clock_conversion_preserves_the_research_window(tmp_path,monkeypatch):
    source = pressure
    import factor_candidates_batch3b_trades as trades
    from snapshot.io import StreamMetrics
    seen = []
    def read(spec, **kwargs):
        seen.append(spec)
        kwargs['metrics'].query_count = 1
        return {'510050':pd.DataFrame(dict(code=['510050'],channel_no=[1],seq=[1],
            data_time=['2026-06-30 17:34:59'],price=[1.],qty=[100],side=['B']))}
    monkeypatch.setattr(trades,'load_table_code_range',read)
    identities=[]
    path=tmp_path/'query.json'
    frame, metrics = source.query_etf_trade('2026-06-30','510050','revision',path,
        identity_check=lambda revision:identities.append(revision),clock_offset_hours=8)
    assert identities == ['revision'] and metrics.query_count == 1
    assert str(seen[0].data_time_intervals[0].start_inclusive).startswith('2026-06-30 17:30')
    assert frame.data_time.iloc[0] == pd.Timestamp('2026-06-30 09:34:59')
    value = source.math3.trade_flows(frame,'2026-06-30',['510050'])
    assert value.loc['510050','net_flow'] == 100.
    with pytest.raises(ValueError,match='verified'):
        source.query_etf_trade('2026-06-30','510050','revision',tmp_path/'bad.json',
            identity_check=lambda revision:None,clock_offset_hours=3)


def test_complete_signed_primitive_recovery_does_not_create_workers_or_queries(tmp_path,monkeypatch):
    from types import SimpleNamespace
    import run_factor_candidates_batch3b_compute as compute
    from algobench.read_cache import sha256_file
    old=tmp_path/'old';old.mkdir()
    frame=pd.DataFrame(dict(date=['2026-06-30'],etf=['510050'],net_flow=[float('nan')]))
    file=compute.source.batch2.base.write_frame(frame,old/'etf-2026-06-30.parquet')
    receipt=dict(contract='batch3b-etf-flow-v1',date='2026-06-30',file=file,
                 preregister_sha256=sha256_file(compute.PRE))
    (old/'etf-2026-06-30.json').write_text(json.dumps(receipt),encoding='utf-8')
    monkeypatch.setattr(compute,'ProcessPoolExecutor',lambda **kw:pytest.fail('signed recovery must not fork'))
    args=SimpleNamespace(root=tmp_path/'new',primitive_roots=[old],require_complete_primitives=True,revision='revision')
    actual,rows=compute.primitives(args,['2026-06-30'],'etf')
    pd.testing.assert_frame_equal(actual,frame)
    assert rows==[receipt]
    with pytest.raises(ValueError,match='coverage is incomplete'):
        compute.primitives(args,['2026-06-30','2026-07-08'],'etf')


def test_daily_empty_and_direction_missing_inputs_are_signed_and_reused_without_requery(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from snapshot.io import StreamMetrics
    monkeypatch.setattr(pressure,'require',lambda args:None)
    monkeypatch.setattr(pressure,'identity',lambda *a:None)
    monkeypatch.setattr(pressure,'missing_dates',lambda:['2026-06-30','2026-07-13'])
    monkeypatch.setattr(pressure,'ETFS',pressure.PROBE_CODES)
    monkeypatch.setattr(pressure,'native_readback',lambda *a:None)
    calls=[]
    def query(day,etf,*a,**kw):
        calls.append((day,etf))
        frame=(pd.DataFrame(columns=pressure.COLUMNS) if day=='2026-06-30' else
            pd.DataFrame(dict(code=[etf],channel_no=[1],seq=[1],data_time=[day+' 09:30:01'],
                              price=[1.],qty=[100],side=[None])))
        return frame,StreamMetrics()
    monkeypatch.setattr(pressure,'query_etf_trade',query)
    (tmp_path/'diagnostic.json').write_text(json.dumps(dict(status='confirmed_absence_in_probed_ETFs')),encoding='utf-8')
    args=SimpleNamespace(root=tmp_path,revision='revision',account='wenjie')
    pressure.acquire(args)
    assert len(calls)==4
    summary=json.loads((tmp_path/'acquisition.json').read_text(encoding='utf-8'))
    assert summary['empty_window_gate']['empty_etf_days']==2
    assert summary['daily_counts'][1]['direction_below_95']==2
    for day in ['2026-06-30','2026-07-13']:
        frame=pd.read_parquet(tmp_path/'work/primitives'/('etf-'+day+'.parquet'))
        assert frame.net_flow.isna().all() and str(frame.net_flow.dtype)=='float64'
    pressure.acquire(args)
    assert len(calls)==4
    path=tmp_path/'ETF-scalars/2026-06-30.json'
    altered=json.loads(path.read_text(encoding='utf-8'));altered['510050']['telemetry']['query_count']=999
    path.write_text(json.dumps(altered),encoding='utf-8')
    with pytest.raises(ValueError,match='signed payload differs'):
        pressure.acquire(args)
