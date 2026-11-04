from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import factor_candidates_batch3a as m
from test_factor_candidates_batch3a import sample,DAY


def assert_bits(a,b):
    assert set(a)==set(b)
    for c in a:
        if c in ('date','code'): assert a[c]==b[c]; continue
        np.testing.assert_array_equal(np.array([a[c]],float).view(np.uint64),np.array([b[c]],float).view(np.uint64),err_msg=c)


def test_page_numpy_matches_reference_bits_and_array_counts():
    rng=np.random.default_rng(63)
    pieces=[];refs={}
    for i in range(8):
        f=sample();code=f'{i+1:06d}';f['code']=code
        before=f.source_event_time.lt(pd.Timestamp(DAY+' 09:25'))
        prices=10+rng.integers(-5,6,int(before.sum()))*.01
        f.loc[before,['bid_price_1','ask_price_1']]=np.column_stack([prices,prices])
        f.loc[before,'bid_qty_2']=rng.integers(0,300,int(before.sum()))
        after=f.source_event_time.ge(pd.Timestamp(DAY+' 09:30'))
        if i==1:f.loc[after,['bid_price_1','bid_qty_1']]=0.
        if i==2:f.loc[after,'bid_qty_1']=np.nan
        if i==3:f=f.loc[~f.source_event_time.between(pd.Timestamp(DAY+' 09:23'),pd.Timestamp(DAY+' 09:24'))]
        if i==4:f=f.loc[~f.source_event_time.between(pd.Timestamp(DAY+' 09:25'),pd.Timestamp(DAY+' 09:29:59'))]
        if i==5:f.loc[after,'total_volume']=0.
        if i==6:f=pd.concat([f,f.iloc[:5]],ignore_index=True)
        if i==7:f.loc[before,['bid_price_1','ask_price_1']]=10.
        pieces.append(f);refs[code]=dict(limit_down=9.,limit_up=11.)
    frame=pd.concat(pieces,ignore_index=True).sample(frac=1,random_state=7)
    actual={row['code']:(row,arrays) for row,arrays in m.opening_page(frame,DAY,refs)}
    for code,f in frame.groupby('code'):
        expected,arrays=m.opening(f,DAY,9.,11.)
        row=actual[code][0].copy();row.pop('code');row.pop('date')
        assert_bits(row,expected)
        for c in arrays:np.testing.assert_array_equal(arrays[c],actual[code][1][c])


def test_page_rejects_conflicting_terminal_snapshots():
    f=sample();other=f.tail(1).copy();other['ask_qty_5']+=1
    with pytest.raises(ValueError,match='conflicting simultaneous'):
        m.opening_page(pd.concat([f,other]),DAY,{'000001':dict(limit_down=9.,limit_up=11.)})


def test_numpy_page_clips_future_stock_rows():
    f=sample();refs={'000001':dict(limit_down=9.,limit_up=11.)}
    before=m.opening_page(f,DAY,refs)[0]
    future=f.tail(1).copy();future['source_event_time']=pd.Timestamp(DAY+' 09:35')
    future.loc[:,list(m.NUMERIC)]=987654321.
    after=m.opening_page(pd.concat([f,future]),DAY,refs)[0]
    assert_bits(before[0],after[0])
    for c in before[1]:np.testing.assert_array_equal(before[1][c],after[1][c])
