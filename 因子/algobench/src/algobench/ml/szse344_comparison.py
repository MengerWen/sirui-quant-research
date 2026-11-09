"""The D24 feature contract and Development-only greedy deduplication."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .contracts import ContractError, logical_hash
from .open5m_330_data import robust_scale
from .szse344_data import KEYS


def candidate_values(values, column):
    if column['type'] == 'categorical':
        vocabulary = column['categorical']
        codes = {value: index for index, value in enumerate(vocabulary['values'])
                 if value != vocabulary['missing']}
        absent = values.isna() | values.eq(vocabulary['missing'])
        unknown = set(values[~absent].unique()) - codes.keys()
        if unknown:
            raise ContractError(f'{column["variant_id"]}: observed category outside the signed dictionary: {unknown}')
        return values.where(~absent).map(codes).to_numpy(dtype=np.float64)
    result = values.to_numpy(dtype=np.float64)
    if np.isinf(result).any():
        raise ContractError(f'{column["variant_id"]}: signed value is infinite')
    if column['scope'] == 'market':
        if values.nunique(dropna=False) != 1:
            raise ContractError(f'{column["variant_id"]}: market value varies within the date')
        return result
    return robust_scale(result, threshold=6).values


def append_features(panel, sources, columns, *, industry=None):
    """Append only. Standardize new continuous values in the full frozen day."""
    if panel.date.nunique() != 1 or panel.duplicated(KEYS).any():
        raise ContractError('D24 appends to a unique signed daily cross section')
    stock = pd.MultiIndex.from_frame(panel[KEYS])
    if industry is not None:
        sector = pd.MultiIndex.from_arrays([panel.date, industry.reindex(panel.code)])
    daily = pd.Index(panel.date)
    additions = {}
    for column in columns:
        name = column['variant_id']
        index = {'stock': stock, 'market': daily, 'industry': sector if industry is not None else None}[column['scope']]
        if index is None or name in panel:
            raise ContractError(f'{name}: missing join key or duplicate feature')
        additions[name] = candidate_values(sources[name].reindex(index), column)
    return pd.concat([panel, pd.DataFrame(additions, index=panel.index)], axis=1)


def scheme_identity(name, baseline_input, columns, source_identities, dedup_hash):
    if not columns or len({r['variant_id'] for r in columns}) != len(columns):
        raise ContractError('Scheme must bind its unique added columns')
    category_indices = [344 + i for i, r in enumerate(columns) if r['type'] == 'categorical']
    data = dict(schema='szse344-d24-input-v1', scheme=name, baseline=baseline_input,
                columns=columns, sources=source_identities, dedup_sha=dedup_hash,
                categorical_indices=category_indices)
    return dict(data, input_hash=logical_hash(data))


def _moment_products(values, new):
    finite = np.isfinite(values).astype(np.float64)
    numeric = np.where(finite, values, 0.)
    squares = numeric * numeric
    f, x, xx = finite[:, new], numeric[:, new], squares[:, new]
    return (f.T @ finite, x.T @ finite, f.T @ numeric,
            xx.T @ finite, f.T @ squares, x.T @ numeric)


def _pearson_from_moments(totals):
    n, sx, sy, sxx, syy, sxy = totals
    with np.errstate(invalid='ignore', divide='ignore'):
        r = (sxy - sx*sy/n) / np.sqrt((sxx-sx*sx/n)*(syy-sy*sy/n))
    return np.where((n >= 2) & (sxx-sx*sx/np.maximum(n, 1) > 0)
                    & (syy-sy*sy/np.maximum(n, 1) > 0), r, np.nan)


def pair_evidence(blocks, candidate, representative, *, daily):
    common_days, extra_days = [], 0
    left, right, unique_candidate, unique_representative = [], [], 0, 0
    for block in blocks:
        x = block.features[:1 if daily else block.size, candidate]
        y = block.features[:1 if daily else block.size, representative]
        fx, fy = np.isfinite(x), np.isfinite(y)
        common = fx & fy
        if common.any():
            common_days.append(str(block.trade_date))
            left.append(x[common])
            right.append(y[common])
        extra = int((fx & ~fy).sum())
        extra_days += bool(extra)
        unique_candidate += extra
        unique_representative += int((fy & ~fx).sum())
    count = sum(len(x) for x in left)
    r = None
    if count > 1:
        x, y = np.concatenate(left), np.concatenate(right)
        x, y = x - x.mean(), y - y.mean()
        scale = np.linalg.norm(x)*np.linalg.norm(y)
        if scale > 0:
            r = float(np.clip((x @ y)/scale, -1., 1.))
    return dict(r=r, common=count, common_days=len(common_days),
                start=common_days[0] if common_days else None, end=common_days[-1] if common_days else None,
                candidate_only=unique_candidate, representative_only=unique_representative,
                candidate_only_days=extra_days, denominator='days' if daily else 'stock_days')


def deduplicate(blocks, base_columns, candidate_columns, order, preferred, *, block_days=12):
    """Evaluate pairs against the final retained prefix of the frozen order."""
    base_columns = list(base_columns)
    columns = base_columns + [r['variant_id'] for r in candidate_columns]
    mapping = {name: i for i, name in enumerate(columns)}
    by_name = {r['variant_id']: r for r in candidate_columns}
    numeric_names = base_columns + [name for name in order
                                    if name in by_name and by_name[name]['type'] == 'continuous']
    index = {name: i for i, name in enumerate(numeric_names)}
    numeric = [mapping[name] for name in numeric_names]
    start = len(base_columns)
    new = np.arange(start, len(numeric_names))
    totals = np.zeros((6, len(new), len(numeric_names)))
    for off in range(0, len(blocks), block_days):
        values = np.concatenate([b.features[:, numeric] for b in blocks[off:off+block_days]])
        totals += np.stack(_moment_products(values, new))
    correlations = _pearson_from_moments(totals)
    market_names = [name for name in numeric_names if by_name.get(name, {}).get('scope') == 'market']
    market = np.array([[b.features[0, mapping[name]] for name in market_names] for b in blocks])
    market_index = {name: i for i, name in enumerate(market_names)}
    market_correlations = _pearson_from_moments(_moment_products(market, np.arange(len(market_names))))

    retained, removed, exceptions = list(base_columns), [], []
    for name in order:
        if name not in by_name:
            continue
        if name not in index:
            retained.append(name)
            exceptions.append(dict(candidate=name, reason='nominal_category'))
            continue
        candidates = [ref for ref in retained if ref in index]
        priority = preferred.get(name)
        if priority in candidates:
            candidates.remove(priority)
            candidates.insert(0, priority)
        undefined = 0
        low_overlap = 0
        for ref in candidates:
            daily = name in market_index and ref in market_index
            r = (market_correlations[market_index[name], market_index[ref]] if daily else
                 correlations[index[name]-start, index[ref]])
            if not np.isfinite(r):
                undefined += 1
                continue
            if abs(r) <= .95 - 1e-8:
                continue
            evidence = pair_evidence(blocks, mapping[name], mapping[ref], daily=daily)
            if evidence['r'] is None:
                undefined += 1
                continue
            if abs(evidence['r']) <= .95:
                continue
            proof = dict(candidate=name, representative=ref, **evidence)
            if evidence['common_days'] < 60 or (not daily and evidence['common'] < 1000):
                low_overlap += 1
                exceptions.append(dict(proof, reason='high_correlation_with_insufficient_overlap'))
                continue
            extra = evidence['candidate_only']
            if (evidence['candidate_only_days'] >= 5 and extra >= (5 if daily else 100)
                    and extra / (evidence['common'] + extra) >= .05):
                exceptions.append(dict(proof, reason='complementary_coverage'))
                continue
            removed.append(dict(proof, reason='preferred_pair' if ref == priority else 'redundant'))
            break
        else:
            retained.append(name)
            if undefined or low_overlap:
                exceptions.append(dict(candidate=name, undefined_pairs=undefined,
                                       low_overlap_pairs=low_overlap, reason='comparison_coverage'))
    return dict(retained=retained[start:], removed=removed, exceptions=exceptions,
                numeric_pair_count=len(new)*start + len(new)*(len(new)-1)//2)
