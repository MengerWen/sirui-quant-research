from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import diagnose_302132_missing_references as audit


def test_snapshot_diagnosis_compares_cumulative_volume_and_trade_count():
    trades=pd.DataFrame(dict(data_time=['2026-06-30 09:30:00.520','2026-06-30 09:30:01'],
        channel_no=[1,1],seq=[3,5],qty=[100,200]))
    snapshots=pd.DataFrame(dict(source_event_time=['2026-06-30 09:30:00','2026-06-30 09:30:02'],
        total_volume=[50,350],num_trades=[1,3]))
    result=audit.snapshots_summary(snapshots,trades)
    assert result['exact_timestamp_matches']==0
    assert result['final_snapshot_volume']==350 and result['final_trade_volume']==300
    assert result['final_snapshot_count']==3 and result['final_trade_count']==2


def test_order_lookup_uses_single_day_range_and_four_literal_references():
    from snapshot.query_plan import QueryPlan
    from snapshot import io as gateway
    columns=('code','order_id','channel_no','seq')
    with audit.query_schema('order',columns,'order_id = 1 OR order_id = 2'):
        plan=QueryPlan.for_research(audit.DAY,['000001','000100'],tables=('order',),columns_by_table={'order':columns})
        sql=gateway.build_select_sql(plan.code_range_spec('order',plan.codes))
    assert "date = '2026-06-30'" in sql
    assert "code >= '000001' AND code <= '000100'" in sql
    assert 'FROM `order`' in sql and ' IN ' not in sql and 'ORDER BY' not in sql
    assert 'order_id = 1 OR order_id = 2' in sql


def test_query_budget_refuses_the_31st_attempt(tmp_path,monkeypatch):
    budget=audit.QueryBudget(tmp_path)
    budget.rows=[{}]*30
    from snapshot import bounded_page_io as bounded
    with budget.install(), pytest.raises(RuntimeError,match='budget exhausted'):
        bounded._read_one(None)


def test_cache_comparison_preserves_semantics_across_gateway_text_types():
    cached=pd.DataFrame(dict(code=['302132'],data_time=[pd.Timestamp('2026-06-30 09:30:00.520')],
        received_time=[pd.Timestamp('2026-06-30 09:30:00.520281')],
        order_id=[1],price=[103.2],qty=[100],side=['B'],ord_type=['L']))
    live=cached.astype(str)
    live['price']='103.200000'
    assert audit.frame_digest(cached,tuple(cached.columns))==audit.frame_digest(live,tuple(live.columns))
    live['qty']='101'
    assert audit.frame_digest(cached,tuple(cached.columns))!=audit.frame_digest(live,tuple(live.columns))
