import json
from types import SimpleNamespace
import pandas as pd
import pytest
from algobench.anchors.sse_reference import build_reference,load_reference,sha256
from algobench.formal_price_units import resolve_quote_tick_metadata,QuoteTickContractError
from algobench.formal_quote_tick_cache import load_cached_quote_tick_validations
from algobench.sse_quote_tick import build_validation


def test_xshg_metadata_has_independent_source_and_historical_coverage():
    sh=resolve_quote_tick_metadata(date='2024-07-08',code='688001',exchange='XSHG')
    sz=resolve_quote_tick_metadata(date='2024-07-08',code='000001')
    assert sh.exchange=='XSHG' and sh.rule_clause=='3.3.11' and sh.raw_units_per_tick==100
    assert sh.source_sha256!=sz.source_sha256 and sh.metadata_hash!=sz.metadata_hash
    with pytest.raises(QuoteTickContractError,match='uncovered'):
        resolve_quote_tick_metadata(date='2026-07-06',code='600000',exchange='XSHG')


def test_xshg_quote_lookup_uses_requested_exchange_when_both_caches_exist(tmp_path,monkeypatch):
    from algobench import formal_quote_tick_cache as cache
    day='2026-06-30'
    for exchange in ('XSHE','XSHG'):
        path=tmp_path/exchange/day/'quote-reference.json'
        path.parent.mkdir(parents=True)
        path.write_text('{}')
    universe=pd.DataFrame(dict(date=[day],code=['600000'],exchange=['XSHG']))
    seen=[]
    def load(path,selected,date):
        seen.append(path)
        return {'exchange':'XSHG'}
    monkeypatch.setattr(cache,'_load_sse_reference_validation',load)
    actual=cache.load_cached_quote_tick_validations(universe,[day],root=tmp_path,window_token='win_0930_0935')
    assert actual[day]['exchange']=='XSHG'
    assert seen==[tmp_path/'XSHG'/day/'quote-reference.json']


@pytest.mark.parametrize('day,listed',[('2024-07-08','1999-11-10'),('2024-01-02','2023-12-28')])
def test_xshg_quote_cache_binds_pool_catalog_and_raw_inputs(tmp_path,monkeypatch,day,listed):
    from algobench import sse_quote_tick
    def reader(table,day,**kwargs):
        identity=dict(order_book_id='600000.XSHG',date=day)
        rows={
            'instrument_daily':dict(**identity,name='浦发银行',exchange='XSHG',status='Active',board_type='MainBoard',
                special_type='',listed_date=listed,de_listed_date=''),
            'daily_bar':dict(**identity,prev_close=10,open=10.01,high=10.07,low=9.99,close=10.03,
                limit_up=0 if listed=='2023-12-28' else 11,limit_down=0 if listed=='2023-12-28' else 9,
                volume=100,total_turnover=1000,num_trades=10),
            'st_status':dict(**identity,is_st=0),'share_structure':dict(**identity,circulation_a=1000)}
        return pd.DataFrame([rows[table]])
    root=tmp_path/'reference'
    calendar=tmp_path/'calendar.parquet'
    pd.DataFrame(dict(date=['2023-12-28','2023-12-29','2024-01-02','2024-01-03','2024-01-04','2024-07-08'])).to_parquet(calendar,index=False)
    build_reference(root,[day],revision='test',reader=reader,source_calendar=calendar)
    path=root/'manifest.json';m=json.loads(path.read_text());m['status']='accepted';path.write_text(json.dumps(m))
    monkeypatch.setattr(sse_quote_tick,'load_rqdata_tick_size_evidence',lambda codes:SimpleNamespace(
        tick_sizes={c:.01 for c in codes},version='pinned',basic_sha256='a'*64,license_source='local',credential_present=False))
    raw=tmp_path/'raw';raw.write_bytes(b'raw-price-evidence')
    measurement=dict(date=day,pilot=False,quote_alignment_failure_count=0,input_files=[dict(path=str(raw),sha256=sha256(raw))])
    document=build_validation(root,day,l2_measurement=measurement)
    assert document['quote_tick_daily_validation']['status']=='passed'
    if day=='2024-01-02':assert document['quote_tick_daily_validation']['exemption_counts']['ipo_first_five_days']==1
    cache=tmp_path/'cache';source=cache/'XSHG'/day/'quote-reference.json';source.parent.mkdir(parents=True)
    source.write_text(json.dumps(document))
    universe=load_reference(root,[day])
    actual=load_cached_quote_tick_validations(universe,[day],root=cache,window_token='win_0930_0935')[day]
    assert actual['expected_stock_count']==1 and actual['rqdata_match_count']==1
    changed=universe.copy();changed.attrs['xshg_reference_identity']={'manifest_sha256':'b'*64}
    with pytest.raises(ValueError,match='manifest'):
        load_cached_quote_tick_validations(changed,[day],root=cache,window_token='win_0930_0935')
    raw.write_bytes(b'changed')
    with pytest.raises(ValueError,match='source hash'):
        load_cached_quote_tick_validations(universe,[day],root=cache,window_token='win_0930_0935')
