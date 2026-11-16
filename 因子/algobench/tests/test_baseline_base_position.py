import numpy as np
import pytest

from algobench.ml.baseline_base_position import BaseBook, OverlayBook, daily_values, target_units


def arr(*values):
    return np.array(values, dtype=float)


def test_old_snapshot_is_converted_before_rescaling():
    target = target_units(arr(.5, .5), arr(10, 20), arr(12, 20), 1000)
    np.testing.assert_allclose(target, arr(1000 / 22, 500 / 22))
    assert target @ arr(12, 20) == pytest.approx(1000)


def test_equal_weight_drifts_and_waits_for_executable_open():
    book = BaseBook(2, 100)
    book.open(arr(10, 20), [True, False], arr(5, 2.5))
    np.testing.assert_allclose(book.units, arr(5, 0))
    assert book.value(arr(10, 20)) == pytest.approx(100)
    book.open(arr(11, 21), [True, True])
    np.testing.assert_allclose(book.units, arr(5, 2.5))
    book.open(arr(13, 22), [True, True])
    np.testing.assert_allclose(book.units, arr(5, 2.5))
    assert book.value(arr(13, 22)) == pytest.approx(117.5)


@pytest.mark.parametrize('scale', [1., 10_000., 1_000_000.])
@pytest.mark.parametrize('weights,expected_base,expected_add', [
    ((.6, .4), 1.002, .0032), ((.5, .5), 1., .0035),
])
def test_two_base_weights_and_homogeneous_amounts(scale, weights, expected_base, expected_add):
    base = BaseBook(2, scale)
    overlay = OverlayBook(2)
    opening = arr(10, 20)
    base.open(opening, [True, True], target_units(arr(*weights), opening, opening, scale))
    overlay.open(base.units, opening, [True, True])
    assert overlay.enter(0, 1, 100., 10, 1.) == 0
    previous = base.units * opening
    overlay.open(base.units, opening, [True, True])
    long = overlay.enter(0, 1, .1 * previous[0], 10, 1.)
    short = overlay.enter(1, -1, .1 * previous[1], 20, 1.)
    overlay.exit(0, 1, long, 10.2)
    overlay.exit(1, -1, short, 19)
    close = arr(10.1, 19.8)
    b, a = base.value(close), overlay.value(base, close)
    row = daily_values(b, a, scale, 0.)
    assert b / scale == pytest.approx(expected_base)
    assert a / scale == pytest.approx(expected_add)
    assert row['wealth'] / scale == pytest.approx(expected_base + expected_add)


@pytest.mark.parametrize('adjusted,quantity', [(1200, 100), (800, 100), (50, 50)])
def test_same_day_buy_cannot_increase_salable_inventory(adjusted, quantity):
    overlay = OverlayBook(1)
    overlay.open(arr(1000), arr(10), [True])
    overlay.open(arr(adjusted), arr(10), [True])
    sold = overlay.enter(0, -1, 1000, 10, 1.)
    assert sold == quantity
    overlay.exit(0, -1, sold, 9)
    assert overlay.units[0] == adjusted
    base = BaseBook(1, 10 * adjusted)
    base.open(arr(10), [True], arr(adjusted))
    assert overlay.value(base, arr(10)) == pytest.approx(quantity)


def test_prior_short_and_base_reduction_keep_separate_targets():
    base = BaseBook(1, 10_000)
    overlay = OverlayBook(1)
    base.open(arr(10), [True], arr(1000))
    overlay.open(base.units, arr(10), [True])
    overlay.open(base.units, arr(10), [True])
    sold = overlay.enter(0, -1, 1000, 10, 1.)
    base.open(arr(10), [True], arr(50))
    overlay.open(base.units, arr(10), [True])
    assert overlay.units[0] == 0
    assert overlay.salable[0] == 0
    overlay.exit(0, -1, sold, 9)
    assert overlay.units[0] == 100
    overlay.open(base.units, arr(10), [True])
    assert overlay.units[0] == 50
    assert overlay.value(base, arr(10)) == pytest.approx(100)


def test_prior_long_keeps_old_inventory_for_its_exit_and_marks_daily():
    base = BaseBook(1, 10_000)
    overlay = OverlayBook(1)
    base.open(arr(10), [True], arr(1000))
    overlay.open(base.units, arr(10), [True])
    overlay.open(base.units, arr(10), [True])
    bought = overlay.enter(0, 1, 1000, 10, 1.)
    assert overlay.value(base, arr(9.8)) == pytest.approx(-20)
    base.open(arr(10), [True], arr(0))
    overlay.open(base.units, arr(10), [True])
    assert overlay.units[0] == 100
    overlay.exit(0, 1, bought, 10.1)
    assert overlay.units[0] == 0
    assert overlay.value(base, arr(10.1)) == pytest.approx(10)


def test_economic_units_cross_split_without_an_extra_gain():
    base = BaseBook(1, 1000)
    overlay = OverlayBook(1)
    base.open(arr(10), [True], arr(100))
    overlay.open(base.units, arr(10), [True])
    overlay.open(base.units, arr(10), [True])
    quantity = overlay.enter(0, 1, 100, 10, 1.)
    post_split_mark = 2 * 4.9
    overlay.open(base.units, arr(post_split_mark), [True])
    assert overlay.value(base, arr(post_split_mark)) == pytest.approx(-2)
    overlay.exit(0, 1, quantity, 2 * 5.1)
    assert overlay.value(base, arr(10.2)) == pytest.approx(2)


def test_daily_link_and_nonpositive_wealth():
    first = daily_values(100, 10, 100, 0)
    second = daily_values(100, 20, 100, 10)
    assert first['wealth_return'] == .1
    assert second['wealth_return'] == pytest.approx(10 / 110)
    assert (1 + first['wealth_return']) * (1 + second['wealth_return']) == pytest.approx(1.2)
    assert daily_values(100, -110, 100, 0)['wealth_return'] == -1.1
    assert daily_values(100, -100, 100, -110)['wealth_return'] is None


@pytest.mark.parametrize('direction,exit_price,expected', [(1, 11., .99261), (-1, 9., .99329)])
def test_actual_fills_pay_their_own_side_fee(direction, exit_price, expected):
    rates = (.9e-4, 5.9e-4)
    base = BaseBook(1, 100., rates)
    base.open(arr(10.), [True], arr(10.))
    overlay = OverlayBook(1, np.array([0]), rates)
    overlay.open(base.units, arr(10.), [True])
    overlay.open(base.units, arr(10.), [True])
    quantity = overlay.enter(0, direction, 20., 10., .5)
    assert quantity == 1.
    overlay.exit(0, direction, .4, exit_price)
    overlay.exit(0, direction, .6, exit_price, final=True)
    assert overlay.value(base, arr(10.)) == pytest.approx(expected)
    assert overlay.market_values(base, arr(10.)) == pytest.approx((expected, 0.))
    assert base.value(arr(10.)) == pytest.approx(99.991)


def test_marks_and_unfilled_entries_do_not_pay_exit_fees():
    base = BaseBook(1, 100.)
    base.open(arr(10.), [True], arr(10.))
    overlay = OverlayBook(1, fee_rates=(.9e-4, 5.9e-4))
    overlay.open(base.units, arr(10.), [True])
    overlay.open(base.units, arr(10.), [True])
    assert overlay.enter(0, 1, 10., 10., 0.) == 0.
    assert overlay.fees_difference == 0.
    overlay.enter(0, 1, 10., 10., 1.)
    assert overlay.value(base, arr(11.)) == pytest.approx(.9991)
    assert overlay.fees_difference == pytest.approx(.0009)
