import pandas as pd
import pytest

from algobench.sse_phase import PhaseStatus, SSEDayExcluded, phase_status, reconstruct_eligible
from algobench.cancel_phase_panel import WINDOW
from test_sse_reconstruction import residual


def test_batch_phase_status_preserves_missing_window_and_any_frame_rule():
    from algobench.sse_phase import phase_statuses
    frame = pd.DataFrame(dict(code=['600000.SH','600000.SH','600001.SH','600002.SH'],
        mdtime=[93000000,93459000,93000000,93500000], tradingphasecode=[3,8,3,8]))
    codes = ['600000','600001','600002','600003']
    assert phase_statuses(frame,codes) == dict(zip(codes,
        [PhaseStatus(True,True),PhaseStatus(True,False),PhaseStatus(),PhaseStatus()]))
    assert phase_statuses(pd.DataFrame(),codes) == {c:PhaseStatus() for c in codes}


def test_phase_status_preserves_nullable_phases_and_opening_cutoff():
    from algobench.sse_phase import phase_statuses

    frame = pd.DataFrame(dict(nescsecurityid=['600000.SH', '600000.SH', '600001.SH', '600002.SH', None],
        mdtime=pd.Series([93_000_000, 93_500_000, 93_499_999.5, None, 93_000_000], dtype='Float64'),
        tradingphasecode=pd.Series([None, 8, 8, 8, 8], dtype='Int64')))
    assert phase_statuses(frame, ['600002', '600001', '600000', '600001']) == {
        '600002': PhaseStatus(), '600001': PhaseStatus(True, True), '600000': PhaseStatus(True)}


def test_any_noncontinuous_phase_excludes_before_replay(monkeypatch):
    frame = pd.DataFrame(dict(nescsecurityid=['600000.SH']*3,
        mdtime=[92959000, 93000000, 93459000], tradingphasecode=[8, 3, 8]))
    status = phase_status(frame, '600000')
    assert status == PhaseStatus(True, True)
    def forbidden(*args, **kwargs):
        raise AssertionError('阶段码排除必须先于回放')
    monkeypatch.setattr('algobench.sse_reconstruction.reconstruct_sse_orders', forbidden)
    with pytest.raises(SSEDayExcluded, match='^停牌（阶段码）$'):
        reconstruct_eligible(residual(), window_spec=WINDOW, status=status)


def test_missing_phase_and_normal_phase_keep_distinct_error_classification():
    frame = residual()
    frame.loc[frame.seq.eq(5), 'qty'] = 400
    for status, expected in [(PhaseStatus(), SSEDayExcluded), (PhaseStatus(True), ValueError)]:
        with pytest.raises(expected) as error:
            reconstruct_eligible(frame, window_spec=WINDOW, status=status)
        assert isinstance(error.value, SSEDayExcluded) == (not status.present)


def test_missing_phase_uses_continuous_checkpoint_crossing_only():
    from test_sse_reconstruction import event
    frame = pd.DataFrame([
        event(1,'order','09:29:58',order_id=1,side='B',ord_type='L',qty=100,price_tick=100000),
        event(2,'order','09:29:59',order_id=2,side='S',ord_type='L',qty=100,price_tick=99900),
        event(3,'cancel','09:30:00',order_id=1,side='B',qty=1)])
    reconstruct_eligible(frame.iloc[:2],window_spec=WINDOW)
    with pytest.raises(SSEDayExcluded,match='疑似停牌（事件推断）'):
        reconstruct_eligible(frame,window_spec=WINDOW)
    reconstruct_eligible(frame,window_spec=WINDOW,status=PhaseStatus(True))


def test_phase_window_is_exclusive_and_missing_is_explicit():
    frame = pd.DataFrame(dict(nescsecurityid=['600000.SH']*3,
        mdtime=[92959000, 93000000, 93500000], tradingphasecode=[8, 3, 8]))
    assert phase_status(frame, '600000') == PhaseStatus(True, False)
    assert phase_status(frame, '600001') == PhaseStatus()


def test_phase_gateway_uses_bounded_single_day_ranges(monkeypatch):
    from snapshot.external_snapshot import load_sse_phase_codes
    from snapshot import io
    calls = []
    def read(spec, *, arrow_threads, metrics):
        sql = io.build_select_sql(spec)
        calls.append(sql)
        assert "`trade_date` = '2026-06-30'" in sql
        assert 'mdtime >= 93000000 AND mdtime < 93500000' in sql
        assert 'official_snapshot_history_raw' in sql and 'ORDER BY' not in sql and ' IN ' not in sql
        assert spec.code_range == ('600000', '600001') and arrow_threads == 4
        metrics.read_rows = 2
        metrics.query_count = 1
        return {'600000': pd.DataFrame(dict(code=['600000'], mdtime=['93000000'], tradingphasecode=['3']))}
    monkeypatch.setattr(io, 'load_table_code_range', read)
    frame, audit = load_sse_phase_codes('2026-06-30', ['600000', '600001'])
    assert frame.nescsecurityid.tolist() == ['600000.SH'] and len(calls) == 1
    assert audit['rows'] == 1 and audit['pages'][0]['query_count'] == 1


def test_formal_universe_excludes_stock_day_once_before_dispatch(monkeypatch):
    from algobench.formal.panel import exclude_sse_suspended
    calls = []
    def read(day, codes):
        calls.append((day,codes))
        return pd.DataFrame(dict(nescsecurityid=['600000.SH','600001.SH'],
            mdtime=[93000000,93000000],tradingphasecode=[3,8])), dict(rows=2)
    monkeypatch.setattr('snapshot.external_snapshot.load_sse_phase_codes', read)
    universe = pd.DataFrame(dict(date=['2026-06-30']*3,code=['000001','600000','600001']))
    output, statuses, audit = exclude_sse_suspended(universe)
    assert output.code.tolist() == ['000001','600000']
    assert calls == [('2026-06-30',['600000','600001'])]
    assert statuses['2026-06-30']['600001'].excluded
    assert audit['excluded'] == [dict(date='2026-06-30',code='600001',reason='停牌（阶段码）')]
