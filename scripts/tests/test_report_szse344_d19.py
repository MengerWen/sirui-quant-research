from datetime import date
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from report_szse344_d19 import keys_for_blocks, neutralized_scores


def test_neutralization_uses_only_point_in_time_complete_rows():
    block = SimpleNamespace(trade_date=date(2025, 2, 6), size=6,
        stock_codes=np.array(list('ABCDEF')),
        **{name: np.arange(6) for name in ('raw_return', 'short_return', 'mid_return',
                                          'no_long', 'no_short')})
    industries = pd.Series(['x', 'x', 'x', 'y', 'y'], index=list('ABCDE'))
    cap = pd.Series(np.exp([1., 2., 3., 1., 2., 2.]), index=list('ABCDEF'))
    scores = np.array([4., 10., 6., 5., 7., 90.])
    scored, residual = neutralized_scores(block, scores, industries, cap)
    np.testing.assert_array_equal(scored.stock_codes, list('ABCDE'))
    np.testing.assert_allclose([residual[:3].sum(), residual[3:].sum(),
                                residual @ np.log(cap.iloc[:5])], 0., atol=1e-12)
    keys = keys_for_blocks([block, block])
    assert keys['date'].to_pylist() == ['2025-02-06']*12
    assert keys['code'].to_pylist() == list('ABCDEF')*2
