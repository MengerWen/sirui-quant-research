from datetime import date, datetime, time, timedelta, timezone

import pytest

from algobench.pit_board_buckets import (
    BUCKET_NAMES, HistogramBin, classify_board, merge_board_buckets,
    reduce_board_sketches, summarize_board_day,
)


CN = timezone(timedelta(hours=8))
DAYS = [date(2026, 6, day) for day in (25, 26, 29, 30)]


def at(day, hour=9):
    return datetime.combine(day, time(hour), tzinfo=CN)


@pytest.mark.parametrize(('code', 'expected'), [
    ('600000', 'sse_main_60'), (' 605001.xshg ', 'sse_main_60'),
    ('688001.SH', 'sse_star_688'), ('000001.XSHE', 'szse_main_00'),
    ('002001', 'szse_main_00'), ('003001.SZ', 'szse_main_00'),
    ('300001', 'szse_chinext_30'), ('301001.sz', 'szse_chinext_30'),
    ('689009.SH', None), ('900901', None), ('830001', None), ('000001.SH', None),
    ('600000.SZ', None), ('688001.UNKNOWN', None), ('600000.', None),
    ('000001.SZ.EXTRA', None), ('６０００００', None), ('1', None), (1, None),
])
def test_classify_board(code, expected):
    assert classify_board(code) == expected


def test_single_pass_buckets_keep_global_rows_and_explicit_bin_boundaries():
    rows = ((code, value, 2.0) for code, value in (
        ('600000', 0.0), ('688001', 1.0), ('000001', 1.5), ('300001', 2.0), ('689001', 3.0)))
    sketch = summarize_board_day(DAYS[0], at(DAYS[0], 15), rows, edges=(1, 2))
    global_bins = sketch.buckets['all_market']
    assert global_bins == (HistogramBin(1, 2, 0, 0), HistogramBin(2, 4, 5, 6.5),
                           HistogramBin(2, 4, 10, 26))
    assert [sum(item.count for item in sketch.buckets[name]) for name in BUCKET_NAMES] == [5, 1, 1, 1, 1]


def test_pit_window_and_ewma_reject_same_session_and_late_arrivals():
    decision = at(DAYS[-1])
    first = summarize_board_day(DAYS[0], at(DAYS[1]), [('600000', 2, 1)], edges=[])
    late = summarize_board_day(DAYS[1], decision, [('600000', 9, 1)], edges=[])
    third = summarize_board_day(DAYS[2], at(DAYS[2], 16), [('600001', 4, 2)], edges=[])
    same_day = summarize_board_day(DAYS[3], at(DAYS[3], 8), [('600002', 8, 1)], edges=[])
    args = dict(decision_at=decision.astimezone(timezone.utc), trading_calendar=DAYS, edges=[])
    expanding = reduce_board_sketches([late, same_day, third, first], **args)
    assert expanding == merge_board_buckets(first.buckets, third.buckets)
    assert expanding['sse_main_60'] == (HistogramBin(2, 3, 10, 36),)
    weighted = reduce_board_sketches([third, first, same_day, late], half_life_sessions=1, **args)
    assert weighted['all_market'] == (HistogramBin(2, 2.25, 8.5, 33),)
    assert weighted['sse_main_60'] == weighted['all_market']
    assert weighted['sse_star_688'] == (HistogramBin(),)
    args['decision_at'] += timedelta(seconds=1)
    assert reduce_board_sketches([first, late, third, same_day], **args)['all_market'][0].count == 3


def test_empty_and_invalid_summaries_fail_closed():
    empty = summarize_board_day(DAYS[0], at(DAYS[0]), [], edges=(1,))
    assert empty.buckets['all_market'] == (HistogramBin(), HistogramBin())
    with pytest.raises(ValueError, match='strictly increasing'):
        summarize_board_day(DAYS[0], at(DAYS[0]), [], edges=(1, 1))
    with pytest.raises(ValueError, match='observations require'):
        summarize_board_day(DAYS[0], at(DAYS[0]), [('600000', float('nan'), 1)], edges=[])
    with pytest.raises(ValueError, match='positive finite weights'):
        summarize_board_day(DAYS[0], at(DAYS[0]), [('600000', 2, 0)], edges=[])
    with pytest.raises(ValueError, match='timezone-aware'):
        summarize_board_day(DAYS[0], datetime.combine(DAYS[0], time()), [], edges=[])
    with pytest.raises(ValueError, match='precedes'):
        summarize_board_day(DAYS[1], at(DAYS[0]), [], edges=[])
    with pytest.raises(ValueError, match='edges differ'):
        reduce_board_sketches([empty], decision_at=at(DAYS[-1]), trading_calendar=DAYS, edges=[])
    with pytest.raises(ValueError, match='duplicate'):
        reduce_board_sketches([empty, empty], decision_at=at(DAYS[-1]), trading_calendar=DAYS, edges=(1,))
    with pytest.raises(ValueError, match='half life'):
        reduce_board_sketches([], decision_at=at(DAYS[-1]), trading_calendar=DAYS,
                              edges=(), half_life_sessions=-1)
    with pytest.raises(ValueError, match='outside'):
        reduce_board_sketches([], decision_at=at(DAYS[-1]), trading_calendar=DAYS[:-1], edges=())
    with pytest.raises(ValueError, match='off-calendar'):
        reduce_board_sketches([empty], decision_at=at(DAYS[-1]), trading_calendar=DAYS[1:], edges=(1,))
    with pytest.raises(ValueError, match='merge weights'):
        merge_board_buckets(empty.buckets, empty.buckets, right_weight=-1)
