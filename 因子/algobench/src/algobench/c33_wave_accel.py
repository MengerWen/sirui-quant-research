"""Columnar waves and native prior-only stock-pair ratio statistics."""
from __future__ import annotations

import numpy as np
import pandas as pd
from numba import njit
from .c33_stream_metrics import timed_blocks
from .c33_contract import C33Config, wave_membership


def full_market_wave_layout(times, stocks, sides, qty, amounts, stock_count, second_units):
    shape = (stock_count, 2, 300)
    counts = np.zeros(shape, dtype=np.int64)
    quantities = np.zeros(shape, dtype=np.int64)
    valid = sides != 0
    index = (stocks[valid], (sides[valid] == -1).astype(np.int64), times[valid] // second_units)
    np.add.at(counts, index, 1)
    np.add.at(quantities, index, qty[valid])
    scales = np.full((*shape, 3), np.nan)
    scales[..., 0] = np.where(counts > 0, quantities, np.nan)
    for coordinate in range(2):
        values = amounts[valid, coordinate]
        finite = np.isfinite(values) & (values > 0)
        total, good = np.zeros(shape), np.zeros(shape, dtype=np.int64)
        np.add.at(total, index, np.where(finite, values, 0.))
        np.add.at(good, index, finite.astype(np.int64))
        scales[..., coordinate + 1] = np.where((counts > 0) & (good == counts), total, np.nan)
    return counts, quantities, scales


@njit(cache=True, nogil=True)
def wave_relation_block(scales, stock_a, stock_b, logarithms=False):
    counts = np.zeros((len(stock_a), 4, 3, 2), dtype=np.int64)
    stats = np.full((len(stock_a), 4, 3, 4), np.nan)
    eligible = np.zeros((len(stock_a), 4, 3), dtype=np.bool_)
    directions = ((0, 0), (1, 1), (0, 1), (1, 0))
    for pair in range(len(stock_a)):
        for d in range(4):
            sa, sb = directions[d]
            for coordinate in range(3):
                n, mask, previous_wave = 0, 0, -1
                mean, m2, change, gaps, previous = 0., 0., 0., 0., 0.
                any_a, any_b = False, False
                for wave in range(300):
                    a = scales[stock_a[pair], sa, wave, coordinate]
                    b = scales[stock_b[pair], sb, wave, coordinate]
                    good_a = np.isfinite(a) and (logarithms or a > 0)
                    good_b = np.isfinite(b) and (logarithms or b > 0)
                    any_a = any_a or good_a
                    any_b = any_b or good_b
                    if not (good_a and good_b):
                        continue
                    value = a - b if logarithms else np.log(a) - np.log(b)
                    n += 1
                    difference = value - mean
                    mean += difference / n
                    m2 += difference * (value - mean)
                    mask |= 1 << (wave // 60)
                    if previous_wave >= 0:
                        change += abs(value - previous)
                        gaps += wave - previous_wave
                    previous, previous_wave = value, wave
                eligible[pair, d, coordinate] = any_a and any_b
                counts[pair, d, coordinate, 0] = n
                for minute in range(5):
                    counts[pair, d, coordinate, 1] += (mask >> minute) & 1
                if n:
                    stats[pair, d, coordinate, 0] = mean
                if n >= 2:
                    stats[pair, d, coordinate, 1] = np.sqrt(max(0., m2 / n))
                    stats[pair, d, coordinate, 2] = change / (n - 1)
                    stats[pair, d, coordinate, 3] = gaps / (n - 1)
    return counts, stats, eligible


@njit(cache=True, nogil=True)
def _wave_stream(waves, stocks, sides, scales, partial, bins, stock_order, stock_starts,
                 partition, partitions, states):
    for stock_a in range(partition, len(stock_starts) - 1, partitions):
        relations = dict()
        seq_a = stock_order[stock_starts[stock_a]:stock_starts[stock_a + 1]]
        for stock_b in range(stock_a + 1, len(stock_starts) - 1):
            seq_b = stock_order[stock_starts[stock_b]:stock_starts[stock_b + 1]]
            ai, bi = 0, 0
            while ai < len(seq_a) and bi < len(seq_b):
                wa, wb = waves[seq_a[ai]], waves[seq_b[bi]]
                if wa < wb:
                    ai += 1
                    continue
                if wb < wa:
                    bi += 1
                    continue
                ae, be = ai + 1, bi + 1
                while ae < len(seq_a) and waves[seq_a[ae]] == wa:
                    ae += 1
                while be < len(seq_b) and waves[seq_b[be]] == wb:
                    be += 1
                for ap in range(ai, ae):
                    a = seq_a[ap]
                    for bp in range(bi, be):
                        b = seq_b[bp]
                        i = b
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
                ai, bi = ae, be
        yield _pack_waves(relations)


@njit(cache=True, nogil=True)
def _pack_waves(relations):
    keys = np.empty((len(relations), 4), dtype=np.int64)
    values = np.empty((len(relations), 3, 11), dtype=np.float64)
    for row, item in enumerate(relations.items()):
        key, value = item
        for col in range(4):
            keys[row, col] = key[col]
        values[row] = value
    return keys, values


def wave_relations_compiled(frame, config=None, progress=None, table_sink=None, workers=1, prepared=None):
    from concurrent.futures import ThreadPoolExecutor
    from .c33_table_sink import frame_from_columns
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
    if prepared is not None:
        data['code'] = pd.Categorical.from_codes(prepared.stocks[valid.to_numpy()], prepared.stock_labels)
    elapsed = frame.loc[valid, 'ts'].to_numpy(dtype='datetime64[ns]').astype(np.int64) - start
    sets, states_out, aggregate_parts, relation_parts = [], [], [], []
    for delta in config.time_tolerances_ms:
        for offset in (0., delta / 2):
            data['wave'] = wave_membership(elapsed, delta, offset)
            grouped = data.groupby(['wave', 'code', 'side'], sort=True, as_index=False, observed=True).agg(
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
            if prepared is None:
                stock_names, stocks = np.unique(grouped.code.astype(str).to_numpy(), return_inverse=True)
            else:
                stock_names, stocks = prepared.stock_labels, grouped.code.cat.codes.to_numpy(np.int64)
            sides = np.where(grouped.side.eq('B'), 1, -1).astype(np.int64)
            names = ('spread', 'depth', 'volume', 'rv10', 'rv60')
            _, bin_names, bins = _state_bins(grouped.rename(columns=dict(zip(names,
                ('spread_0ms', 'depth_0ms', 'volume_1000ms', 'rv_10s', 'rv_60s')))))
            def consume(keys, values):
                for scale, name in enumerate(('qty_sum', 'amount_limit', 'amount_mid')):
                    v = values[:, scale]
                    prior = np.maximum(0, v[:, 1] - 1).astype(np.int64)
                    direction = np.where(keys[:, 2] == keys[:, 3], np.where(keys[:, 2] == 1, 'BB', 'SS'), 'BS')
                    def mean(total, n):
                        return np.divide(total, n, out=np.full(len(total), np.nan), where=n > 0)
                    relation = frame_from_columns(dict(date=day, time_tolerance_ms=delta, grid_offset_ms=offset,
                        wave=v[:, 5].astype(np.int64), partial_wave=v[:, 7] > 0,
                        stock_a=stock_names[keys[:, 0]], stock_b=stock_names[keys[:, 1]], side_relation=direction,
                        side_a=np.where(keys[:, 2] == 1, 'B', 'S'), side_b=np.where(keys[:, 3] == 1, 'B', 'S'),
                        scale_definition=name, ratio=mean(v[:, 2], v[:, 1]), prior_count=prior,
                        prior_mean_ratio=mean(v[:, 3], prior), relative_change_from_prior=mean(v[:, 4], prior),
                        last_wave=v[:, 6].astype(np.int64), observation_count=v[:, 0].astype(np.int64),
                        valid_ratio_count=v[:, 1].astype(np.int64), partial_wave_count=v[:, 7].astype(np.int64),
                        minimum_ratio=np.where(v[:, 1] > 0, v[:, 9], np.nan),
                        maximum_ratio=np.where(v[:, 1] > 0, v[:, 10], np.nan)), len(keys),
                        categorical=table_sink is not None)[schemas['repeated_scale_ratios'].columns]
                    if table_sink is None:
                        relation_parts.append(relation)
                    else:
                        table_sink('repeated_scale_ratios', relation)
                    del relation
            stock_order = np.argsort(stocks, kind='stable')
            stock_starts = np.searchsorted(stocks[stock_order], np.arange(len(stock_names) + 1))
            scales = grouped[['qty_sum', 'amount_limit', 'amount_mid']].to_numpy(float)
            workers = max(1, min(int(workers), len(stock_names)))
            def reduce_partition(partition):
                local_states = np.zeros((3, bins.shape[1], len(bin_names), len(bin_names)), dtype=np.int64)
                stream = _wave_stream(waves, stocks, sides, scales, partial, bins,
                        stock_order, stock_starts, partition, workers, local_states)
                for keys, values in timed_blocks(stream, table_sink, f'W.{delta}.{offset}'):
                    consume(keys, values)
                return local_states
            state_counts = np.zeros((3, bins.shape[1], len(bin_names), len(bin_names)), dtype=np.int64)
            list(_wave_stream(waves[:0], stocks[:0], sides[:0], scales[:0], partial[:0], bins[:0],
                stock_order[:0], stock_starts[:0], 0, 1, state_counts))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for local_states in pool.map(reduce_partition, range(workers)):
                    state_counts += local_states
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
