import numpy as np
import pytest

from algobench.ml.baseline_fill_rules import (
    CLOSE_AM, CLOSE_PM, DAY, DECISION, MINUTE, OPEN_AM, OPEN_PM, SECOND, ExitSlice,
    LegState, Position, QuoteSide, book_present, select,
)


@pytest.mark.parametrize('side', ['long', 'short'])
def test_missing_either_book_side_and_ties_after_filter(side):
    scores = np.array([10, 9, 8, 8, 2, 2, 1, 0])
    bid = book_present([10, 10, 10, 10, 10, 10, 10, 0], [0, 10, 10, 10, 10, 10, 10, 10])
    ask = book_present([10, 0, 10, 10, 10, 10, 10, 10], [10, 10, 10, 10, 10, 10, 0, 10])
    expected = [2, 3] if side == 'long' else [4, 5]
    assert select(scores, bid & ask, .25, side=side).tolist() == expected
    assert select(scores, bid & ask, .5, side=side).tolist() == expected


@pytest.mark.parametrize('side,expected', [('long', .05), ('short', -.05 / 1.2)])
def test_unfilled_entry_stays_cash(side, expected):
    lot = Position(side, .25, 10.)
    lot.fill(ExitSlice(CLOSE_AM, 1, 12))
    assert lot.planned_return() == pytest.approx(expected)
    assert Position(side, 0, 0.).planned_return() == 0.


@pytest.mark.parametrize('side', ['long', 'short'])
def test_retry_partial_minute_then_full(side):
    times = np.r_[np.arange(0, 33, 3), np.arange(60, 120, 3)] * SECOND
    quantity = np.where(times == 30 * SECOND, 0, 1)
    source = QuoteSide(times, np.where(times < MINUTE, 12., 8.), quantity, 120 * SECOND)
    lot = Position(side, 1., 10.)
    for fill in source.minute_slices(0):
        lot.fill(fill)
    assert [s.fraction for s in lot.sales] == [.5, .5]
    assert [s.stamp for s in lot.sales] == [MINUTE, 2 * MINUTE]
    assert lot.planned_return() == pytest.approx(0 if side == 'long' else (10 / 12 + 10 / 8) / 2 - 1)


@pytest.mark.parametrize('side', ['long', 'short'])
@pytest.mark.parametrize('end,next_start', [(CLOSE_AM, OPEN_PM), (CLOSE_PM, DAY + OPEN_AM)])
def test_truncation_and_following_session(side, end, next_start):
    times = end - np.arange(12, 0, -3) * SECOND
    quote = QuoteSide(times, np.full(4, 9.), np.ones(4), end)
    lot = Position(side, 1., 10.)
    for part in quote.minute_slices(times[0]):
        lot.fill(part)
    assert lot.remaining == pytest.approx(.8)
    assert lot.sales == [ExitSlice(end, .2, 9.)]
    times = next_start + np.arange(20) * 3 * SECOND
    quote = QuoteSide(times, np.full(20, 11.), np.ones(20), next_start + MINUTE)
    for part in quote.minute_slices(next_start):
        lot.fill(part)
    assert lot.released == next_start + MINUTE


@pytest.mark.parametrize('side', ['long', 'short'])
def test_no_exit_quote_carry_many_days_then_trade_again(side):
    blocked = Position(side, 1, 10.)
    zero = Position(side, 0, 0.)
    for day in range(7):
        empty = QuoteSide([], [], [], day * DAY + CLOSE_PM)
        assert list(empty.minute_slices(day * DAY + OPEN_PM)) == []
    blocked.fill(ExitSlice(7 * DAY + DECISION + SECOND, 1, 10.))
    state = LegState()
    scores = np.array([3., 2., 1.]) if side == 'long' else np.array([1., 2., 3.])
    codes = np.array(['a', 'b', 'c'])
    for day in range(9):
        selected, _, occupied, excluded = state.trade(scores, codes, [True] * 3,
            [blocked, zero, zero] if day == 0 else [zero] * 3, day * DAY + DECISION, .2, side=side)
        held = 0 < day < 8
        assert selected.tolist() == ([1] if held else [0])
        assert (occupied, excluded) == ((1., 1) if held else (0., 0))


@pytest.mark.parametrize('side', ['long', 'short'])
def test_delisting_and_terminal_valuation(side):
    lost = Position(side, .4, 10.)
    lost.finish(stamp=3 * DAY, delisted=True)
    assert lost.planned_return() == -.4
    assert lost.outstanding(3 * DAY) == 0.
    marked = Position(side, .5, 10.)
    marked.fill(ExitSlice(CLOSE_PM, .25, 10.))
    marked.finish(stamp=3 * DAY, last_price=8.)
    expected = -.2 if side == 'long' else .25
    assert marked.planned_return() == pytest.approx(.5 * .75 * expected)
    assert marked.outstanding(3 * DAY) == .375


def test_sparse_unchanged_book_carries_to_next_snapshot():
    source = QuoteSide([0, 27 * SECOND], [10, 12], [100, 100], MINUTE)
    trades = list(source.minute_slices(0))
    assert trades == [ExitSlice(MINUTE, 1., (27*10 + 33*12) / 60)]
