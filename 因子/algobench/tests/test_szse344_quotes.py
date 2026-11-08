from datetime import date

import numpy as np
import pandas as pd
import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.szse344_data import day_block
from algobench.ml.szse344_evaluation import evaluate_excess_checkpoint as evaluate_checkpoint, checkpoint_summary
from functools import partial
from algobench.ml.szse344_evaluation import portfolio_day as _portfolio_day
portfolio_day = partial(_portfolio_day, return_basis="excess")
from algobench.ml.szse344_quotes import (SNAPSHOT_COLUMNS, WINDOWS, QuoteDayBlock,
    build_quote_labels, minute_capacity, normalize_quotes, snapshot_intervals, summarize_stock_quotes)

DAY = '2025-07-01'


def reference(codes=('000001',)):
    return pd.DataFrame(dict(code=list(codes), limit_up=15., limit_down=5., halted=False, new_listing=False))


def quote(clock, bid=10., ask=12., bqty=100., aqty=200., code='000001'):
    stamp = f'{DAY} {clock}' if isinstance(clock, str) else clock
    return dict(code=code, source_event_time=stamp, bid_price_1=bid, ask_price_1=ask,
                bid_qty_1=bqty, ask_qty_1=aqty, last_price=11.)


def all_windows(*, code='000001', entry=(10., 11.), exit_=(12., 14.)):
    return pd.DataFrame([quote(start, *(entry if name == 'entry' else exit_), code=code)
                         for name, (start, _) in WINDOWS.items()])


def summarize(frame, code='000001'):
    return summarize_stock_quotes(frame, reference((code,)).iloc[0], day=DAY, code=code).set_index('window')


def test_time_weighted_prestart_irregular_quotes_and_right_open_boundary():
    frame = pd.DataFrame([quote('09:34:57'), quote('09:35:15', 12., 14.),
                          quote('09:35:45', 14., 16.), quote('09:36:00', 99., 100.)])
    row = summarize(frame).loc['entry']
    assert row.bid_mean == 12.
    assert row.ask_mean == 14.
    assert row.mid_mean == 13.
    assert row.snapshot_count == 2
    assert row.bid_qty_mean == 100. and row.ask_qty_mean == 200.
    assert row.max_gap_seconds == 30.
    assert row.uncovered_seconds == 0


@pytest.mark.parametrize('missing', ['price', 'quantity', 'null'])
def test_one_missing_side_uses_limit_for_execution_and_present_side_for_mid(missing):
    last = quote('09:35:30', ask=0. if missing == 'price' else 12., aqty=0. if missing == 'quantity' else 200.)
    if missing == 'null':
        last['ask_price_1'] = np.nan
    row = summarize(pd.DataFrame([quote('09:35:00'), last])).loc['entry']
    assert row.bid_mean == 10.
    assert row.ask_mean == 13.5
    assert row.mid_mean == 10.5
    assert row.no_ask_seconds == 30.
    assert row.no_bid_seconds == 0
    assert row.ask_qty_mean == 100.
    assert row.ask_notional_mean == 1200.


def test_level_one_notional_weights_price_quantity_together():
    row = summarize(pd.DataFrame([quote('09:35:00', 10., 12., 100., 200.),
                                 quote('09:35:30', 20., 24., 10., 20.)])).loc['entry']
    assert row.bid_notional_mean == 600.
    assert row.ask_notional_mean == 1440.
    assert row.bid_qty_mean == 55. and row.ask_qty_mean == 110.
    assert row.bid_notional_mean != row.bid_mean * row.bid_qty_mean
    assert row.ask_notional_mean != row.ask_mean * row.ask_qty_mean


def test_two_missing_sides_excluded_from_mid_time_denominator():
    row = summarize(pd.DataFrame([quote('09:35:00'), quote('09:35:30', 0., 0.)])).loc['entry']
    assert row.bid_mean == 7.5 and row.ask_mean == 13.5
    assert row.mid_mean == 11.
    assert row.both_missing_seconds == 30.


def test_missing_whole_window_is_not_filled_by_context_quote():
    row = summarize(pd.DataFrame([quote('09:34:57')])).loc['entry']
    assert row.missing_quote and row.snapshot_count == 0
    assert np.isnan(row.bid_mean) and np.isnan(row.mid_mean)


def test_uncovered_start_never_backfills_from_future_quote():
    row = summarize(pd.DataFrame([quote('09:35:03')])).loc['entry']
    assert row.uncovered_seconds == 3.
    assert np.isnan(row.bid_mean)
    assert row.mid_mean == 11.


def test_known_prestart_quote_can_span_windows_after_0925():
    rows = summarize(pd.DataFrame([quote('09:35:00'), quote('09:45:03')]))
    assert rows.loc['m10', 'uncovered_seconds'] == 0.
    assert rows.loc['m10', 'lookback_seconds'] == 600.
    assert rows.loc['m10', 'bid_mean'] == 10.


def test_grid_crossed_quote_and_duplicate_diagnostics():
    frame = pd.DataFrame([quote('09:35:01', 12., 10.)])
    row = summarize(frame).loc['entry']
    assert row.crossed_count == row.off_grid_count == 1
    assert len(normalize_quotes(pd.concat([frame,frame]),day=DAY,codes=['000001']))==1
    different=frame.copy();different['last_price']=12.
    with pytest.raises(ContractError, match='冲突.*last_price'):
        normalize_quotes(pd.concat([frame,different]), day=DAY, codes=['000001'])


def test_identical_numeric_projection_collapses_and_duplicate_reads_count_once():
    from algobench.ml.szse344_quotes import QuoteDuplicateAudit
    audit=QuoteDuplicateAudit()
    first=pd.DataFrame([quote('09:35:00',bqty=np.nan),quote('09:35:00',bqty=np.nan)])
    first['ask_price_1']=['12','12.0']
    for _ in range(2):
        unique=normalize_quotes(first,day=DAY,codes=['000001'],duplicate_sink=audit.consume)
        assert len(unique)==1
    assert audit.result()==dict(duplicate_stocks=1,duplicate_keys=1,extra_rows=1,maximum_rows_per_key=2,
                               rows_per_key_distribution={'2':1},codes=['000001'])
    triple=pd.concat([first,first.iloc[:1]],ignore_index=True)
    normalize_quotes(triple,day=DAY,codes=['000001'],duplicate_sink=audit.consume)
    with pytest.raises(ContractError,match='张数'):
        audit.result()


def test_minute_capacity_uses_whole_end_labelled_minutes_and_1458_trade():
    clocks = ['09:35', '09:36', '09:37', '09:46', '11:00', '11:01', '11:30', '11:31',
              '14:27', '14:28', '14:57', '14:58', '14:59']
    bars = pd.DataFrame([dict(code='000001', timestamp=f'{DAY} {clock}', volume=i+1,
                              total_turnover=(i+1)*10.) for i, clock in enumerate(clocks)])
    result = minute_capacity(bars, ['000001', '000002'], day=DAY).set_index(['code', 'window'])
    assert result.loc[('000001', 'entry'), 'window_volume'] == 2
    assert result.loc[('000001', 'm10'), 'window_volume'] == 4
    assert result.loc[('000001', 'morning'), 'window_volume'] == 13
    assert result.loc[('000001', 'close'), 'window_volume'] == 33
    assert result.loc[('000001', 'close'), 'window_turnover'] == 330
    assert result.loc[('000001', 'close'), 'minute_rows'] == 3
    assert result.loc[('000002', 'entry'), 'minute_rows'] == 0
    assert np.isnan(result.loc[('000002', 'entry'), 'window_volume'])
    bars.loc[bars.timestamp.str.endswith('14:58'), ['volume', 'total_turnover']] = 0
    assert minute_capacity(bars, ['000001'], day=DAY).set_index('window').loc['close', 'minute_rows'] == 2


def test_counterparty_labels_and_direction_specific_day_block():
    summaries = summarize(all_windows()).reset_index()
    labels = build_quote_labels(summaries, reference(), ['000001'], day=DAY, enforce_floor=False)
    for frame in labels.values():
        row = frame.iloc[0]
        assert row.raw_return == pytest.approx(12/11-1)
        assert row.short_return == pytest.approx(10/14-1)
        assert row.mid_return == pytest.approx(13/10.5-1)
        panel = pd.DataFrame(dict(date=[DAY], code=['000001'], f=[1.]))
        block = day_block(panel, frame, ['f'])
        assert isinstance(block, QuoteDayBlock)
        assert block.short_return[0] == row.short_return and block.mid_return[0] == row.mid_return


def test_no_long_no_short_halt_missing_quote_and_floor():
    frame = all_windows()
    frame.loc[frame.source_event_time.str.endswith('09:35:00'), ['ask_price_1', 'ask_qty_1']] = 0
    summaries = summarize(frame).reset_index()
    result = build_quote_labels(summaries, reference(), ['000001'], day=DAY, enforce_floor=False)
    assert result['m10'].iloc[0].no_long and not result['m10'].iloc[0].no_short
    summaries.loc[summaries.window.eq('m10'), 'missing_quote'] = True
    halted = reference(); halted['halted'] = True
    assert build_quote_labels(summaries, halted, ['000001'], day=DAY, enforce_floor=False)['m10'].iloc[0].exclusion_reason == 'halted'
    row = build_quote_labels(summaries, reference(), ['000001'], day=DAY, enforce_floor=False)['m10'].iloc[0]
    assert row.exclusion_reason == 'missing_quote' and not row.label_valid
    with pytest.raises(ContractError, match='门槛'):
        build_quote_labels(summaries, reference(), ['000001'], day=DAY)


def test_three_return_arrays_reach_checkpoint_accumulators():
    scores, longs, shorts, mids = np.array([3., 2., 1., 0.]), np.array([.2, .1, -.1, -.2]), np.array([-.2, -.1, .03, .06]), np.array([.12, .08, .02, -.02])
    flags = np.zeros(4, dtype=bool)
    result = portfolio_day(scores, longs, flags, flags, q=.5, short_return=shorts, mid_return=mids)
    assert result['L'] == pytest.approx(.1)
    assert result['S'] == pytest.approx(.095)
    assert result['A'] == pytest.approx(.0975)
    assert result['A'] == pytest.approx((result['raw_L']+result['raw_S'])/2)
    assert result['mid_L'] == pytest.approx(.05)
    assert result['benchmark'] == pytest.approx(.05)
    block = QuoteDayBlock(date.fromisoformat(DAY), np.zeros((4, 1)), longs, ~flags, flags, flags,
                           np.array(['000001', '000002', '000003', '000004']), shorts, mids)
    records, daily = evaluate_checkpoint({'family': 'regression'}, [scores], [block])
    lrow = next(r for r in daily if r['q'] == .2 and r['strategy'] == 'L')
    assert lrow['value'] == pytest.approx(.15) and lrow['mid_L'] == pytest.approx(.07)
    total = next(r for r in checkpoint_summary(records) if r['q'] == .2 and r['strategy'] == 'L')
    assert total['mid_long']['sum'] == pytest.approx(.07)
    with pytest.raises(ContractError, match='同时提供'):
        portfolio_day(scores, longs, flags, flags, q=.5, short_return=shorts)


def test_process_evaluation_preserves_directional_returns_without_features():
    import pickle
    from types import SimpleNamespace
    from algobench.ml.cohort_scheduler import EvaluationWorkers
    flags = np.zeros(4, dtype=bool)
    block = QuoteDayBlock(date.fromisoformat(DAY), np.zeros((4, 8)), np.array([.2, .1, -.1, -.2]),
        ~flags, flags, flags, np.array(['000001','000002','000003','000004']),
        np.array([-.2, -.1, .03, .06]), np.array([.12, .08, .02, -.02]))
    candidate, scores = {'family':'regression'}, [np.array([3.,2.,1.,0.])]
    expected = evaluate_checkpoint(candidate, scores, [block])
    class Pool:
        def submit(self, function, args, kwargs):
            args, kwargs = pickle.loads(pickle.dumps((args, kwargs)))
            assert not hasattr(args[2][0], 'features')
            result = evaluate_checkpoint(*args, **kwargs)
            return SimpleNamespace(result=lambda:(result,123,0.,0.))
    workers = EvaluationWorkers.__new__(EvaluationWorkers)
    workers.pool, workers.worker_pids, workers.event = Pool(), set(), None
    assert workers.evaluate(candidate, scores, [block]) == expected


def test_projection_contains_only_authorized_columns_and_three_second_context():
    assert len(SNAPSHOT_COLUMNS) == 7
    assert 'total_volume' not in SNAPSHOT_COLUMNS and 'total_turnover' not in SNAPSHOT_COLUMNS
    intervals = snapshot_intervals(DAY)
    assert str(intervals[0].start_inclusive) == f'{DAY} 09:34:57'
    assert str(intervals[-1].end_exclusive) == f'{DAY} 14:57:00'


def test_counterparty_benchmark_cancels_for_two_raw_legs_and_cash():
    scores = np.array([4.,3.,2.,1.]); flags = np.zeros(4, dtype=bool)
    for blocked in (flags, ~flags):
        a = portfolio_day(scores, np.array([.2,.1,-.1,-.2]), blocked, blocked, q=.5,
            short_return=np.array([-.2,-.1,.03,.06]), mid_return=np.array([.12,.08,.02,-.02]))
        b = portfolio_day(scores, np.array([.2,.1,-.1,-.2]), blocked, blocked, q=.5,
            short_return=np.array([-.2,-.1,.03,.06]), mid_return=np.array([.12,.08,.02,-.02])+.4)
        assert a['A'] == pytest.approx((a['raw_L']+a['raw_S'])/2)
        assert b['A'] == pytest.approx(a['A'])
        assert b['L']-a['L'] == pytest.approx(-.4)
        assert b['S']-a['S'] == pytest.approx(.4)


def test_no_limit_price_has_explicit_exclusion_and_features_keep_full_section():
    from algobench.ml.szse344_data import preprocess_features
    frame = all_windows(); frame.loc[frame.source_event_time.str.endswith('09:35:00'), 'ask_qty_1'] = 0
    ref = reference(); ref['limit_up'] = np.nan; ref['new_listing'] = True
    summaries = summarize_stock_quotes(frame, ref.iloc[0], day=DAY, code='000001')
    labels = build_quote_labels(summaries, ref, ['000001'], day=DAY, enforce_floor=False)
    assert all(f.iloc[0].exclusion_reason=='no_limit_price' and not f.iloc[0].label_valid for f in labels.values())
    panel = pd.DataFrame(dict(date=DAY,code=['000001','000002'],f=[1.,100.]))
    scaled = preprocess_features(panel, {'f':'stock'})
    assert scaled.code.tolist() == panel.code.tolist()


def test_batched_backtracking_only_reads_missing_stocks_and_can_cross_lunch():
    from algobench.ml.szse344_quotes import iter_snapshot_summaries,QuoteDuplicateAudit
    direct = all_windows(code='000001')
    sparse = pd.DataFrame([quote('09:25:00',code='000002'),
        *[quote(str(pd.Timestamp(f'{DAY} {start}')+pd.Timedelta(seconds=3)).split(' ')[1],code='000002')
          for start,_ in WINDOWS.values()]])
    data = pd.concat([direct,sparse],ignore_index=True); calls=[]; events=[]
    def load(codes, intervals):
        calls.append((tuple(codes), intervals))
        for code in codes:
            stamps = pd.to_datetime(data.source_event_time); keep=np.zeros(len(data),dtype=bool)
            for interval in intervals:
                keep |= stamps.ge(pd.Timestamp(interval.start_inclusive)) & stamps.lt(pd.Timestamp(interval.end_exclusive))
            yield code,data.loc[keep & data.code.eq(code)].copy()
    result = pd.concat(list(iter_snapshot_summaries(DAY,['000001','000002'],reference(('000001','000002')),
        loader=load,backfill_sink=events.append)),ignore_index=True)
    assert all(codes==('000002',) for codes,_ in calls[1:])
    assert result.uncovered_seconds.eq(0).all()
    close = result.loc[result.code.eq('000002')&result.window.eq('close')].iloc[0]
    assert close.lookback_seconds > 3*3600
    assert events and all(pd.Timestamp(r['start'])>=pd.Timestamp(DAY+' 09:25:00') for r in events)
    audit=QuoteDuplicateAudit()
    def repeated(codes,intervals):
        for code,frame in load(codes,intervals):yield code,pd.concat([frame,frame],ignore_index=True)
    repeated_result=pd.concat(list(iter_snapshot_summaries(DAY,['000001','000002'],reference(('000001','000002')),
        loader=repeated,duplicate_sink=audit.consume)),ignore_index=True)
    pd.testing.assert_frame_equal(repeated_result,result,check_exact=True)
    counts=audit.result()
    assert counts['duplicate_stocks']==2 and counts['duplicate_keys']==len(data)
    assert counts['extra_rows']==len(data) and counts['maximum_rows_per_key']==2


def test_exhausted_0925_backtracking_is_explicit_and_never_unclassified():
    from algobench.ml.szse344_quotes import iter_snapshot_summaries
    def load(codes, intervals):
        for code in codes:
            yield code,pd.DataFrame(columns=SNAPSHOT_COLUMNS)
    summaries=pd.concat(list(iter_snapshot_summaries(DAY,['000001'],reference(),loader=load)),ignore_index=True)
    assert summaries.start_search_complete.all() and not summaries.start_quote_present.any()
    labels=build_quote_labels(summaries,reference(),['000001'],day=DAY,enforce_floor=False)
    assert all(f.exclusion_reason.eq('missing_quote').all() for f in labels.values())
