"""Native continuous-scale pair reductions with exact boundary comparisons."""
from __future__ import annotations

from math import frexp
import numpy as np
import pandas as pd
from numba import njit

from .c33_contract import C33Config, PAIR_KEYS
from .c33_stream_metrics import timed_blocks


@njit(cache=True)
def within_scale(a, b, tolerance):
    lo, hi = min(a, b), max(a, b)
    lhs, rhs = hi * 10000., lo * (10000 + tolerance)
    if abs(lhs - rhs) > max(abs(lhs), abs(rhs)) * 8 * np.finfo(np.float64).eps:
        return lhs <= rhs
    # Two base-2**32 limbs preserve the exact 53-bit significand products.
    hm, he = frexp(hi)
    lm, le = frexp(lo)
    hm, lm = np.int64(hm * 2.**53), np.int64(lm * 2.**53)
    hp = (hm & 0xffffffff) * 10000
    lp = (lm & 0xffffffff) * (10000 + tolerance)
    hh = (hm >> 32) * 10000 + (hp >> 32)
    lh = (lm >> 32) * (10000 + tolerance) + (lp >> 32)
    hp &= 0xffffffff
    lp &= 0xffffffff
    shift = he - le
    if shift > 1:
        return False
    if shift == 1:
        hh = (hh << 1) + (hp >> 31)
        hp = (hp << 1) & 0xffffffff
    return hh < lh or (hh == lh and hp <= lp)


@njit(cache=True)
def _finish(value):
    if value[3]:
        ratio, scale = value[8] / value[3], value[9] / value[3]
        value[10] = min(value[10], ratio)
        value[11] = max(value[11], ratio)
        value[12] = min(value[12], scale)
        value[13] = max(value[13], scale)


@njit(cache=True, nogil=True)
def _range_group_counts(times, sides, values, order, starts, delta, tolerance, sign, degree, prior):
    for g in range(len(starts) - 1):
        begin, end = starts[g], starts[g + 1]
        ids = order[begin:end]
        n = len(ids)
        sorted_positions = np.argsort(values[ids])
        coordinates = values[ids[sorted_positions]]
        ranks = np.empty(n, dtype=np.int64)
        for k in range(n):
            ranks[sorted_positions[k]] = k
        bounds = np.empty((n, 2), dtype=np.int64)
        for k in range(n):
            x = values[ids[k]]
            # Both monotone searches use the exact original scale predicate.
            lo, hi = 0, ranks[k]
            while lo < hi:
                mid = (lo + hi) // 2
                if within_scale(x, coordinates[mid], tolerance):
                    hi = mid
                else:
                    lo = mid + 1
            bounds[k, 0] = lo
            lo, hi = ranks[k] + 1, n
            while lo < hi:
                mid = (lo + hi) // 2
                if within_scale(x, coordinates[mid], tolerance):
                    lo = mid + 1
                else:
                    hi = mid
            bounds[k, 1] = lo
        for reverse in range(2):
            tree = np.zeros((n + 1, 2), dtype=np.int64)
            edge = n - 1 if reverse else 0
            for step in range(n):
                k = n - 1 - step if reverse else step
                i = ids[k]
                while ((edge > k and times[ids[edge]] > times[i] + delta) if reverse else
                       (edge < k and times[ids[edge]] < times[i] - delta)):
                    p, d = ranks[edge] + 1, int(sides[ids[edge]] == -1)
                    while p <= n:
                        tree[p, d] -= 1
                        p += p & -p
                    edge += -1 if reverse else 1
                for d in range(2):
                    count = 0
                    p = bounds[k, 1]
                    while p:
                        count += tree[p, d]
                        p -= p & -p
                    p = bounds[k, 0]
                    while p:
                        count -= tree[p, d]
                        p -= p & -p
                    degree[i, d] += sign * count
                    if not reverse:
                        prior[i, d] += sign * count
                p, d = ranks[k] + 1, int(sides[i] == -1)
                while p <= n:
                    tree[p, d] += 1
                    p += p & -p


def full_market_scale_counts(times, stocks, quantities, sides, values, delta, tolerance,
                             *, different_qty=False, workers=1):
    if workers > 1 and len(times) >= 1000:
        from concurrent.futures import ThreadPoolExecutor
        order = np.argsort(times, kind='stable')
        ordered_times = times[order]
        edges = np.unique(np.r_[0, np.searchsorted(ordered_times,
            ordered_times[np.linspace(0, len(order) - 1, workers + 1, dtype=int)], side='left'), len(order)])
        degree = np.zeros((len(times), 2), dtype=np.int64)
        prior = np.zeros_like(degree)
        def compute(bounds):
            start, stop = bounds
            left = np.searchsorted(ordered_times, int(ordered_times[start]) - delta, side='left')
            right = np.searchsorted(ordered_times, int(ordered_times[stop - 1]) + delta, side='right')
            ids = order[left:right]
            counts, earlier = full_market_scale_counts(times[ids], stocks[ids], quantities[ids], sides[ids],
                values[ids], delta, tolerance, different_qty=different_qty)
            core = order[start:stop]
            degree[core] = counts[start - left:stop - left]
            prior[core] = earlier[start - left:stop - left]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(compute, zip(edges[:-1], edges[1:])))
        return degree, prior
    from .c33_quantity_windows import count_group_layout
    eligible = np.isfinite(values) & (values > 0) & (sides != 0)
    keys = [np.zeros(len(times), dtype=np.int64), stocks]
    signs = [1, -1]
    if different_qty:
        _, qids = np.unique(quantities, return_inverse=True)
        stock_count = int(np.max(stocks)) + 1 if len(stocks) else 1
        keys += [qids, qids * stock_count + stocks]
        signs += [-1, 1]
    degree = np.zeros((len(times), 2), dtype=np.int64)
    prior = np.zeros_like(degree)
    for key, sign in zip(keys, signs):
        order, starts = count_group_layout(times, key, eligible)
        _range_group_counts(times, sides, values, order, starts, delta, tolerance, sign, degree, prior)
    return degree, prior


def continuous_relations_compiled(frame, config=None, progress=None, prepared=None, table_sink=None, workers=1):
    from .c33_recurrence import amount_coordinates, anchor_profile_columns, STATE_CHANGE_COLUMNS
    from concurrent.futures import ThreadPoolExecutor
    from .c33_table_sink import pack_indexed_recurrence_gaps, frame_from_columns, table_from_columns
    from .c33_recurrence import expand_gap_entries
    from .c33_continuous_stream import continuous_stock_stream, continuous_totals, continuous_scale_layout
    from .c33_analysis import continuous_relations
    from .c33_quantity_accel import _state_bins
    config = config or C33Config()
    progress = progress or (lambda name: None)
    schemas = continuous_relations(frame.iloc[:0], config)
    if frame.empty:
        return schemas
    if len(frame) >= 2**26:
        raise ValueError('exact float64 integer recurrence range exceeded')
    day = str(frame.date.iloc[0])[:10]
    if prepared is None:
        times = frame.ts.to_numpy(dtype='datetime64[ns]').astype(np.int64) - pd.Timestamp(day + ' 09:30').value
        stock_ids, stock_labels = pd.factorize(frame.code, sort=True)
        stocks = np.asarray(stock_labels.astype(str))
        qty = frame.qty.to_numpy(np.int64)
        sides = np.where(frame.side.eq('B'), 1, np.where(frame.side.eq('S'), -1, 0)).astype(np.int64)
        state_names, bin_names, bins = _state_bins(frame, include_history=True)
    else:
        times, stocks, stock_ids = prepared.times, prepared.stock_labels, prepared.stocks
        qty, sides = prepared.qty, prepared.sides
        state_names, bin_names, bins = prepared.state_names, prepared.bin_names, prepared.bins
    summaries, states_out, tstates_out, distributions, recurrences, gaps_out = [], [], [], [], [], []
    amounts, changes_out = amount_coordinates(frame) if prepared is None else prepared.amounts, []
    time_order = np.argsort(times, kind='stable') if prepared is None else prepared.time_order
    time_unit_ns = 1 if prepared is None else prepared.time_unit_ns
    stock_time_order = time_order[np.argsort(stock_ids[time_order], kind='stable')] if prepared is None else prepared.pair_groups.stock_time_order
    for coordinate in [name for name in frame if name.startswith(('q_volume_', 'q_depth_', 'amount_'))]:
        mechanism = 'A' if coordinate.startswith('amount_') else 'L'
        x = frame[coordinate].to_numpy(float)
        value_bins = np.full(len(x), -32768, dtype=np.int16)
        finite = np.isfinite(x)
        positive = finite & (x > 0)
        value_bins[finite & ~positive] = -32767
        value_bins[positive] = np.floor(np.log10(x[positive])).astype(np.int16)
        for side, mask in [('B', sides == 1), ('S', sides == -1), ('unknown', sides == 0)]:
            values, counts = np.unique(value_bins[mask], return_counts=True)
            distributions.extend([day, mechanism, coordinate, side,
                'missing' if value == -32768 else 'zero_or_negative' if value == -32767 else f'10^{value}', int(count)]
                for value, count in zip(values, counts))
        eligible = np.isfinite(x) & (x > 0) & (sides != 0)
        stock_order = stock_time_order[eligible[stock_time_order]]
        stock_starts = np.searchsorted(stock_ids[stock_order], np.arange(len(stocks) + 1))
        scale_values, scale_ranks = continuous_scale_layout(x, stock_order, stock_starts)
        def consume(keys, values, gaps):
            def relation_columns(k):
                def labels(values, indices):
                    return pd.Categorical.from_codes(indices, values) if table_sink is not None else np.asarray(values)[indices]
                return dict(date=day, mechanism=mechanism, scale_definition=coordinate,
                    scale_tolerance_bps=np.asarray(config.scale_tolerances_bps)[k[:, 4]],
                    time_tolerance_ms=np.asarray(config.time_tolerances_ms)[k[:, 3]],
                    side_relation=labels(('BB', 'SS', 'BS'), k[:, 2]),
                    stock_a=labels(stocks, k[:, 0]), stock_b=labels(stocks, k[:, 1]), qty=-1)
            data = relation_columns(keys)
            data.update(pair_count=values[:, 0].astype(np.int64), occurrence_count=values[:, 1].astype(np.int64),
                minute_count=np.asarray([i.bit_count() for i in range(32)])[values[:, 5].astype(np.int64)], max_occurrence_pairs=values[:, 4].astype(np.int64),
                mean_gap_ns=np.divide(values[:, 6], values[:, 7], out=np.full(len(values), np.nan), where=values[:, 7] > 0) * time_unit_ns,
                min_occurrence_qty_ratio=values[:, 10], max_occurrence_qty_ratio=values[:, 11],
                min_occurrence_scale=values[:, 12], max_occurrence_scale=values[:, 13])
            data.update(anchor_profile_columns(values[:, 14:20]))
            columns = list(schemas['continuous_recurrence'].columns)
            table = table_from_columns(data, len(keys)).select(columns) if table_sink is not None else frame_from_columns(data, len(keys))[columns]
            if table_sink is None:
                recurrences.append(table)
            else:
                table_sink('pair_recurrence', table)
            if table_sink is None:
                gaps = expand_gap_entries(keys, gaps)
                data = relation_columns(gaps)
                data.update(gap_ns=gaps[:, 5] * time_unit_ns, gap_count=gaps[:, 6])
                gaps_out.append(pd.DataFrame(data, columns=schemas['continuous_gaps'].columns))
            else:
                table_sink('recurrence_gaps', pack_indexed_recurrence_gaps(keys, gaps, relation_columns, time_unit_ns=time_unit_ns))

        workers = max(1, min(int(workers), len(stocks)))
        def reduce_partition(partition):
            totals = continuous_totals(len(times), bins.shape[1], len(bin_names))
            stream = continuous_stock_stream(times, stock_ids, qty, sides, x, bins, amounts,
                    mechanism == 'A', stock_order, stock_starts, partition, workers, totals,
                    scale_values, scale_ranks, time_unit_ns)
            for keys, values, gap_rows in timed_blocks(stream, table_sink, coordinate):
                consume(keys, values, gap_rows)
            return totals
        empty = continuous_totals(0, bins.shape[1], len(bin_names))
        list(continuous_stock_stream(times[:0], stock_ids[:0], qty[:0], sides[:0], x[:0], bins[:0], amounts[:0],
            mechanism == 'A', stock_order[:0], stock_starts[:0], 0, 1, empty,
            scale_values[:0], scale_ranks[:0], time_unit_ns))
        counts = distances = participants = states = None
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for result in pool.map(reduce_partition, range(workers)):
                if counts is None:
                    counts, distances, participants, states = result
                else:
                    counts += result[0]
                    distances += result[1]
                    participants |= result[2]
                    states += result[3]
        del result, empty
        for w, delta in enumerate(config.time_tolerances_ms):
            for e, tolerance in enumerate(config.scale_tolerances_bps):
                for d, direction in enumerate(('BB', 'SS', 'BS')):
                    base = [day, mechanism, coordinate, tolerance, delta, direction]
                    c = counts[w, e, d]
                    p = np.unpackbits(participants[w, e, d], count=len(times), bitorder='little').view(np.bool_)
                    summaries.append(base + [int(c[0]), int(p.sum()), len(np.unique(stock_ids[p])), int(c[1]),
                        int(c[0] - c[1]), distances[w, e, d] / c[0] if c[0] else np.nan, *c[2:20]])
                    for kind, target in ((0, states_out), (1, tstates_out)):
                        for s, a, b in np.argwhere(states[kind, w, e, d] > 0):
                            target.append(base + [state_names[s], bin_names[a], bin_names[b], int(states[kind, w, e, d, s, a, b])])
                    for s, a, b in np.argwhere(states[3, w, e, d] > 0):
                        changes_out.append(base + [state_names[s], bin_names[a], bin_names[b],
                            int(states[2, w, e, d, s, a, b]), int(states[3, w, e, d, s, a, b])])
        del participants, states
        if table_sink is not None and hasattr(table_sink, 'flush_tables'):
            table_sink.flush_tables(('pair_recurrence', 'recurrence_gaps'))
        progress(f'L_A_T_{coordinate}_complete')
    outputs = dict(scale_pair_distances=summaries, state_stratification=states_out,
        continuous_recurrence_states=tstates_out, continuous_recurrence_changes=changes_out, liquidity_response=distributions)
    result = {name: pd.DataFrame(rows, columns=schemas[name].columns) for name, rows in outputs.items()}
    result['continuous_recurrence'] = pd.concat(recurrences, ignore_index=True) if recurrences else schemas['continuous_recurrence']
    result['continuous_gaps'] = pd.concat(gaps_out, ignore_index=True) if gaps_out else schemas['continuous_gaps']
    return result
