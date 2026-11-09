from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from complete_szse344_d23 import ContractError, daily_a


def legs(old):
    return pd.DataFrame(dict(date=['2025-01-02']*4, model=['ensemble']*4, neutralized=False,
        subset='all', q=.05, L=[.125, .125, 0., np.nan], S=[-.0625, -.0625, -.0625, 0.],
        L_trades=[2, 3, 0, 0], S_trades=[2, 2, 2, 0], value=old))


def test_d23_keeps_unequal_and_zero_trade_days_and_propagates_missing_leg():
    values, proof = daily_a(legs([.03125, np.nan, np.nan, np.nan]))
    np.testing.assert_array_equal(values, [.03125, .03125, -.03125, np.nan])
    assert (proof['bitwise_rows'], proof['equal_missing_rows'], proof['unequal_rows']) == (1, 1, 2)


@pytest.mark.parametrize('old', [np.nextafter(.03125, 1.), np.nan])
def test_equal_count_formula_must_match_bits_and_missing_state(old):
    with pytest.raises(ContractError, match='D20 daily A mismatch'):
        daily_a(legs([old, np.nan, np.nan, np.nan]))


def test_signed_zero_is_part_of_the_reference():
    frame = legs([0., np.nan, np.nan, np.nan])
    frame.loc[0, ['L', 'S']] = -0.
    with pytest.raises(ContractError, match='D20 daily A mismatch'):
        daily_a(frame)
