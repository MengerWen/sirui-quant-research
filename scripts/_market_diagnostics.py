"""Market-independent collinearity and signed ensemble SHAP reductions."""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict

import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import linkage, fcluster
from scipy.spatial.distance import squareform

from algobench.formal_style_evaluation import _uniform_rank, _standardise
from algobench.ml.contracts import ContractError


def column_groups(columns, *, market):
    if market not in ('XSHE', 'XSHG') or len(set(columns)) != len(columns):
        raise ContractError('Market or unique feature columns differ')
    rows = []
    for index, column in enumerate(columns):
        if column.startswith('old__'):
            category, pattern = 'algorithm', r'old__(f\d+)'
        elif column.startswith(('cancel_buy__', 'cancel_sell__')):
            category, pattern = 'cancel_phase', r'cancel_(?:buy|sell)__(cph\d+)'
        elif column.startswith('depth__'):
            category, pattern = 'depth_match', r'depth__(dm\d+)'
        else:
            raise ContractError('Unregistered feature prefix: ' + column)
        match = re.match(pattern, column)
        if match is None:
            raise ContractError('Feature has no base-factor token: ' + column)
        rows.append(dict(index=index, column=column, category=category,
                         base=category + ':' + match[1]))
    return dict(market=market, columns=list(columns), rows=rows,
        rules=dict(category='old__/cancel_buy__ or cancel_sell__/depth__ prefix',
                   base='fNN / cphNN / dmNN token; all sides and variants share one base'))


def spearman_matrix(values):
    """Pairwise-complete ranks; undefined constant pairs retain NaN."""
    values = np.asarray(values, dtype=np.float64)
    if np.isfinite(values).all():
        ranked, valid = _standardise(_uniform_rank(values))
        correlation = ranked.T @ ranked / len(values)
        correlation[~(valid[:, None] & valid[None, :])] = np.nan
    else:
        correlation = pd.DataFrame(np.where(np.isfinite(values), values, np.nan)).corr(
            method='spearman', min_periods=3).to_numpy()
    return np.clip(correlation, -1., 1.)


def rank_ic(features, returns):
    valid = np.isfinite(returns)
    x, y = np.asarray(features)[valid], np.asarray(returns)[valid]
    result = np.full(x.shape[1], np.nan)
    complete = np.isfinite(x).all(axis=0)
    if len(y) >= 3 and complete.any():
        zx, ok = _standardise(_uniform_rank(x[:, complete]))
        zy, target_ok = _standardise(_uniform_rank(y[:, None]))
        result[complete] = np.where(ok & target_ok[0], zx.T @ zy[:, 0]/len(y), np.nan)
    for j in np.flatnonzero(~complete):
        mask = np.isfinite(x[:, j])
        if mask.sum() >= 3:
            result[j] = spearman_matrix(np.column_stack((x[mask, j], y[mask])))[0, 1]
    return result


def spectral_summary(matrix):
    matrix = np.asarray(matrix, dtype=float)
    if matrix.ndim != 2 or matrix.shape[0] != matrix.shape[1] or not np.isfinite(matrix).all():
        raise ContractError('Spectrum requires a finite square matrix')
    raw = np.linalg.eigvalsh((matrix + matrix.T)/2)[::-1]
    values = np.maximum(raw, 0.)
    total = values.sum()
    if total <= 0:
        raise ContractError('No positive variance for spectrum')
    shares = values/total
    positive = shares[shares > 0]
    return dict(columns=len(raw), pc1_share=float(shares[0]),
        components_80=int(np.searchsorted(np.cumsum(shares), .8)+1),
        components_90=int(np.searchsorted(np.cumsum(shares), .9)+1),
        participation_rank=float(1./np.square(shares).sum()),
        entropy_rank=float(np.exp(-np.sum(positive*np.log(positive)))),
        minimum_eigenvalue=float(raw[-1]), negative_eigenvalue_count=int((raw < -1e-10).sum()),
        negative_eigenvalue_mass=float(-raw[raw < 0].sum()), eigenvalues=raw.tolist(),
        convention='negative eigenvalues clipped to zero only for variance shares; raw eigenvalues retained')


def freeze_clusters(groups, correlation, *, thresholds=(.9, .8, .7)):
    correlation = np.asarray(correlation, float)
    distance = np.clip(1.-np.abs(correlation), 0., 1.)
    np.fill_diagonal(distance, 0.)
    tree = linkage(squareform((distance + distance.T)/2, checks=True), method='average')
    frozen = dict(groups, rows=[dict(r) for r in groups['rows']])
    summaries = {}
    for threshold in thresholds:
        labels = fcluster(tree, t=1.-threshold, criterion='distance')
        members = defaultdict(list)
        for index, label in enumerate(labels):
            members[int(label)].append(index)
        ordered = sorted(members.values(), key=lambda x: min(x))
        key = 'rho_' + str(threshold)
        clusters = []
        for number, indices in enumerate(ordered, 1):
            name = f'{key}:{number:03d}'
            for index in indices:
                frozen['rows'][index][key] = name
            categories = sorted({frozen['rows'][i]['category'] for i in indices})
            clusters.append(dict(id=name, size=len(indices), indices=indices,
                columns=[frozen['columns'][i] for i in indices], categories=categories))
        largest = max(c['size'] for c in clusters)
        summaries[key] = dict(count=len(clusters), maximum_size=largest,
            largest_clusters=[c for c in clusters if c['size'] == largest],
            cross_category=[c for c in clusters if len(c['categories']) > 1], clusters=clusters)
    return frozen, summaries, tree


def group_indices(groups):
    systems = {}
    for field in ('category', 'base', 'rho_0.9', 'rho_0.8', 'rho_0.7'):
        mapping = defaultdict(list)
        for row in groups['rows']:
            mapping[row[field]].append(row['index'])
        systems[field] = dict(sorted(mapping.items()))
    return systems


def sampling_indices(day, codes, count, *, seed=20260918, market):
    if count is None or count >= len(codes):
        return np.arange(len(codes))
    if count < 1 or len(set(map(str, codes))) != len(codes):
        raise ContractError('Sampling needs a positive count and unique stock keys')
    keys = [(hashlib.sha256(f'{seed}|{market}|{day}|{code}'.encode()).digest(), str(code), i)
            for i, code in enumerate(codes)]
    return np.asarray(sorted(i for _, _, i in sorted(keys)[:count]), dtype=np.int64)


def bitwise_float32(reference, observed):
    reference, observed = np.asarray(reference), np.asarray(observed)
    if reference.dtype != np.float32 or reference.shape != observed.shape:
        raise ContractError('OOF dtype or coverage differs')
    observed = observed.astype(np.float32)
    if not np.isfinite(reference).all() or not np.isfinite(observed).all():
        raise ContractError('OOF contains nonfinite predictions')
    mismatch = np.flatnonzero(reference.view(np.uint32) != observed.view(np.uint32))
    if len(mismatch):
        raise ContractError(f'OOF float32 bit mismatch: {len(mismatch)} rows, first={mismatch[:10].tolist()}')
    return dict(rows=len(reference), mismatch_rows=0,
                prediction_bits_sha256=hashlib.sha256(reference.tobytes()).hexdigest())


def signed_reduction(ensemble_shap, systems):
    values = np.asarray(ensemble_shap, dtype=np.float64)
    if not np.isfinite(values).all() or not len(values):
        raise ContractError('SHAP reduction needs finite rows')
    grouped = {}
    for system, mapping in systems.items():
        grouped[system] = np.array([np.abs(values[:, indices].sum(axis=1)).sum()
                                   for indices in mapping.values()])
    return np.abs(values).mean(axis=0), grouped


def share_summary(totals, mapping):
    totals = np.asarray(totals, float)
    shares = totals/totals.sum() if totals.sum() > 0 else np.zeros_like(totals)
    positive = shares[shares > 0]
    return dict(participation_groups=float(1./np.square(shares).sum()) if len(positive) else None,
        entropy_groups=float(np.exp(-np.sum(positive*np.log(positive)))) if len(positive) else None,
        groups=sorted([dict(id=name, share=float(share), absolute_sum=float(value), indices=indices)
            for (name, indices), share, value in zip(mapping.items(), shares, totals, strict=True)],
            key=lambda x: (-x['share'], x['id'])))


def choose_sample(projected_seconds, train_seconds, *, full_rows, dates, minimum_daily):
    """Reserve 30 minutes for output, final reductions and the uncertainty of scaling."""
    if projected_seconds <= 3*3600:
        return None
    available = max(1., 3*3600-train_seconds-1800.)
    ratio = min(.5, available/max(1., projected_seconds-train_seconds))
    return max(1, min(minimum_daily, int(full_rows/dates*ratio)))
