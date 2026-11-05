from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_factor_candidates_batch4 as check


DAY = '2026-06-22'


def trades(times, prices=None, qty=None):
    n = len(times)
    return pd.DataFrame(dict(code=['000001']*n, data_time=[DAY+' '+t for t in times],
        price=prices or [10.]*n, qty=qty or [100]*n, seq=list(range(1,n+1)), channel_no=[1]*n,
        bid_id=[11]*n, ask_id=[22]*n))


def minute(volume=100, close=10.):
    return pd.DataFrame(dict(volume=[volume], close=[close]))


def test_cutoff_trade_is_diagnostic_and_not_in_strict_quantity_or_close():
    f = trades(['09:34:59.999', '09:35:00'], [10.,11.], [100,200])
    row = check.compare_stock(DAY, '000001', minute(), f, 'szse')
    assert row['category']=='both' and row['close_equal'] and row['volume_equal']
    assert row['cutoff_rows']==1 and row['cutoff_qty']==200
    assert not row['volume_equal_including_cutoff']


def test_cancel_reports_and_identical_duplicates_do_not_count_as_trades():
    f = trades(['09:34:10','09:34:30'])
    f.loc[1, ['ask_id','price']] = [0,0]
    f = pd.concat([f, f.iloc[:1]], ignore_index=True)
    cleaned, stats = check.checked_trades(f, DAY, 'szse')
    assert len(cleaned)==1
    assert stats==dict(cancellation_rows=1, identical_duplicate_rows=1)


def test_conflicting_native_duplicate_and_outside_window_fail():
    f = trades(['09:34:10','09:34:20'])
    f.loc[1,'seq']=1
    with pytest.raises(ValueError, match='conflicting'):check.checked_trades(f,DAY,'szse')
    f.loc[1,'data_time']=DAY+' 09:35:00.001'
    with pytest.raises(ValueError, match='clock'):check.checked_trades(f,DAY,'szse')


@pytest.mark.parametrize('volume,has_trade,expected',[(100,True,'both'),(100,False,'minute_only'),(0,True,'trade_only'),(0,False,'neither')])
def test_four_categories_preserve_zero_and_missing(volume,has_trade,expected):
    f=trades(['09:34:15']) if has_trade else trades([])
    assert check.compare_stock(DAY,'000001',minute(volume),f,'szse')['category']==expected
    assert check.compare_stock(DAY,'000001',minute().iloc[:0],f,'szse')['category']=='missing_minute'


def test_exact_integer_quantity_and_timezone_conversion():
    f=trades(['09:34:10']);f['data_time']=pd.to_datetime([DAY+' 01:34:10'],utc=True)
    assert check.compare_stock(DAY,'000001',minute(101),f,'szse')['volume_equal'] is False
    f['qty']=f.qty.astype(float)
    f.loc[0,'qty']=100.5
    with pytest.raises(ValueError,match='integer'):check.checked_trades(f,DAY,'szse')


def test_five_trading_day_roll_is_strict_and_calendar_gaps_are_explicit():
    dates=['2026-06-'+str(i) for i in range(22,27)]
    info={'IM2606':dict(listed_date='2026-01-01',last_trading_date='2026-06-26'),
          'IM2607':dict(listed_date='2026-01-01',last_trading_date='2026-07-17')}
    assert check.roll_selection(DAY,'IM2606',info,dates)==('IM2607',None)
    assert check.roll_selection(DAY,'IM2607',info,dates)==(None,'trading_calendar_not_cover_expiry_threshold')
    assert check.roll_selection('2026-06-21','IM2606',info,['2026-06-21',*dates])==('IM2606',None)


def test_prior_day_liquidity_explanation_never_claims_vendor_publication_proof():
    daily=pd.DataFrame(dict(date=['2026-06-19']*2,rq_code=['IM2606','IM2607'],open_interest=[10,30],volume=[10,40]))
    row=check.switch_evidence(DAY,'2026-06-19','IM2606','IM2607',daily)
    assert row['prior_day_joint_leader_match'] and row['publication_time_proven'] is False
    daily.loc[0,'volume']=50
    assert not check.switch_evidence(DAY,'2026-06-19','IM2606','IM2607',daily)['prior_day_joint_leader_match']


@pytest.mark.parametrize('new_oi,new_volume,reproduced',[(111,1,True),(110,200,False),(109,200,False)])
def test_rule0_uses_strict_1p1_prior_oi_and_does_not_require_volume_lead(new_oi,new_volume,reproduced):
    daily=pd.DataFrame(dict(date=['2026-06-19']*2,rq_code=['IM2606','IM2607'],open_interest=[100,new_oi],volume=[100,new_volume]))
    switch=check.switch_evidence(DAY,'2026-06-19','IM2606','IM2607',daily)
    row=check.rule0_evidence(switch,{'IM2607':{'last_trading_date':'2026-07-17'}},{'IM2606'})
    assert row['rule0_reproduced_from_tminus1'] is reproduced
    assert row['actual_historical_publication_time_available'] is False


def test_rule0_rejects_repeat_and_far_contract_instead_of_inventing_roll_rule():
    daily=pd.DataFrame(dict(date=['2026-06-19']*2,rq_code=['IM2606','IM2609'],open_interest=[100,200],volume=[100,200]))
    switch=check.switch_evidence(DAY,'2026-06-19','IM2606','IM2609',daily)
    row=check.rule0_evidence(switch,{'IM2609':{'last_trading_date':'2026-09-18'}},{'IM2606','IM2609'})
    assert not row['rule0_reproduced_from_tminus1']
    assert set(row['rule0_failure_reasons'])=={'outside_current_next_month','already_dominant_in_observed_history'}


def test_inclusive_gateway_projection_keeps_single_date_and_code_page():
    from snapshot.query_plan import QueryPlan
    from snapshot.io import DataTimeInterval
    from snapshot import io
    plan=QueryPlan.for_research(DAY,['000001','000002'],tables=('trade',),columns_by_table={'trade':check.TRADE_COLUMNS},
        data_time_intervals_by_table={'trade':(DataTimeInterval(DAY+' 09:34:00',DAY+' 09:35:00'),)})
    spec=plan.code_range_spec('trade',['000001','000002'])
    original=io.build_select_sql(spec)
    with check.inclusive_trade_end(DAY):
        sql=io.build_select_sql(spec)
    assert sql==original.replace("data_time < '","data_time <= '")
    assert f"date = '{DAY}'" in sql and 'code >=' in sql and 'ORDER BY' not in sql and ' IN ' not in sql
    assert io.build_select_sql(spec)==original


def test_query_limit_counts_failed_launch_and_refuses_query_201(tmp_path):
    budget=check.QueryBudget(tmp_path/'attempts.json',limit=1)
    with patch.object(check.subprocess,'Popen',side_effect=OSError('synthetic launch failure')):
        with pytest.raises(OSError):budget.popen(['mysql'])
    assert len(budget.attempts)==1
    with pytest.raises(RuntimeError,match='limit'):budget.popen(['mysql'])
    assert len(check.QueryBudget(tmp_path/'attempts.json',limit=1).attempts)==1


def test_completed_receipt_blocks_requery_before_server_or_source_admission(tmp_path):
    (tmp_path/'v1-receipt.json').write_text('{}',encoding='utf-8')
    with pytest.raises(ValueError,match='completed check receipt'):
        check.run(SimpleNamespace(root=tmp_path,stage='v1'))
