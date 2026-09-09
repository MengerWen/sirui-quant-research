import numpy as np
import pandas as pd
from algobench.c33_analysis import wave_relations
from algobench.c33_wave_accel import wave_relations_compiled


def test_wave_reductions_preserve_prior_only_reference_and_partial_grids():
    rng = np.random.default_rng(901)
    n = 45
    frame = pd.DataFrame(dict(date='2026-04-01', code=rng.choice(['000001', '000002', '000003'], n),
        ts=pd.Timestamp('2026-04-01 09:30') + pd.to_timedelta(rng.choice([0, 10, 20, 100, 101, 1000, 1020, 2000, 299999], n), unit='ms'),
        qty=rng.choice([100, 137, 200], n), side=rng.choice(['B', 'S', '?'], n),
        amount_limit=rng.choice([1000., 1010., np.nan], n), amount_mid=rng.choice([1000., 1050.], n),
        spread_0ms=rng.choice([1., 10.], n), depth_0ms=rng.choice([1000., 10000.], n),
        volume_1000ms=rng.choice([0., 100.], n), rv_10s=np.nan, rv_60s=0.))
    expected, actual = wave_relations(frame), wave_relations_compiled(frame)
    for name in expected:
        keys = list(expected[name].columns[:10])
        a, b = [v.sort_values(keys).reset_index(drop=True) for v in (actual[name], expected[name])]
        pd.testing.assert_frame_equal(a, b, check_dtype=False, check_exact=True, obj=name)
