import numpy as np
import pandas as pd
import pytest

from algobench.ml.contracts import ContractError
from algobench.ml.szse344_fill_correction import (
    carry_sessions,
    fill_adjusted_returns,
    first_continuous_quote,
    window_side_fill,
)
from algobench.ml.szse344_quotes import normalize_quotes, summarize_stock_quotes


DAY = '2026-01-09'
CODE = '000001'
NEXT = ('2026-01-12', '2026-01-13', '2026-01-14', '2026-01-15', '2026-01-16')
REFERENCE = dict(limit_up=20., limit_down=5.)


def quote(stamp, *, bid=10., ask=12., bqty=100., aqty=100.):
    return dict(code=CODE, source_event_time=stamp, bid_price_1=bid, ask_price_1=ask,
                bid_qty_1=bqty, ask_qty_1=aqty, last_price=11.)


def recover(frame, window, book_side):
    windows = summarize_stock_quotes(pd.DataFrame(frame), REFERENCE, day=DAY, code=CODE)
    chosen = windows.loc[windows.window.eq(window)]
    return window_side_fill(chosen, [REFERENCE['limit_up' if book_side == 'ask' else 'limit_down']], book_side)


@pytest.mark.parametrize('direction,entry_side,exit_side', [
    ('long', 'ask', 'bid'), ('short', 'bid', 'ask'),
])
@pytest.mark.parametrize('entry_missing', ['partial', 'entire', 'both'])
def test_entry_partial_and_entire_absence(direction, entry_side, exit_side, entry_missing):
    absent = {f'{entry_side[0]}qty': 0.}
    if entry_missing == 'both':
        absent = dict(bqty=0., aqty=0.)
    frame = [
        quote(f'{DAY} 09:35:00', **absent),
        quote(f'{DAY} 09:35:15', **({} if entry_missing == 'partial' else absent)),
        quote(f'{DAY} 11:00:00', bid=13., ask=14.),
    ]
    entry = recover(frame, 'entry', entry_side)
    exit_ = recover(frame, 'morning', exit_side)
    result = fill_adjusted_returns(entry, exit_, [np.nan], side=direction)
    f_in = .75 if entry_missing == 'partial' else 0.
    expected = 13 / 12 - 1 if direction == 'long' else 10 / 14 - 1
    assert result.f_in[0] == f_in
    assert result.f_out[0] == 1
    assert result.planned_return[0] == pytest.approx(f_in * expected)
    assert not result.needs_carry[0]
    if f_in:
        assert result.filled_return[0] == pytest.approx(expected)
    else:
        assert np.isnan(entry.price[0]) and np.isnan(result.filled_return[0])


@pytest.mark.parametrize('direction,entry_side,exit_side', [
    ('long', 'ask', 'bid'), ('short', 'bid', 'ask'),
])
@pytest.mark.parametrize('both', [False, True])
def test_exit_partial_absence_blends_returns_after_pricing_tranches(direction, entry_side, exit_side, both):
    absent = dict(bqty=0., aqty=0.) if both else {f'{exit_side[0]}qty': 0.}
    frame = [quote(f'{DAY} 09:35:00'), quote(f'{DAY} 11:00:00', bid=13., ask=14.),
             quote(f'{DAY} 11:15:00', **absent)]
    entry = recover(frame, 'entry', entry_side)
    exit_ = recover(frame, 'morning', exit_side)
    result = fill_adjusted_returns(entry, exit_, [8.], side=direction)
    expected = .5 * (13 / 12 + 8 / 12) - 1 if direction == 'long' else .5 * (10 / 14 + 10 / 8) - 1
    assert result.f_out[0] == .5
    assert result.needs_carry[0] and not result.unresolved[0]
    assert result.planned_return[0] == pytest.approx(expected)
    assert result.filled_return[0] == result.planned_return[0]


@pytest.mark.parametrize('direction,entry_side,exit_side', [
    ('long', 'ask', 'bid'), ('short', 'bid', 'ask'),
])
@pytest.mark.parametrize('outcome', ['third_day', 'same_day', 'unresolved'])
def test_full_exit_absence_uses_first_continuous_quote_or_remains_missing(
        direction, entry_side, exit_side, outcome):
    absent = {f'{exit_side[0]}qty': 0.}
    entry_frame = [quote(f'{DAY} 09:35:00'), quote(f'{DAY} 11:00:00', **absent),
                   quote(f'{DAY} 14:27:00', **absent)]
    horizon = 'morning' if outcome == 'same_day' else 'close'
    calendar = list(carry_sessions(DAY, horizon, NEXT))
    assert [delay for delay, _, _ in calendar] == ([0] if horizon == 'morning' else []) + [
        d for d in range(1, 6) for _ in range(2)]
    found = None
    for delay, left, right in calendar:
        day = left.date().isoformat()
        eligible = ((outcome == 'third_day' and delay == 3)
                    or (outcome == 'same_day' and delay == 0))
        snapshots = normalize_quotes(pd.DataFrame([
            quote(str(right), bid=50., ask=60.),
            quote(str(left), **({} if eligible or delay == 2 else absent)),
            quote(f'{day} 09:25:00', bid=50., ask=60.),
            quote(f'{day} 15:00:00', bid=50., ask=60.),
        ]), day=day, codes=[CODE])
        quote_in_session = first_continuous_quote(snapshots, side=direction, start=left,
                                                  end=right, halted=delay == 2)
        if quote_in_session is not None:
            found = delay, quote_in_session
            break
    entry = recover(entry_frame, 'entry', entry_side)
    exit_ = recover(entry_frame, horizon, exit_side)
    result = fill_adjusted_returns(entry, exit_, [np.nan if found is None else found[1][1]], side=direction)
    assert result.f_out[0] == 0
    assert result.needs_carry[0]
    if outcome == 'unresolved':
        assert found is None and result.unresolved[0] and np.isnan(result.planned_return[0])
    else:
        delay, (stamp, _) = found
        assert delay == (3 if outcome == 'third_day' else 0)
        assert stamp == pd.Timestamp(f'{NEXT[2]} 09:30:00' if delay else f'{DAY} 13:00:00')
        expected = 10 / 12 - 1
        assert result.planned_return[0] == pytest.approx(expected)


def test_integer_integral_preserves_three_seconds_of_observed_price():
    frame = [quote(f'{DAY} 11:00:00', ask=812.34),
             quote(f'{DAY} 11:00:03', aqty=0.)]
    windows = summarize_stock_quotes(pd.DataFrame(frame), dict(limit_up=999.91, limit_down=5.),
                                     day=DAY, code=CODE)
    morning = windows.loc[windows.window.eq('morning')].copy()
    result = window_side_fill(morning, [999.91], 'ask')
    assert result.fraction[0] == 3 / 1800
    assert result.price[0] == 812.34
    morning['ask_mean'] += .0000000013
    with pytest.raises(ContractError, match='cannot be uniquely recovered'):
        window_side_fill(morning, [999.91], 'ask')


def test_uncovered_quote_is_not_an_observed_missing_side():
    frame = [quote(f'{DAY} 09:35:03')]
    result = recover(frame, 'entry', 'ask')
    assert np.isnan(result.fraction[0]) and np.isnan(result.price[0])
