"""Causality and denominator tests for the development probes."""
import numpy as np
from scripts.dev_t0_events import History, triggers, returns, reserved, event_score
from scripts.dev_t0_targets import fixed_head, models, predict, sell_outcomes


def test_first_crossing_precedes_larger_later_score():
    scores = np.array([[0., 1., 1.], [10., 20., 0.], [0., 0., 1.]])
    mask = np.ones(3, bool)
    first = triggers(scores, mask, 2)
    np.testing.assert_array_equal(first, [[0, 0], [1, 2]])
    scores[1:] *= 100
    np.testing.assert_array_equal(triggers(scores, mask, 2), first)
    np.testing.assert_array_equal(reserved(scores, np.array([572, 780, 781]), 2),
                                  [[0, 1], [1, 0]])


def test_history_zero_and_missing_observations_expire():
    h = History((1, 2))
    for _ in range(10):
        h.update(np.array([[0., np.nan]]))
    np.testing.assert_allclose(h.mean(), [[0., np.nan]])
    for _ in range(20):
        h.update(np.array([[1., 2.]]))
    np.testing.assert_allclose(h.mean(), [[1., 2.]])
    s = event_score(np.array([[6., 2., 2.]]), np.ones((1, 3)),
                    np.array([[97., 97., 97.]]), np.ones(3)*100, np.ones(3)*90)
    np.testing.assert_allclose(s, [[.09, 0., 0.]])


def test_rejected_and_unclosed_orders_keep_their_slots():
    p = np.full((16, 3), 10.)
    p[0, 0] = 11.
    p[15, 1] = np.nan
    a, b, _, net = returns(p, np.zeros(3, int), np.arange(3), np.full(3, 11.), np.full(3, 9.))
    np.testing.assert_array_equal(a, [False, True, True])
    np.testing.assert_array_equal(b, [False, False, True])
    np.testing.assert_allclose(net, [0., -1016.8, -16.8])
    np.testing.assert_array_equal(fixed_head(np.array([2, 3, 0, 1]), [2, 0], 2), [3, 1])


def test_sell_cash_delayed_and_terminal_costs():
    bid = np.array([[10., np.nan, 10.], [np.nan]*3])
    ask = np.full_like(bid, np.nan)
    later = ask.copy()
    later[1, 0] = 11.
    value, due = sell_outcomes(bid, ask, later, np.full_like(bid, 9.))
    np.testing.assert_allclose(value[0], [-1006.8, 0., 993.2])
    np.testing.assert_array_equal(due[0], [1, 0, 2])


def test_unavailable_labels_cannot_change_monthly_scores():
    rng = np.random.default_rng(4)
    x = rng.normal(size=(8, 60, 8))
    x[:, :, 0] = 1.
    y = rng.normal(size=x.shape[:2])
    ok = np.ones_like(y, dtype=bool)
    due = np.arange(8)[:, None] + (np.arange(60) % 3 == 0)
    def fit():
        return predict(x[5], models(x, y, y, ok, due, ok, 5))
    before = fit()
    y[due >= 5] += 1e6
    after = fit()
    assert len(before) == 9
    for key, scores in before.items():
        np.testing.assert_array_equal(after[key], scores)
