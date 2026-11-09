from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from prepare_szse344_d24 import daily_slices


def test_daily_slices_preserve_keys_and_signed_values():
    dates = ['2024-07-02','2024-07-01','2024-07-02','2024-07-01']
    index = pd.MultiIndex.from_arrays([dates, ['000001','000001','000002','000002']])
    original = pd.Series([0., 1., float('nan'), 3.], index=index)
    values = {'stock': original, 'market': pd.Series([2.], index=['2024-07-01'])}
    offsets = daily_slices(values)
    assert set(offsets) == {'stock'}
    for day, selection in offsets['stock'].items():
        pd.testing.assert_series_equal(values['stock'].iloc[selection],
                                       original.loc[original.index.get_level_values(0) == day])
