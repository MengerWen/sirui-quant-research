from fractions import Fraction
import numpy as np
import pandas as pd

from algobench.c33_analysis import continuous_relations
from algobench.c33_continuous_accel import continuous_relations_compiled, within_scale


def test_native_scale_boundaries_match_exact_binary_rationals():
    rng = np.random.default_rng(125)
    for tolerance in (100, 250, 500, 1000):
        for base in [1e-280, 1e-15, .1, 1., 2., 1000., 1e200, *rng.uniform(.01, 10000., 200)]:
            boundary = base * (10000 + tolerance) / 10000
            for value in [np.nextafter(boundary, 0.), boundary, np.nextafter(boundary, np.inf)]:
                expected = Fraction(float(value)) * 10000 <= Fraction(float(base)) * (10000 + tolerance)
                assert within_scale(base, value, tolerance) == expected


def test_all_continuous_reductions_match_enumeration():
    rng = np.random.default_rng(85)
    n = 30
    frame = pd.DataFrame(dict(date='2026-04-01', code=rng.choice(['000001', '000002', '000003'], n),
        ts=pd.Timestamp('2026-04-01 09:30') + pd.to_timedelta(rng.choice([0, 20, 100, 101, 1000, 1020, 2000], n), unit='ms'),
        qty=rng.choice([100, 137, 200], n), side=rng.choice(['B', 'S', '?'], n),
        amount_limit=rng.choice([1000., 1010., 1025., 1100., np.nan], n),
        amount_mid=rng.choice([1000., 1050., 1100.], n), q_volume_1000ms=rng.choice([.1, .101, .2, np.nan], n),
        spread_0ms=rng.choice([1., 10.], n), depth_0ms=rng.choice([1000., 10000.], n),
        volume_1000ms=rng.choice([0., 100.], n), rv_10s=np.nan, rv_60s=0., history_1000ms=1.))
    expected, actual = continuous_relations(frame), continuous_relations_compiled(frame)
    for name in expected:
        a, b = actual[name], expected[name]
        if name.endswith('changes'):
            measures = ['changed_occurrence_count', 'comparable_occurrence_count']
            b = b.groupby([col for col in b if col not in measures], as_index=False, dropna=False)[measures].sum()
        elif 'states' in name:
            keys = [col for col in b if col != 'occurrence_count']
            b = b.groupby(keys, as_index=False, dropna=False).occurrence_count.sum()
        keys = [col for col in b if col not in ('mean_relative_distance', 'mean_gap_ns',
            'min_occurrence_qty_ratio', 'max_occurrence_qty_ratio', 'min_occurrence_scale', 'max_occurrence_scale')]
        a, b = [v.sort_values(keys).reset_index(drop=True) for v in (a, b)]
        pd.testing.assert_frame_equal(a, b, check_dtype=False, check_exact=False, rtol=1e-14, atol=1e-15, obj=name)
