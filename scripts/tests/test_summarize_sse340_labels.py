from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from summarize_sse340_labels import price_comparison


def test_l2_price_comparison_uses_same_window_vwap_and_omits_unknown_prices():
    windows = pd.DataFrame(dict(window=['entry']*3+['close'],
        mid_mean=[10.01, 9.99, np.nan, 20.], minute_vwap=[10.,10.,10.,20.]))
    rows = {r['window']:r['relative_mid_minus_minute_vwap_bp'] for r in price_comparison(windows)}
    assert rows['entry']['n'] == 2
    assert abs(rows['entry']['mean']) < 1e-10
    assert abs(rows['entry']['min'] + 10.) < 1e-10
    assert rows['close']['mean'] == 0.
