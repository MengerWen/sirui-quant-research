"""Daily-equal diagnostic reductions for predictors, conditioners and controls."""
from __future__ import annotations

import warnings

import _bootstrap
import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from algobench.formal_raw_bank_evaluation import quantile_groups
from algobench.interday_count_comparison import daily_cross_sectional_ics
from evaluate_szse_model328_factors import statistics
from algobench.depth_match_run import json_safe

STAT_FIELDS = ['mean', 'se', 'nw_se', 'nw_t', 'n', 'icir', 'positive_fraction']


def compact_summary(summary):
    """Store control IC operands once; their exact daily differences are derived."""
    if 'storage_contract' in summary:
        raise ValueError('summary is already encoded')
    identities = []
    for variant in summary['variants']:
        meta = variant['metadata']
        if meta['scope'] != 'stock' or meta['role'] != 'control':
            continue
        expected = np.asarray(variant['daily_difference'], float)
        derived = np.asarray(variant['daily_residual'], float)-np.asarray(variant['daily_raw'], float)
        np.testing.assert_array_equal(derived, expected)
        del variant['daily_difference']
        identities.append(meta['variant_id'])
    summary['storage_contract'] = dict(schema='candidate-diagnostics-derived-series-v1',
        daily_difference=identities, rule='daily_residual - daily_raw',
        reader='candidate_diagnostic_statistics.restore_summary')
    return summary


def restore_summary(summary):
    """Restore the full diagnostic schema, including every daily difference."""
    contract = summary.pop('storage_contract', None)
    if contract is None:
        return summary
    if (contract['schema'] != 'candidate-diagnostics-derived-series-v1'
            or contract['rule'] != 'daily_residual - daily_raw'):
        raise ValueError('unknown summary storage contract')
    variants = {v['metadata']['variant_id']: v for v in summary['variants']}
    for identity in contract['daily_difference']:
        variant = variants[identity]
        if (variant['metadata']['scope'] != 'stock' or variant['metadata']['role'] != 'control'
                or 'daily_difference' in variant):
            raise ValueError('derived summary identity differs')
        difference = np.asarray(variant['daily_residual'], float)-np.asarray(variant['daily_raw'], float)
        variant['daily_difference'] = json_safe(difference.tolist())
    return summary


def stats(values):
    return dict(zip(STAT_FIELDS, statistics(values)))


def correlations(x, y):
    """Use the shared IC consumer for all signal/label combinations at once."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    if x.ndim == 1:
        x = x[:, None]
    if y.ndim == 1:
        y = y[:, None]
    result = np.full((x.shape[1], y.shape[1], 2), np.nan)
    if len(x) < 30:
        return result
    keys = pd.DataFrame({'date': ['2000-01-01'] * len(x), 'code': np.arange(len(x)).astype(str)})
    cols, labels = [f'x{i}' for i in range(x.shape[1])], [f'y{i}' for i in range(y.shape[1])]
    panel = pd.concat([keys, pd.DataFrame(x, columns=cols)], axis=1)
    target = pd.concat([keys, pd.DataFrame(y, columns=labels)], axis=1)
    metadata = pd.DataFrame([dict(formal_column=c, record_id=c, short_alias=c, aggregation='count') for c in cols])
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        rows = daily_cross_sectional_ics(panel, target, metadata, min_names=30, label_columns=labels)
    return rows[['pearson_ic', 'rank_ic']].to_numpy(float).reshape(result.shape)


def finite_spearman(x, y):
    x, y = np.asarray(x, float), np.asarray(y, float)
    pair = np.isfinite(x) & np.isfinite(y)
    if pair.sum() < 2 or np.ptp(x[pair]) == 0 or np.ptp(y[pair]) == 0:
        return np.nan, int(pair.sum())
    return float(spearmanr(x[pair], y[pair]).statistic), int(pair.sum())


def group_ids(values, count=10, *, categorical=False):
    values = np.asarray(values)
    if categorical:
        normalized = pd.Series(values).astype('string').fillna('缺失')
        labels = sorted(normalized.unique().tolist())
        ids = pd.Categorical(normalized, categories=labels).codes
    else:
        values = values.astype(float)
        finite = np.isfinite(values)
        ids = np.full(len(values), count, int)
        if finite.any():
            ids[finite] = quantile_groups(values[finite], count)
        labels = [f'G{i+1}' for i in range(count)] + ['缺失']
    counts = np.bincount(ids, minlength=len(labels))
    assert counts.sum() == len(values)
    return ids, labels, counts


def conditioner_day(values, signals, returns):
    values = np.asarray(values, float)
    finite = np.isfinite(values)
    ids, _, counts = group_ids(values[finite], 5)
    groups = np.full((5, signals.shape[1], returns.shape[1]), np.nan)
    for g in range(5):
        selected = ids == g
        groups[g] = correlations(signals[finite][selected], returns[finite][selected])[:, :, 1]
    assert counts.sum() == finite.sum()
    return dict(groups=groups, counts=counts[:5], finite=int(finite.sum()))


def residual_ic(values, signals, returns, *, categorical=False):
    """Grouping and demeaning are recomputed on each signal/return paired mask."""
    shape = (signals.shape[1], returns.shape[1])
    raw, residual = np.full(shape, np.nan), np.full(shape, np.nan)
    group_counts = {}
    for j in range(shape[0]):
        for h in range(shape[1]):
            pair = np.isfinite(signals[:, j]) & np.isfinite(returns[:, h])
            if not pair.any():
                group_counts[f'{j}:{h}'] = dict(labels=[], counts=[], paired=0)
                continue
            ids, labels, counts = group_ids(np.asarray(values)[pair], 10, categorical=categorical)
            x, y = signals[pair, j], returns[pair, h]
            means = np.divide(np.bincount(ids, weights=x, minlength=len(counts)), counts,
                              out=np.zeros(len(counts)), where=counts > 0)
            r = x - means[ids]
            result = correlations(np.column_stack([x, r]), y)[:, 0, 1]
            raw[j, h], residual[j, h] = result
            assert int(counts.sum()) == int(pair.sum())
            group_counts[f'{j}:{h}'] = dict(labels=labels, counts=counts.tolist(), paired=int(pair.sum()))
    return dict(raw=raw, residual=residual, counts=group_counts)


def control_day(values, signals, returns, *, categorical=False):
    result = residual_ic(values, signals, returns, categorical=categorical)
    if categorical:
        ids, labels, counts = group_ids(values, categorical=True)
        result['categories'] = {label: [float(np.mean(x[np.isfinite(x)])) if np.isfinite(x).any() else np.nan
                                      for x in signals[ids == g].T] for g, label in enumerate(labels)}
        result['category_counts'] = dict(zip(labels, counts.tolist()))
    else:
        result['exposure'] = correlations(np.asarray(values, float), signals)[0, :, 1]
    return result


def signal_signs(raw_daily):
    finite = np.isfinite(raw_daily)
    count = finite.sum(axis=0)
    means = np.divide(np.nansum(raw_daily, axis=0), count, out=np.full(count.shape, np.nan), where=count > 0)
    return np.sign(means)


def welch_difference(low, high):
    low, high = np.asarray(low, float), np.asarray(high, float)
    low, high = low[np.isfinite(low)], high[np.isfinite(high)]
    difference = high.mean() - low.mean() if len(low) and len(high) else np.nan
    se = np.sqrt(low.var(ddof=1)/len(low) + high.var(ddof=1)/len(high)) if min(len(low), len(high)) > 1 else np.nan
    return dict(difference=difference, se=se, welch_t=difference/se if se > 0 else np.nan,
                n_low=len(low), n_high=len(high))


def market_summary(values, strength, mean_returns, *, fixed_groups=None):
    values = np.asarray(values, float)
    finite = np.isfinite(values)
    ids = np.full(len(values), -1) if fixed_groups is None else np.asarray(fixed_groups, int)
    if fixed_groups is None and finite.any():
        ids[finite] = quantile_groups(values[finite], 3)
    groups = [[stats(strength[ids == g, j, h]) for h in range(strength.shape[2])]
              for g in range(3) for j in range(strength.shape[1])]
    differences, correlations_out = [], []
    for j in range(strength.shape[1]):
        differences.append([welch_difference(strength[ids == 0, j, h], strength[ids == 2, j, h])
                            for h in range(strength.shape[2])])
        correlations_out.append([dict(zip(['spearman', 'n'], finite_spearman(values, strength[:, j, h])))
                                 for h in range(strength.shape[2])])
    return dict(groups=np.array(groups, dtype=object).reshape(3, strength.shape[1], strength.shape[2]).tolist(),
                differences=differences, correlations=correlations_out, daily_groups=ids,
                counts=[int(np.sum(ids == g)) for g in range(3)], missing_days=int((~finite).sum()),
                unique_values=int(len(np.unique(values[finite]))),
                return_correlation=[dict(zip(['spearman', 'n'], finite_spearman(values, mean_returns[:, h])))
                                    for h in range(mean_returns.shape[1])])


def direction_comparison(value, direction):
    if direction['target'] == 'none':
        return 'not_applicable'
    expected = direction['sign']
    if expected in ('unknown', 'nonmonotonic'):
        return 'shape_only'
    if not np.isfinite(value) or value == 0:
        return 'undefined'
    return 'same' if np.sign(value) == (1 if expected == 'positive' else -1) else 'opposite'


def independent_check(values, signals, returns, *, role, categorical=False):
    """Independent scipy correlations and explicit dummy OLS; no shared IC consumer."""
    if role == 'conditioner':
        actual = conditioner_day(values, signals[:, :1], returns[:, :1])
        finite = np.isfinite(values)
        ranks = pd.Series(np.asarray(values)[finite]).rank(method='average', pct=True).to_numpy()
        ids = np.minimum(4, np.ceil(5*ranks).astype(int)-1)
        for g in range(5):
            x, y = signals[finite, 0][ids == g], returns[finite, 0][ids == g]
            pair = np.isfinite(x) & np.isfinite(y)
            expected = spearmanr(x[pair], y[pair]).statistic if pair.sum() >= 30 and np.ptp(x[pair]) and np.ptp(y[pair]) else np.nan
            np.testing.assert_allclose(actual['groups'][g, 0, 0], expected, atol=1e-10, rtol=0, equal_nan=True)
        return dict(passed=True, groups=5, finite=int(finite.sum()))
    actual = residual_ic(values, signals[:, :1], returns[:, :1], categorical=categorical)
    pair = np.isfinite(signals[:, 0]) & np.isfinite(returns[:, 0])
    x, y = signals[pair, 0], returns[pair, 0]
    selected = np.asarray(values)[pair]
    if categorical:
        categories = pd.Series(selected).astype('string').fillna('缺失')
    else:
        good = np.isfinite(selected.astype(float))
        categories = np.full(len(x), 10)
        ranks = pd.Series(selected.astype(float)[good]).rank(method='average', pct=True).to_numpy()
        categories[good] = np.minimum(9, np.ceil(10*ranks).astype(int)-1)
    design = pd.get_dummies(categories, dtype=float).to_numpy()
    residual = x - design @ np.linalg.lstsq(design, x, rcond=None)[0]
    expected = [spearmanr(a, y).statistic if len(x) >= 30 and np.ptp(a) > 1e-14 and np.ptp(y) else np.nan for a in (x, residual)]
    np.testing.assert_allclose([actual['raw'][0, 0], actual['residual'][0, 0]], expected, atol=1e-10, rtol=0, equal_nan=True)
    return dict(passed=True, paired=len(x), dummy_columns=design.shape[1])
