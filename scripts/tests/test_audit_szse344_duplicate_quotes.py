from pathlib import Path
import sys
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import audit_szse344_duplicate_quotes as audit
from audit_szse344_duplicate_quotes import duplicate_summary


def test_duplicate_audit_distinguishes_identical_projection_from_conflicting_quotes():
    base=dict(code='000001',source_event_time='2025-01-09 09:35:00',bid_price_1='10',bid_qty_1='100',
              ask_price_1='11',ask_qty_1='200',last_price='10.5')
    later={**base,'source_event_time':'2025-01-09 09:35:03'}
    frame=pd.DataFrame([base,{**base,'bid_price_1':'10.0'},later,{**later,'ask_qty_1':'300'}])
    result=duplicate_summary(frame,day='2025-01-09',code='000001')
    assert len(result)==1 and result[0]['duplicate_keys']==2
    assert result[0]['identical_keys']==result[0]['conflicting_keys']==1
    assert result[0]['rows_per_key_distribution']=={'2':2}
    assert result[0]['conflicting_fields']==['ask_qty_1']
    assert result[0]['examples'][0]['unique_projected_rows']==1
    assert result[0]['examples'][1]['unique_projected_rows']==2
    assert not set(result[0])&{'bid_price_1','ask_qty_1','last_price'}
    saved=[dict(date='2025-01-09',code='000001',source_event_time='2025-01-09 09:35:00',rows=2,
                unique_projected_rows=1,conflicting_fields=[]),
           dict(date='2025-01-09',code='000001',source_event_time='2025-01-09 09:35:03',rows=2,
                unique_projected_rows=2,conflicting_fields=['ask_qty_1'])]
    assert audit.summarize_saved_cases(saved,day='2025-01-09')==result


def test_code_distribution_reports_integer_and_stock_pool_contiguity():
    cases=[dict(code='000001'),dict(code='000003')]
    result=audit.stock_code_distribution(cases,['000001','000003','300001'])
    assert result['prefix_counts']=={'000':2}
    assert len(result['integer_code_runs'])==2 and len(result['stock_pool_order_runs'])==1
    assert result['largest_pool_order_run_fraction']==1.


def test_fixed_receipt_key_audit_finds_noncontiguous_signed_days_without_listing(monkeypatch):
    dates=['2024-01-02','2024-01-03','2024-01-04']
    class Publication:
        def read_json(self,path,optional,with_sha256):
            name=path.name
            if name not in ('prod-2024-01-02.json','prod-2024-01-04.json'):return None
            day=name.removeprefix('prod-').removesuffix('.json')
            return dict(date=day,complete=True,science_hash='science',artifacts={n:dict(
                path=str(audit.production.OUTPUT/'days/prod'/day/(n+'.parquet')),sha256=n,bytes=10)
                for n in ('windows','m10','morning','close')}),'sha'
        def readback_sha256(self,path):return Path(path).stem
        def object_size(self,path):return 100
    monkeypatch.setattr(audit.production.ObjectPublication,'for_path',lambda path:Publication())
    selected,proof=audit.verify_expected_receipts(dates,'science')
    assert sorted(selected)==[dates[0],dates[2]]
    assert proof['missing']==[dates[1]] and proof['signed_payload_bytes']==80
    assert not proof['unsigned_prefix_inventory_verified'] and proof['expected_receipt_keys']==13


def test_query_plan_is_built_inside_registered_snapshot_gateway(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    state={'active':False}
    @contextmanager
    def gateway(*args,**kwargs):
        state['active']=True
        try:yield
        finally:state['active']=False
    class Plan:
        @staticmethod
        def for_research(*args,**kwargs):
            assert state['active']
            return 'plan'
    def load(plan,**kwargs):
        assert plan=='plan' and state['active']
        return iter([SimpleNamespace(code='000001',snapshot=pd.DataFrame())])
    class Publication:
        def read_json(self,*args,**kwargs):return {'science_hash':'science'},'sha'
    monkeypatch.setattr(audit.production,'configure',lambda:None)
    monkeypatch.setattr(audit.os,'getuid',lambda:1007,raising=False)
    monkeypatch.setattr(audit.shared,'load_quote_sources',lambda:{'features':{'dates':['2025-01-09']},'identity':{}})
    monkeypatch.setattr(audit.shared,'prepare_quote_day',lambda *args:(['000001'],pd.DataFrame(),'sha'))
    monkeypatch.setattr(audit.production.ObjectPublication,'for_path',lambda path:Publication())
    monkeypatch.setattr(audit.production,'write_document',lambda *args:{'sha256':'sha'})
    monkeypatch.setattr(audit,'verify_expected_receipts',lambda *args,**kwargs:({},{}))
    monkeypatch.setattr(audit.production,'quote_science',lambda context:{})
    monkeypatch.setattr(audit,'external_gateway',gateway)
    monkeypatch.setattr(audit,'QueryPlan',Plan);monkeypatch.setattr(audit,'iter_raw_day_by_code',load)
    audit.run('2025-01-09')
    assert not state['active']
