"""Diagnostic quote facts preserve unavailable sides and finite price units."""
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import numpy as np
import pandas as pd
from _pure_execution_evidence import BookFacts


def test_missing_opponent_quote_is_unknown():
    values = BookFacts.bbo(pd.Series({'best_bid_tick_pre':100000,'best_ask_tick_pre':pd.NA}))
    assert values[0]==10.
    assert np.isnan(values[1])


def test_missing_book_has_two_unknown_sides():
    assert np.isnan(BookFacts.bbo(None)).all()


def test_finite_book_prices_preserve_raw_scale():
    assert BookFacts.bbo(pd.Series({'best_bid_tick_pre':100000,'best_ask_tick_pre':100100}))==[10.,10.01]
