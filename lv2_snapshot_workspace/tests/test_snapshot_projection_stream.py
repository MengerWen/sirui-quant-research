import pandas as pd

from snapshot import io, query_plan
from snapshot.external_snapshot import external_gateway
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code


def test_snapshot_range_stream_delivers_each_stock_and_empty_stock(monkeypatch):
    columns = ('code', 'source_event_time', 'bid_price_1')
    def load(spec, **kwargs):
        assert spec.table == 'snapshot' and spec.columns == columns
        assert 'source_event_time' in io.build_select_sql(spec)
        assert 'ORDER BY' not in io.build_select_sql(spec)
        kwargs['metrics'].rows = kwargs['metrics'].read_rows = 1
        return {'000001': pd.DataFrame([['000001', '2025-07-01 09:35:00', 10.]], columns=columns)}
    monkeypatch.setattr(query_plan, 'load_table_code_range', load)
    with external_gateway('2025-07-01', columns, history=False, date_column='date', physical={}):
        plan = QueryPlan.for_research('2025-07-01', ['000001', '000002'], tables=('snapshot',),
            columns_by_table={'snapshot': columns}, data_time_intervals_by_table={'snapshot':
                (io.DataTimeInterval('2025-07-01 09:34:57', '2025-07-01 09:36:00'),)})
        blocks = list(iter_raw_day_by_code(plan))
    assert [b.code for b in blocks] == ['000001', '000002']
    assert blocks[0].snapshot.bid_price_1.iloc[0] == 10.
    assert blocks[0].input_rows == 1 and blocks[1].snapshot.empty
    assert all(b.order.empty and b.trade.empty and b.cancel.empty for b in blocks)
