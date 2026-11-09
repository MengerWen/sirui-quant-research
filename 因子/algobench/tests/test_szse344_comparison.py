from datetime import date, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd

from algobench.ml.szse344_comparison import append_features, deduplicate, scheme_identity


def test_append_keeps_base_bits_and_native_category_missing():
    day = '2024-01-02'
    panel = pd.DataFrame(dict(date=[day] * 3, code=['000001', '000002', '000003'],
                              base=[-0., 1., np.nan]))
    index = pd.MultiIndex.from_frame(panel[['date', 'code']])
    columns = [
        dict(variant_id='market', type='continuous', scope='market'),
        dict(variant_id='category', type='categorical', scope='stock',
             categorical=dict(values=['a', 'b', 'unknown', 'missing'], missing='missing')),
        dict(variant_id='industry', type='continuous', scope='industry'),
    ]
    sources = dict(market=pd.Series([125.], index=[day]),
                   category=pd.Series(['b', 'unknown', 'missing'], index=index),
                   industry=pd.Series([3., 12.], index=pd.MultiIndex.from_tuples([(day, 'x'), (day, 'y')])))
    out = append_features(panel, sources, columns, industry=pd.Series(['x', 'x', 'y'], index=panel.code))
    np.testing.assert_array_equal(out.base.to_numpy().view(np.uint64), panel.base.to_numpy().view(np.uint64))
    np.testing.assert_array_equal(out.market, [125., 125., 125.])
    np.testing.assert_array_equal(out.category, [1., 2., np.nan])
    assert out.industry[0] == out.industry[1] < out.industry[2]
    first = scheme_identity('G1', 'base', columns, {}, 'dedup')
    second = scheme_identity('joint', 'base', columns, {}, 'dedup')
    assert first['categorical_indices'] == [345]
    assert first['input_hash'] != second['input_hash']


def test_dedup_is_not_transitive_and_market_count_is_days():
    rng = np.random.default_rng(17)
    vectors = rng.standard_normal((120, 3))
    a, z, baseline = vectors.T
    b = a + .25*z
    c = a + .5*z
    blocks = [
        SimpleNamespace(features=np.tile([x, y, mid, last], (30, 1)), size=30,
                        trade_date=date(2024, 1, 1) + timedelta(days=i))
        for i, (x, y, mid, last) in enumerate(zip(baseline, a, b, c, strict=True))
    ]
    rows = [dict(variant_id=k, scope='market', type='continuous') for k in ('a', 'b', 'c')]
    result = deduplicate(blocks, ['base'], rows, ('a', 'b', 'c'), {'b': 'a'})
    assert result['retained'] == ['a', 'c']
    drop, = result['removed']
    assert (drop['candidate'], drop['representative'], drop['common'], drop['denominator']) == ('b', 'a', 120, 'days')
