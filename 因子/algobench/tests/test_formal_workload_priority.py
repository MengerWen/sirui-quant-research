import numpy as np
import pandas as pd


def test_automatic_priority_preserves_descending_workload_through_disjoint_query_ranges():
    from algobench.formal_workload_priority import HeavyStockPriority, rank_heavy_stocks
    from snapshot.query_plan import QueryPlan
    frame = pd.DataFrame(dict(code=['000001', '000002', '000003', '300001'],
        num_trades=[100_000, np.nan, 400_000, 400_000]))
    settings = HeavyStockPriority(enabled=True, maximum_codes=3)
    ranked = rank_heavy_stocks(frame, frame.code.tolist(), settings)
    assert ranked['priority_codes'] == ['000003', '300001', '000001']
    assert ranked['missing_codes'] == ['000002']
    assert rank_heavy_stocks(frame.iloc[::-1], frame.code.tolist(), settings)['input_sha256'] == ranked['input_sha256']
    plan = QueryPlan.for_research('2024-01-02', frame.code.tolist(), tables=('trade',),
        range_priority_codes=ranked['priority_codes'])
    blocks = plan.code_range_blocks()
    assert blocks[:3] == (('000003',), ('300001',), ('000001',))
    assert sorted(code for block in blocks for code in block) == sorted(frame.code.tolist())
