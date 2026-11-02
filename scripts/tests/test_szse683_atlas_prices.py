import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from szse683_atlas_prices import price_labels, fetch_marks, accepted_day, save_day, complete_minute_sources, CLOCKS, PRICE_BATCH_NAMES


def bars():
    return pd.DataFrame([dict(rq_code=code, timestamp=pd.Timestamp(f'2026-10-30 {clock}'),
        date='2026-10-30', open=10., high=12., low=9., close=close, volume=100., total_turnover=price*100)
        for code in ['000001.XSHE', '000002.XSHE']
        for clock, price, close in zip(CLOCKS, [10., 11., 12., 13.], [10., 10.5, 11.5, 12.5])])


def test_three_returns_use_exact_end_minutes_and_close_price():
    result = price_labels(bars(), '2026-10-30', codes=['000001', '000002', '000003'])
    np.testing.assert_allclose(result.loc[:1, ['ret_10m', 'ret_lunch', 'ret_close']], [[.1, .2, .25]]*2)
    assert result.iloc[2][['ret_10m', 'ret_lunch', 'ret_close']].isna().all()
    work = bars()
    work.loc[work.timestamp.dt.strftime('%H:%M').eq('09:46'), 'volume'] = 0
    assert price_labels(work, '2026-10-30').ret_10m.isna().all()


def test_wrong_date_and_duplicate_minute_rejected():
    with pytest.raises(ValueError, match='日期'):
        price_labels(bars(), '2026-10-29')
    with pytest.raises(ValueError, match='duplicate'):
        price_labels(pd.concat([bars(), bars().iloc[:1]]), '2026-10-30')


def test_sparse_requests_keep_one_date_one_minute_and_bounded_codes():
    requests = []
    class Client:
        def get_price(self, **kwargs):
            assert kwargs['start_date'] == kwargs['end_date'] == '2026-10-30'
            assert len(kwargs['order_book_ids']) <= PRICE_BATCH_NAMES
            requests.append(kwargs)
            assert 'time_slice' not in kwargs
            frame = bars()
            return frame.loc[frame.rq_code.isin(kwargs['order_book_ids'])].rename(columns={'rq_code':'order_book_id', 'timestamp':'datetime'})
    class Requester:
        def request(self, method, function, **kwargs):
            assert kwargs['estimated_rows'] <= PRICE_BATCH_NAMES*240
            return function()
    result = fetch_marks(Client(), Requester(), '2026-10-30', [f'{i:06}.XSHE' for i in range(1, PRICE_BATCH_NAMES+2)])
    assert len(result) == 8
    assert len(requests) == 2
    assert [len(r['order_book_ids']) for r in requests] == [PRICE_BATCH_NAMES,1]


def test_resume_requires_same_bytes_and_contract(tmp_path):
    labels = price_labels(bars(), '2026-10-30')
    receipt = save_day(tmp_path, '2026-10-30', labels, [])
    assert accepted_day(tmp_path, '2026-10-30') == receipt
    Path(receipt['path']).write_bytes(b'changed')
    with pytest.raises(ValueError, match='内容改变'):
        accepted_day(tmp_path, '2026-10-30')


def test_partial_full_history_day_waits_for_all_parts(tmp_path):
    day='2026-10-30'
    universes={day:[f'{i:06}.XSHE' for i in range(300)]}
    a=dict(path=str(tmp_path/'stocks/XSHE/000'/f'{day}.parquet'))
    b=dict(path=str(tmp_path/'stocks/XSHE/001'/f'{day}.parquet'))
    assert complete_minute_sources({day:[a]},tmp_path,universes)=={}
    assert complete_minute_sources({day:[a,b]},tmp_path,universes)=={day:[a,b]}


def test_complete_minute_source_retained_before_mark_selection():
    full=bars()
    extra=full.iloc[[0]].copy();extra['timestamp']=pd.Timestamp('2026-10-30 10:01')
    full=pd.concat([full,extra],ignore_index=True)
    captured=[]
    class Client:
        def get_price(self,**kwargs):
            return full.rename(columns={'rq_code':'order_book_id','timestamp':'datetime'})
    class Requests:
        def request(self,method,fn,**kwargs):
            assert kwargs['parameters']['codes']==['000001.XSHE','000002.XSHE']
            return fn()
    selected=fetch_marks(Client(),Requests(),'2026-10-30',['000001.XSHE','000002.XSHE'],
        source_sink=lambda codes,frame:captured.append(frame.copy()))
    assert len(captured)==1 and len(captured[0])==9 and len(selected)==8
    assert pd.Timestamp('2026-10-30 10:01') in set(captured[0].timestamp)
