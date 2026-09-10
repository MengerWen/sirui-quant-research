import numpy as np
import pytest

from algobench.formal_contexts import build_order_context_matrix, ORDER_CONTEXT_IDS_V2
from test_formal_contexts import _order_inputs


def calculate(lifecycle, prestate, events):
    return build_order_context_matrix(lifecycle, prestate, events, depth_scale=900.,
                                     marketability_scale_ticks=2.8853900817779268,
                                     book_decay_ticks=4.328085122666891)


def test_signed_book_and_depth_preserve_opposing_evidence():
    lifecycle, prestate, events, _ = _order_inputs()
    prestate["same_best_qty_pre"], prestate["opponent_best_qty_pre"] = 200., 700.
    result = calculate(lifecycle, prestate, events)
    assert result.ids == ORDER_CONTEXT_IDS_V2
    np.testing.assert_allclose(result["x04_signed_book_imbalance"], [150/850, -150/850])
    np.testing.assert_allclose(result["x05_absolute_book_imbalance"], 150/850)
    np.testing.assert_allclose(result["x27_relative_best_depth"], -500/900)
    np.testing.assert_allclose(result["x28_absolute_best_depth"], 1-np.exp(-1.))


def test_market_order_is_observed_without_price_or_quotes():
    lifecycle, prestate, events, _ = _order_inputs()
    lifecycle["ord_type"], lifecycle["submit_price_tick"] = "M", np.nan
    prestate["best_bid_tick_pre"], prestate["best_ask_tick_pre"] = np.nan, np.nan
    result = calculate(lifecycle, prestate, events)
    assert result.coverage[:, result.ids.index("x06_passive_neartouch")].all()
    np.testing.assert_array_equal(result["x06_passive_neartouch"], 0.)
    np.testing.assert_array_equal(result["x15_aggressive"], 1.)


def test_u_order_uses_same_quote_for_both_price_decisions():
    lifecycle, prestate, events, _ = _order_inputs()
    lifecycle["ord_type"], lifecycle["submit_price_tick"] = "U", np.nan
    result = calculate(lifecycle, prestate, events)
    np.testing.assert_allclose(result["x06_passive_neartouch"], 1-np.exp(-2/2.8853900817779268))


def test_fixed_book_decay_detects_wider_absolute_price_gaps():
    lifecycle, prestate, events, _ = _order_inputs()
    original = calculate(lifecycle, prestate, events)
    for name in ("bid_prices_topn_pre", "ask_prices_topn_pre"):
        prestate[name] = prestate[name].map(lambda prices: np.array(prices[0]) + 2*(np.asarray(prices)-prices[0]))
    wider = calculate(lifecycle, prestate, events)
    assert np.all(wider["x25_common_book_frontloaded"] < original["x25_common_book_frontloaded"])


def test_missing_one_side_depth_has_no_extreme_imbalance():
    lifecycle, prestate, events, _ = _order_inputs()
    prestate["bid_depth_topn_pre"] = np.nan
    result = calculate(lifecycle, prestate, events)
    assert not result.coverage[:, result.ids.index("x04_signed_book_imbalance")].any()
    np.testing.assert_array_equal(result["x04_signed_book_imbalance"], 0.)


def test_v2_rejects_missing_frozen_book_scale():
    lifecycle, prestate, events, _ = _order_inputs()
    with pytest.raises(ValueError, match="frozen BBO"):
        build_order_context_matrix(lifecycle, prestate, events, depth_scale=900.)


@pytest.mark.parametrize("case", ["regular","market","unpriced_u","missing_book","empty_levels"])
def test_shared_reference_contexts_match_the_historical_builder_exactly(case):
    lifecycle,prestate,events,_=_order_inputs()
    if case=="market":lifecycle["ord_type"]="M"
    if case=="unpriced_u":lifecycle["ord_type"],lifecycle["submit_price_tick"]="U",np.nan
    if case=="missing_book":prestate["best_bid_tick_pre"],prestate["book_imbalance_pre"]=np.nan,np.nan
    if case=="empty_levels":
        prestate["bid_prices_topn_pre"]=prestate["bid_prices_topn_pre"].map(lambda _:[])
        prestate["bid_qty_topn_pre"]=prestate["bid_qty_topn_pre"].map(lambda _:[])
    expected=build_order_context_matrix(lifecycle,prestate,events)
    current=calculate(lifecycle,prestate,events)
    reference=current.reference_contexts
    assert len(reference.ids)==7
    for i,name in enumerate(reference.ids):
        at=expected.ids.index(name)
        np.testing.assert_array_equal(reference.values[:,i],expected.values[:,at])
        np.testing.assert_array_equal(reference.coverage[:,i],expected.coverage[:,at])
