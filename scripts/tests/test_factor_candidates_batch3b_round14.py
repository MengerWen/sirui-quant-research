from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import check_factor_candidates_batch3b_round14 as checks


@pytest.mark.parametrize('table', ['order', 'trade'])
def test_full_day_etf_sample_preserves_single_day_and_single_code_contract(table):
    from snapshot.io import build_select_sql
    sql = build_select_sql(checks.sample_spec(table, '159915'))
    assert "date = '2026-07-03'" in sql
    assert "code >= '159915' AND code <= '159915'" in sql
    assert 'data_time >=' not in sql
    assert not any(x in sql.upper() for x in ('OFFSET', 'ORDER BY', 'SUM(', 'COUNT(', ' IN ('))
    if table == 'order':
        assert 'FROM `order`' in sql


def test_sample_reader_is_admitted_by_the_real_shared_page_budget(monkeypatch):
    from snapshot import bounded_page_io as bounded
    from snapshot.io import StreamMetrics
    seen = []
    def read(spec, **kwargs):
        seen.append((spec, kwargs))
        return {}
    monkeypatch.setattr(bounded, '_read_one', read)
    assert checks.read_sample('trade', '159915', StreamMetrics(), lambda *a, **k: None) == {}
    assert seen[0][1]['max_bytes'] == bounded.MAX_PAGE_BYTES
    assert seen[0][1]['max_rows'] == bounded.MAX_PAGE_ROWS


def evidence(rows=0, failed=False):
    return [dict(table=table, code=code, status='query_failed' if failed else 'sampled',
                 summary={'rows': rows}) for code in checks.CODES for table in ('order', 'trade')]


def test_confirmed_absence_selects_nine_sse_products_but_failures_cannot_establish_absence():
    result = checks.pressure_selection(evidence())
    assert result['status'] == 'nine_sse_products'
    assert len(result['codes']) == 9 and '159915' not in result['codes']
    assert checks.pressure_selection(evidence(failed=True))['codes'] is None


def test_order_location_does_not_claim_trade_direction_availability():
    rows = evidence()
    rows[0]['summary']['rows'] = 1
    result = checks.pressure_selection(rows)
    assert len(result['codes']) == 10
    assert result['source_159915_trade_rows'] == 0


def test_opening_direction_coverage_excludes_0935_and_all_later_trades():
    frame = pd.DataFrame(dict(code=['159915']*3,
        data_time=['2026-07-03 09:34:59', '2026-07-03 09:35:00', '2026-07-03 14:59:59'],
        received_time=['2026-07-03 15:01:00']*3,price=[1,1,1],qty=[100,100,100],
        side=['B',None,None],seq=[1,2,3],channel_no=[1,1,1]))
    summary = checks.sample_summary(frame, 'trade')
    assert summary['rows'] == 3
    assert summary['opening_trade_direction']['rows'] == 1
    assert summary['opening_trade_direction']['bs_amount_coverage'] == 1


def test_empty_trade_sample_is_evidence_of_zero_rows_without_direction_coverage():
    summary = checks.sample_summary(pd.DataFrame(columns=checks.COLUMNS), 'trade')
    assert summary['rows'] == 0
    assert summary['opening_trade_direction']['bs_amount_coverage'] is None
