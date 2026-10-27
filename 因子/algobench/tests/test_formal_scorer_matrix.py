import numpy as np
import pandas as pd
import pytest

from algobench.formal_aggregation import AggregationContext
from algobench.formal_engine import _validated_scores
from algobench.formal_scoring_workspace import ScorerMatrix


def context():
    from test_formal_aggregation import _known_answer_lifecycle
    lifecycle = _known_answer_lifecycle()
    lifecycle['order_id'] = np.asarray([2**60+3, 2**60+1, 2**60+4, 2**60+2], dtype=np.int64)
    return AggregationContext.from_lifecycle(lifecycle, price_tick_scale=1.)


@pytest.mark.parametrize('dtype', ['float64', 'Float64', 'object'])
def test_one_stock_matrix_preserves_all_member_values_masks_counts_and_order(dtype, monkeypatch):
    ctx = context()
    scores, horizons = {}, {}
    for column in range(69):
        positions = np.roll(np.arange(4), column % 4)[:1+column % 4]
        values = np.asarray([np.nextafter(0., 1.), -0., np.nan, .75])[positions]
        if dtype == 'object':
            values = [str(value) if np.isfinite(value) else value for value in values]
        scores[str(column)] = pd.Series(values, index=ctx.order_id[positions], dtype=dtype)
        horizons[str(column)] = np.asarray([True, column % 2 == 0, True, False])
    expected = {}
    for name, series in scores.items():
        raw = ctx.aligned_scores(_validated_scores(series))
        observed = ctx.lifecycle_quality_mask & horizons[name] & np.isfinite(raw)
        expected[name] = (raw, np.where(observed, raw, 0.), observed,
            int(pd.isna(raw).sum()), int((ctx.lifecycle_quality_mask & ~horizons[name]).sum()))
    calls = []
    original = pd.Index.get_indexer

    def lookup(self, *args, **kwargs):
        calls.append(len(args[0]))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(pd.Index, 'get_indexer', lookup)
    matrix = ScorerMatrix.from_outputs(ctx.order_id, scores, horizons, ctx.lifecycle_quality_mask)
    assert len(calls) == 1
    assert matrix.names == tuple(scores) and len(matrix) == 69
    np.testing.assert_array_equal(matrix.order_ids, ctx.order_id)
    for column, name in enumerate(scores):
        raw, contribution, observed, missing, censored = expected[name]
        np.testing.assert_array_equal(matrix.raw_scores[:, column].view(np.uint64), raw.view(np.uint64))
        np.testing.assert_array_equal(matrix[name].view(np.uint64), contribution.view(np.uint64))
        np.testing.assert_array_equal(matrix.available[:, column], observed)
        assert matrix.score_na_counts[column] == missing
        assert matrix.right_censored_counts[column] == censored
    for value in (matrix.order_ids, matrix.raw_scores, matrix.contributions, matrix.available,
                  matrix.score_na_counts, matrix.right_censored_counts):
        assert not value.flags.writeable


def test_matrix_owns_buffers_and_is_independent_of_member_and_source_order():
    ctx = context()
    scores = dict(a=pd.Series([.25, -.0, .5, 1.], index=ctx.order_id),
                  b=pd.Series([.2, .4], index=ctx.order_id[[2, 0]]))
    horizons = {name: np.ones(4, dtype=bool) for name in scores}
    first = ScorerMatrix.from_outputs(ctx.order_id, scores, horizons, ctx.lifecycle_quality_mask)
    changed_order = {name: scores[name].iloc[::-1] for name in reversed(scores)}
    second = ScorerMatrix.from_outputs(ctx.order_id, changed_order, horizons, ctx.lifecycle_quality_mask)
    for name in scores:
        np.testing.assert_array_equal(first[name].view(np.uint64), second[name].view(np.uint64))
    before = first.raw_scores.copy()
    scores['a'].iloc[0] = .75
    np.testing.assert_array_equal(first.raw_scores.view(np.uint64), before.view(np.uint64))


@pytest.mark.parametrize('fault', ['unknown', 'duplicate', 'coerced_duplicate', 'range', 'mask', 'coverage'])
def test_matrix_rejects_undefined_order_axes_and_invalid_scores(fault):
    ids = np.arange(1, 5, dtype=np.int64)
    scores, horizons = dict(a=pd.Series([.2, .4], index=[1, 2])), dict(a=np.ones(4, dtype=bool))
    error = ValueError
    if fault == 'unknown':
        scores['a'].index = [1, 5]
        error = KeyError
    elif fault == 'duplicate':
        scores['a'].index = [1, 1]
    elif fault == 'coerced_duplicate':
        scores['a'].index = [1.1, 1.2]
    elif fault == 'range':
        scores['a'].iloc[0] = 1.0001
    elif fault == 'mask':
        horizons['a'] = np.ones(3, dtype=bool)
    else:
        horizons = {}
    with pytest.raises(error):
        ScorerMatrix.from_outputs(ids, scores, horizons, np.ones(4, dtype=bool))


def test_matrix_preserves_nan_payloads_and_empty_axes():
    nan = np.asarray([0x7ff8000000000017], dtype=np.uint64).view(np.float64)[0]
    scores = dict(a=pd.Series([nan, -0.], index=[7, 9]))
    matrix = ScorerMatrix.from_outputs([7, 9], scores, dict(a=[True, True]), [True, True])
    np.testing.assert_array_equal(matrix.raw_scores[:, 0].view(np.uint64), np.asarray([nan, -0.]).view(np.uint64))
    empty = ScorerMatrix.from_outputs([], dict(a=pd.Series([], dtype=float)), dict(a=[]), [])
    assert empty.raw_scores.shape == (0, 1) and empty.score_na_counts.tolist() == [0]


def test_matrix_preserves_reference_infinite_score_alignment_policy():
    ctx = context()
    full = pd.Series([np.inf, .5, .25, 0.], index=ctx.order_id, name='score')
    matrix = ScorerMatrix.from_outputs(ctx.order_id, dict(a=full), dict(a=np.ones(4, dtype=bool)),
        ctx.lifecycle_quality_mask)
    reference = ctx.aligned_scores(_validated_scores(full))
    np.testing.assert_array_equal(matrix.raw_scores[:, 0], reference)
    assert not matrix.available[0, 0] and matrix['a'][0] == 0.
    for partial in (full.iloc[:2], full.iloc[::-1]):
        with pytest.raises(ValueError, match='inside'):
            ctx.aligned_scores(_validated_scores(partial))
        with pytest.raises(ValueError, match='inside'):
            ScorerMatrix.from_outputs(ctx.order_id, dict(a=partial), dict(a=np.ones(4, dtype=bool)),
                ctx.lifecycle_quality_mask)
