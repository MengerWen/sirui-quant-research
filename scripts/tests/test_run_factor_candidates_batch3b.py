import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from run_factor_candidates_batch3b import select_dates


def test_cold_source_dates_include_maximum_and_both_rule_regimes():
    amounts = pd.Series([10., 1000., 200., 30., 50., 40.],
        index=['2024-01-02', '2026-07-03', '2024-03-29', '2025-03-31', '2026-10-22', '2026-10-29'])
    dates = select_dates(amounts)
    assert len(set(dates)) == 5
    assert {'2024-03-29', '2026-10-22', '2026-10-29', '2024-01-02'} <= set(dates)
    assert '2026-07-03' not in dates
