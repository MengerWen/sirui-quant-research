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
    assert result[0]['unique_projected_rows']==1 and result[0]['conflicting_fields']==[]
    assert result[1]['unique_projected_rows']==2 and result[1]['conflicting_fields']==['ask_qty_1']
    assert not set(result[0])&{'bid_price_1','ask_qty_1','last_price'}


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
    monkeypatch.setattr(audit.production.ObjectPublication,'for_path',lambda path:Publication())
    selected,proof=audit.verify_expected_receipts(dates,'science')
    assert sorted(selected)==[dates[0],dates[2]]
    assert proof['missing']==[dates[1]] and proof['signed_payload_bytes']==80
    assert not proof['unsigned_prefix_inventory_verified'] and proof['expected_receipt_keys']==13
