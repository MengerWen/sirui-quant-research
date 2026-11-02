from pathlib import Path
import sys
sys.path[:0]=[str(Path(__file__).resolve().parents[2]/'因子/algobench/src')]
import pandas as pd
import pytest
from algobench.factor_candidates_round8 import corrected_limit_band
from algobench.anchors.l1_io import sql_l1_day_page

def test_listing_exception_preserves_every_other_value_and_native_categories():
    old=pd.Series(pd.Categorical(['未知','10%','缺失','5%','未知',None],categories=['未知','10%','缺失','5%','无涨跌幅限制']))
    age=pd.Series([1.,5.,6.,100.,float('nan'),4.]);result=corrected_limit_band(old,age)
    assert result.iloc[[0,1,5]].tolist()==['无涨跌幅限制']*3
    pd.testing.assert_series_equal(result.iloc[[2,3,4]],old.iloc[[2,3,4]])
    assert result.cat.categories.equals(old.cat.categories) and pd.isna(old.iloc[5])
    with pytest.raises(ValueError):corrected_limit_band(old,age.set_axis(range(6,12)))

def test_field_inspection_is_single_security_and_single_day():
    sql=sql_l1_day_page('instrument_daily',day='2025-09-05',lower='000711',upper='000711',exchange='XSHE',inspect_all=True)
    assert sql.startswith('SELECT * ') and "\x60date\x60 = '2025-09-05'" in sql
    for kwargs in [dict(lower='000710',upper='000711'),dict(lower='000711',upper='000711',columns=('order_book_id','date'))]:
        with pytest.raises(ValueError):sql_l1_day_page('instrument_daily',day='2025-09-05',inspect_all=True,**kwargs)
