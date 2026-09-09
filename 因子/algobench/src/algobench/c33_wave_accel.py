"""Columnar waves and native prior-only stock-pair ratio statistics."""
from __future__ import annotations

import numpy as np
import pandas as pd
from numba import njit
from .c33_contract import C33Config, wave_membership


@njit(cache=True, nogil=True)
def _wave_reduce(waves, stocks, sides, scales, partial, bins, bin_count):
    relations = dict()
    states = np.zeros((3, bins.shape[1], bin_count, bin_count), dtype=np.int64)
    first = 0
    for i in range(len(waves)):
        if i == 0 or waves[i] != waves[i - 1]:
            first = i
        for j in range(first, i):
            if stocks[i] == stocks[j]:
                continue
            a, b = (i, j) if stocks[i] < stocks[j] else (j, i)
            direction = 0 if sides[a] == sides[b] == 1 else 1 if sides[a] == sides[b] == -1 else 2
            for state in range(bins.shape[1]):
                states[direction, state, bins[a, state], bins[b, state]] += 1
            key = (stocks[a], stocks[b], sides[a], sides[b])
            if key not in relations:
                value = np.zeros((3, 11), dtype=np.float64)
                value[:, 5] = waves[i]
                value[:, 9] = np.inf
                value[:, 10] = -np.inf
                relations[key] = value
            value = relations[key]
            for scale in range(3):
                v = value[scale]
                v[0] += 1
                v[6] = waves[i]
                v[7] += int(partial[i])
                left, right = scales[a, scale], scales[b, scale]
                if np.isfinite(left) and np.isfinite(right) and left > 0 and right > 0:
                    ratio = left / right
                    if v[1]:
                        reference = v[2] / v[1]
                        v[3] += reference
                        v[4] += ratio / reference - 1
                    v[1] += 1
                    v[2] += ratio
                    v[9] = min(v[9], ratio)
                    v[10] = max(v[10], ratio)
    keys = np.empty((len(relations), 4), dtype=np.int64)
    values = np.empty((len(relations), 3, 11), dtype=np.float64)
    for row, item in enumerate(relations.items()):
        key, value = item
        for col in range(4):
            keys[row, col] = key[col]
        values[row] = value
    return keys, values, states


def wave_relations_compiled(frame, config=None, progress=None, table_sink=None):
    from .c33_analysis import wave_relations
    from .c33_quantity_accel import _state_bins
    config = config or C33Config()
    progress = progress or (lambda name: None)
    schemas = wave_relations(frame.iloc[:0], config)
    if frame.empty:
        return schemas
    day = str(frame.date.iloc[0])[:10]
    start = pd.Timestamp(day + ' 09:30').value
    columns = ['code', 'side', 'qty', 'amount_limit', 'amount_mid', 'spread_0ms', 'depth_0ms', 'volume_1000ms', 'rv_10s', 'rv_60s']
    valid = frame.side.isin(['B', 'S'])
    data = frame.loc[valid, columns].copy()
    elapsed = frame.loc[valid, 'ts'].to_numpy(dtype='datetime64[ns]').astype(np.int64) - start
    sets, states_out, aggregate_parts, relation_parts = [], [], [], []
    for delta in config.time_tolerances_ms:
        for offset in (0., delta / 2):
            data['wave'] = wave_membership(elapsed, delta, offset)
            grouped = data.groupby(['wave', 'code', 'side'], sort=True, as_index=False).agg(
                qty_sum=('qty', 'sum'), order_count=('qty', 'size'),
                amount_limit=('amount_limit', 'sum'), amount_limit_valid=('amount_limit', 'count'),
                amount_mid=('amount_mid', 'sum'), amount_mid_valid=('amount_mid', 'count'),
                spread=('spread_0ms', 'mean'), depth=('depth_0ms', 'mean'), volume=('volume_1000ms', 'mean'),
                rv10=('rv_10s', 'mean'), rv60=('rv_60s', 'mean'))
            for name in ('amount_limit', 'amount_mid'):
                grouped.loc[grouped[f'{name}_valid'] != grouped.order_count, name] = np.nan
            waves = grouped.wave.to_numpy(np.int64)
            partial = (waves * delta + offset < 0) | ((waves + 1) * delta + offset > 300000)
            grouped['date'], grouped['time_tolerance_ms'], grouped['grid_offset_ms'] = day, delta, offset
            grouped['partial_wave'] = partial
            aggregate = grouped.loc[:, schemas['wave_aggregates'].columns]
            if table_sink is None:
                aggregate_parts.append(aggregate)
            else:
                table_sink('wave_aggregates', aggregate)
            del aggregate
            stock_names, stocks = np.unique(grouped.code.astype(str).to_numpy(), return_inverse=True)
            sides = np.where(grouped.side.eq('B'), 1, -1).astype(np.int64)
            names = ('spread', 'depth', 'volume', 'rv10', 'rv60')
            _, bin_names, bins = _state_bins(grouped.rename(columns=dict(zip(names,
                ('spread_0ms', 'depth_0ms', 'volume_1000ms', 'rv_10s', 'rv_60s')))))
            keys, values, state_counts = _wave_reduce(waves, stocks.astype(np.int64), sides,
                grouped[['qty_sum', 'amount_limit', 'amount_mid']].to_numpy(float), partial, bins, len(bin_names))
            for scale, name in enumerate(('qty_sum', 'amount_limit', 'amount_mid')):
                v = values[:, scale]
                prior = np.maximum(0, v[:, 1] - 1).astype(np.int64)
                direction = np.where(keys[:, 2] == keys[:, 3], np.where(keys[:, 2] == 1, 'BB', 'SS'), 'BS')
                def mean(total, n):
                    return np.divide(total, n, out=np.full(len(total), np.nan), where=n > 0)
                relation = pd.DataFrame(dict(date=day, time_tolerance_ms=delta, grid_offset_ms=offset,
                    wave=v[:, 5].astype(np.int64), partial_wave=v[:, 7] > 0,
                    stock_a=stock_names[keys[:, 0]], stock_b=stock_names[keys[:, 1]], side_relation=direction,
                    side_a=np.where(keys[:, 2] == 1, 'B', 'S'), side_b=np.where(keys[:, 3] == 1, 'B', 'S'),
                    scale_definition=name, ratio=mean(v[:, 2], v[:, 1]), prior_count=prior,
                    prior_mean_ratio=mean(v[:, 3], prior), relative_change_from_prior=mean(v[:, 4], prior),
                    last_wave=v[:, 6].astype(np.int64), observation_count=v[:, 0].astype(np.int64),
                    valid_ratio_count=v[:, 1].astype(np.int64), partial_wave_count=v[:, 7].astype(np.int64),
                    minimum_ratio=np.where(v[:, 1] > 0, v[:, 9], np.nan),
                    maximum_ratio=np.where(v[:, 1] > 0, v[:, 10], np.nan)), columns=schemas['repeated_scale_ratios'].columns)
                if table_sink is None:
                    relation_parts.append(relation)
                else:
                    table_sink('repeated_scale_ratios', relation)
                del relation
            for direction, state, left, right in np.argwhere(state_counts > 0):
                states_out.append([day, delta, offset, ('BB', 'SS', 'BS')[direction], names[state],
                    bin_names[left], bin_names[right], int(state_counts[direction, state, left, right])])
            previous, prior_sets = set(), {}
            for wave, current in grouped.groupby('wave', sort=True):
                stock_set = frozenset(current.code.astype(str))
                sets.append([day, delta, offset, int(wave), bool(current.partial_wave.iloc[0]), len(stock_set),
                    prior_sets.get(stock_set, 0), len(previous & stock_set), len(previous | stock_set)])
                prior_sets[stock_set] = prior_sets.get(stock_set, 0) + 1
                previous = stock_set
            progress(f'W_{delta}ms_offset_{offset:g}_complete')
    return dict(repeated_scale_ratios=pd.concat(relation_parts, ignore_index=True) if relation_parts else schemas['repeated_scale_ratios'],
        wave_aggregates=pd.concat(aggregate_parts, ignore_index=True) if aggregate_parts else schemas['wave_aggregates'],
        wave_sets=pd.DataFrame(sets, columns=schemas['wave_sets'].columns),
        wave_state_stratification=pd.DataFrame(states_out, columns=schemas['wave_state_stratification'].columns))
