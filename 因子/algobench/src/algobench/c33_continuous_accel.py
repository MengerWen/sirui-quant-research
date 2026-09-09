"""Native continuous-scale pair reductions with exact boundary comparisons."""
from __future__ import annotations

from math import frexp
import numpy as np
import pandas as pd
from numba import njit

from .c33_contract import C33Config, PAIR_KEYS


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
def _continuous(times, stocks, qty, sides, x, order, bins, bin_count, is_amount,
                scale_order, scale_bins, scale_starts, minimum_bin):
    n = len(times)
    counts = np.zeros((3, 4, 3, 23), dtype=np.int64)
    distances = np.zeros((3, 4, 3), dtype=np.float64)
    participants = np.zeros((3, 4, 3, n), dtype=np.bool_)
    states = np.zeros((2, 3, 4, 3, bins.shape[1], bin_count, bin_count), dtype=np.int64)
    relations, gaps = dict(), dict()
    pointers, stops = np.empty(5, dtype=np.int64), np.empty(5, dtype=np.int64)
    indexed_times = times[scale_order]
    tolerances = (100, 250, 500, 1000)
    for position in range(len(order)):
        i = order[position]
        for slot in range(5):
            bucket = scale_bins[i] - minimum_bin + slot - 2
            if bucket < 0 or bucket + 1 >= len(scale_starts):
                pointers[slot], stops[slot] = 0, 0
            else:
                begin, end = scale_starts[bucket], scale_starts[bucket + 1]
                pointers[slot] = begin + np.searchsorted(indexed_times[begin:end], times[i] - 1_000_000_000, side='left')
                stops[slot] = begin + np.searchsorted(indexed_times[begin:end], times[i], side='right')
        while True:
            selected, j = -1, -1
            for slot in range(5):
                while pointers[slot] < stops[slot]:
                    candidate = scale_order[pointers[slot]]
                    if times[candidate] == times[i] and candidate >= i:
                        pointers[slot] += 1
                    else:
                        break
                if pointers[slot] < stops[slot]:
                    candidate = scale_order[pointers[slot]]
                    if j < 0 or times[candidate] < times[j] or (times[candidate] == times[j] and candidate < j):
                        selected, j = slot, candidate
            if selected < 0:
                break
            pointers[selected] += 1
            if stocks[i] == stocks[j] or not within_scale(x[i], x[j], 1000):
                continue
            direction = 0 if sides[i] == sides[j] == 1 else 1 if sides[i] == sides[j] == -1 else 2
            lag = times[i] - times[j]
            lag_bin = 0 if lag == 0 else 1 if lag <= 20_000_000 else 2 if lag <= 100_000_000 else 3
            first_window = 0 if lag <= 20_000_000 else 1 if lag <= 100_000_000 else 2
            first_tolerance = 3
            for e in range(3):
                if within_scale(x[i], x[j], tolerances[e]):
                    first_tolerance = e
                    break
            a, b = (i, j) if stocks[i] < stocks[j] else (j, i)
            distance = max(x[i], x[j]) / min(x[i], x[j]) - 1
            distance_bin = 0 if distance <= .01 else 1 if distance <= .025 else 2 if distance <= .05 else 3 if distance <= .1 else 4
            minute = times[i] // 60_000_000_000
            for w in range(first_window, 3):
                delta = 20_000_000 if w == 0 else 100_000_000 if w == 1 else 1_000_000_000
                for e in range(first_tolerance, 4):
                    counts[w, e, direction, 0] += 1
                    counts[w, e, direction, 1] += int(qty[i] == qty[j])
                    counts[w, e, direction, 2 + lag_bin] += 1
                    counts[w, e, direction, 6 + minute] += 1
                    counts[w, e, direction, 15 + distance_bin] += 1
                    distances[w, e, direction] += distance
                    participants[w, e, direction, i] = True
                    participants[w, e, direction, j] = True
                    if is_amount:
                        counts[w, e, direction, 11] += int(qty[i] == 100 or qty[j] == 100)
                        if qty[i] % 100 == 0 and qty[j] % 100 == 0:
                            counts[w, e, direction, 12] += 1
                            pa, pb = x[i] / qty[i], x[j] / qty[j]
                            counts[w, e, direction, 13] += int(max(x[i], x[j]) < min(x[i] + 100 * pa, x[j] + 100 * pb))
                            counts[w, e, direction, 14] += int(max(x[i] - 50 * pa, x[j] - 50 * pb) < min(x[i] + 50 * pa, x[j] + 50 * pb))
                    key = (stocks[a], stocks[b], direction, w, e)
                    if key not in relations:
                        value = np.zeros(14, dtype=np.float64)
                        value[10], value[11], value[12], value[13] = np.inf, -np.inf, np.inf, -np.inf
                        relations[key] = value
                    value = relations[key]
                    if value[1] == 0 or times[i] - value[2] > delta:
                        _finish(value)
                        if value[1]:
                            gap = times[i] - np.int64(value[2])
                            gap_key = (stocks[a], stocks[b], direction, w, e, gap)
                            if gap_key in gaps:
                                gaps[gap_key] += 1
                            else:
                                gaps[gap_key] = 1
                            value[6] += gap
                            value[7] += 1
                        value[1] += 1
                        value[2] = times[i]
                        value[3], value[8], value[9] = 0., 0., 0.
                        for s in range(bins.shape[1]):
                            states[1, w, e, direction, s, bins[a, s], bins[b, s]] += 1
                    value[0] += 1
                    value[3] += 1
                    value[4] = max(value[4], value[3])
                    value[5] = np.int64(value[5]) | (1 << minute)
                    value[8] += float(qty[a]) / float(qty[b])
                    value[9] += (x[i] + x[j]) / 2
                    for s in range(bins.shape[1]):
                        states[0, w, e, direction, s, bins[a, s], bins[b, s]] += 1
    keys = np.empty((len(relations), 5), dtype=np.int64)
    values = np.empty((len(relations), 14), dtype=np.float64)
    for row, item in enumerate(relations.items()):
        key, value = item
        _finish(value)
        for col in range(5):
            keys[row, col] = key[col]
        values[row] = value
    gap_rows = np.empty((len(gaps), 7), dtype=np.int64)
    for row, item in enumerate(gaps.items()):
        key, value = item
        for col in range(6):
            gap_rows[row, col] = key[col]
        gap_rows[row, 6] = value
    return counts, distances, participants, states, keys, values, gap_rows


def continuous_relations_compiled(frame, config=None, progress=None, prepared=None, table_sink=None):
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
    time_order = np.argsort(times, kind='stable') if prepared is None else prepared.time_order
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
        order = time_order[eligible[time_order]]
        scale_bins = np.zeros(len(frame), dtype=np.int64)
        scale_bins[eligible] = np.floor(np.log2(x[eligible]) * 8).astype(np.int64)
        scale_order = order[np.argsort(scale_bins[order], kind='stable')]
        minimum_bin = int(scale_bins[eligible].min()) if len(order) else 0
        maximum_bin = int(scale_bins[eligible].max()) if len(order) else 0
        scale_starts = np.searchsorted(scale_bins[scale_order], np.arange(minimum_bin, maximum_bin + 2))
        counts, distances, participants, states, keys, values, gaps = _continuous(
            times, stock_ids.astype(np.int64), qty, sides, x, order, bins, len(bin_names), mechanism == 'A',
            scale_order, scale_bins, scale_starts, minimum_bin)
        for w, delta in enumerate(config.time_tolerances_ms):
            for e, tolerance in enumerate(config.scale_tolerances_bps):
                for d, direction in enumerate(('BB', 'SS', 'BS')):
                    base = [day, mechanism, coordinate, tolerance, delta, direction]
                    c = counts[w, e, d]
                    p = participants[w, e, d]
                    summaries.append(base + [int(c[0]), int(p.sum()), len(np.unique(stock_ids[p])), int(c[1]),
                        int(c[0] - c[1]), distances[w, e, d] / c[0] if c[0] else np.nan, *c[2:20]])
                    for kind, target in ((0, states_out), (1, tstates_out)):
                        for s, a, b in np.argwhere(states[kind, w, e, d] > 0):
                            target.append(base + [state_names[s], bin_names[a], bin_names[b], int(states[kind, w, e, d, s, a, b])])
        def relation_columns(k):
            return dict(date=day, mechanism=mechanism, scale_definition=coordinate,
                scale_tolerance_bps=np.asarray(config.scale_tolerances_bps)[k[:, 4]],
                time_tolerance_ms=np.asarray(config.time_tolerances_ms)[k[:, 3]],
                side_relation=np.asarray(('BB', 'SS', 'BS'))[k[:, 2]],
                stock_a=stocks[k[:, 0]], stock_b=stocks[k[:, 1]], qty=-1)
        data = relation_columns(keys)
        data.update(pair_count=values[:, 0].astype(np.int64), occurrence_count=values[:, 1].astype(np.int64),
            minute_count=np.asarray([int(v).bit_count() for v in values[:, 5]]), max_occurrence_pairs=values[:, 4].astype(np.int64),
            mean_gap_ns=np.divide(values[:, 6], values[:, 7], out=np.full(len(values), np.nan), where=values[:, 7] > 0),
            min_occurrence_qty_ratio=values[:, 10], max_occurrence_qty_ratio=values[:, 11],
            min_occurrence_scale=values[:, 12], max_occurrence_scale=values[:, 13])
        table = pd.DataFrame(data, columns=schemas['continuous_recurrence'].columns)
        if table_sink is None:
            recurrences.append(table)
        else:
            table_sink('pair_recurrence', table)
        data = relation_columns(gaps)
        data.update(gap_ns=gaps[:, 5], gap_count=gaps[:, 6])
        table = pd.DataFrame(data, columns=schemas['continuous_gaps'].columns)
        if table_sink is None:
            gaps_out.append(table)
        else:
            table_sink('recurrence_gaps', table)
        del table, data, keys, values, gaps, participants, states
        progress(f'L_A_T_{coordinate}_complete')
    outputs = dict(scale_pair_distances=summaries, state_stratification=states_out,
        continuous_recurrence_states=tstates_out, liquidity_response=distributions)
    result = {name: pd.DataFrame(rows, columns=schemas[name].columns) for name, rows in outputs.items()}
    result['continuous_recurrence'] = pd.concat(recurrences, ignore_index=True) if recurrences else schemas['continuous_recurrence']
    result['continuous_gaps'] = pd.concat(gaps_out, ignore_index=True) if gaps_out else schemas['continuous_gaps']
    return result
