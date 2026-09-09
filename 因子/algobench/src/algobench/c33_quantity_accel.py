"""Compiled exact Q/T sufficient statistics partitioned by stock-pair identity."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
import numpy as np
import pandas as pd
from numba import njit

from .c33_contract import PAIR_KEYS, Q_COLUMNS, validate_orders
from .c33_recurrence import record_anchor_amounts, anchor_profile_columns, STATE_CHANGE_COLUMNS
from .c33_stream_metrics import timed_blocks


@njit(cache=True, nogil=True)
def _quantity_partition(times, stocks, quantities, sides, order, state_bins, amounts,
                        quantity_count, stock_count, bin_count, partition, partitions, time_unit_ns=1):
    size = len(times)
    counts = np.zeros((quantity_count, 3, 3), dtype=np.int64)
    lag_counts = np.zeros((quantity_count, 3, 3, 4), dtype=np.int64)
    minute_counts = np.zeros((quantity_count, 3, 3, 5), dtype=np.int64)
    incidence = np.zeros((stock_count, 3, 3), dtype=np.int64)
    degree = np.zeros((3, 3, size), dtype=np.int32)
    state_counts = np.zeros((4, 3, 3, state_bins.shape[1], bin_count, bin_count), dtype=np.int64)
    relations = dict()
    profiles = dict()
    gaps = dict()
    owned = order[stocks[order] % partitions == partition]
    owned_left, owned_right = 0, 0
    left = 0
    for position in range(size):
        i = order[position]
        if position == 0 or quantities[i] != quantities[order[position - 1]]:
            left = position
        while left < position and times[i] - times[order[left]] > (1_000_000_000 // time_unit_ns):
            left += 1
        while owned_right < len(owned) and (quantities[owned[owned_right]] < quantities[i]
                or (quantities[owned[owned_right]] == quantities[i]
                    and (times[owned[owned_right]] < times[i]
                         or (times[owned[owned_right]] == times[i] and owned[owned_right] < i)))):
            owned_right += 1
        while owned_left < owned_right and (quantities[owned[owned_left]] < quantities[i]
                or times[i] - times[owned[owned_left]] > (1_000_000_000 // time_unit_ns)):
            owned_left += 1
        if sides[i] == 0:
            continue
        local = stocks[i] % partitions == partition
        candidates = order if local else owned
        begin, end = (left, position) if local else (owned_left, owned_right)
        for previous in range(begin, end):
            j = candidates[previous]
            if stocks[i] == stocks[j] or sides[j] == 0:
                continue
            a, b = (i, j) if stocks[i] < stocks[j] else (j, i)
            if stocks[a] % partitions != partition:
                continue
            direction = 0 if sides[i] == sides[j] == 1 else 1 if sides[i] == sides[j] == -1 else 2
            lag = times[i] - times[j]
            lag_bin = 0 if lag == 0 else 1 if lag <= (20_000_000 // time_unit_ns) else 2 if lag <= (100_000_000 // time_unit_ns) else 3
            first_window = 0 if lag <= (20_000_000 // time_unit_ns) else 1 if lag <= (100_000_000 // time_unit_ns) else 2
            quantity = quantities[i]
            minute = times[i] // (60_000_000_000 // time_unit_ns)
            for window in range(first_window, 3):
                counts[quantity, direction, window] += 1
                lag_counts[quantity, direction, window, lag_bin] += 1
                minute_counts[quantity, direction, window, minute] += 1
                incidence[stocks[i], direction, window] += 1
                incidence[stocks[j], direction, window] += 1
                degree[window, direction, i] += 1
                degree[window, direction, j] += 1
                key = (quantity, stocks[a], stocks[b], direction, window)
                if key not in relations:
                    relations[key] = np.zeros(8 + 2 * state_bins.shape[1], dtype=np.int64)
                    profiles[key] = np.array([np.inf, -np.inf, 0., np.inf, -np.inf, 0.])
                value = relations[key]
                delta = (20_000_000 // time_unit_ns) if window == 0 else (100_000_000 // time_unit_ns) if window == 1 else (1_000_000_000 // time_unit_ns)
                if value[1] == 0 or times[i] - value[2] > delta:
                    if value[1]:
                        gap = times[i] - value[2]
                        gap_key = (quantity, stocks[a], stocks[b], direction, window, gap)
                        if gap_key in gaps:
                            gaps[gap_key] += 1
                        else:
                            gaps[gap_key] = 1
                        value[6] += gap
                        value[7] += 1
                    value[1] += 1
                    value[2] = times[i]
                    value[3] = 0
                    for state in range(state_bins.shape[1]):
                        state_counts[1, window, direction, state, state_bins[a, state], state_bins[b, state]] += 1
                        if value[1] > 1:
                            state_counts[3, window, direction, state, state_bins[a, state], state_bins[b, state]] += 1
                            state_counts[2, window, direction, state, state_bins[a, state], state_bins[b, state]] += int(
                                value[8 + 2 * state] != state_bins[a, state] or value[9 + 2 * state] != state_bins[b, state])
                        value[8 + 2 * state], value[9 + 2 * state] = state_bins[a, state], state_bins[b, state]
                    record_anchor_amounts(profiles[key], amounts, a, b)
                value[0] += 1
                value[3] += 1
                value[4] = max(value[4], value[3])
                value[5] |= 1 << minute
                for state in range(state_bins.shape[1]):
                    state_counts[0, window, direction, state, state_bins[a, state], state_bins[b, state]] += 1
    relation_rows = np.empty((len(relations), 13), dtype=np.int64)
    amount_rows = np.empty((len(relations), 6), dtype=np.float64)
    for row, item in enumerate(relations.items()):
        key, value = item
        for column in range(5):
            relation_rows[row, column] = key[column]
        relation_rows[row, 5:] = value[:8]
        amount_rows[row] = profiles[key]
    gap_rows = np.empty((len(gaps), 7), dtype=np.int64)
    for row, item in enumerate(gaps.items()):
        key, value = item
        for column in range(6):
            gap_rows[row, column] = key[column]
        gap_rows[row, 6] = value
    return counts, lag_counts, minute_counts, incidence, degree, state_counts, relation_rows, gap_rows, amount_rows


def _state_bins(frame, *, include_history=False):
    names = [name for name in ('spread_0ms', 'depth_0ms', 'volume_1000ms', 'rv_10s', 'rv_60s') if name in frame]
    if include_history:
        names += [name for name in ('history_1000ms', 'history_10000ms') if name in frame]
    raw = np.full((len(frame), len(names)), -32768, dtype=np.int16)
    for column, name in enumerate(names):
        values = frame[name].to_numpy(float)
        if name.startswith('history_'):
            seconds = int(name.removeprefix('history_').removesuffix('ms')) / 1000
            raw[:, column] = np.where(values >= seconds, -32766, -32765)
            continue
        finite = np.isfinite(values)
        positive = finite & (values > 0)
        raw[finite & ~positive, column] = -32767
        raw[positive, column] = np.floor(np.log10(values[positive])).astype(np.int16)
    encoded = raw.view(np.uint16)
    counts = np.bincount(encoded.ravel(), minlength=65536)
    labels = np.flatnonzero(counts).astype(np.uint16).view(np.int16)
    labels.sort()
    lookup = np.zeros(65536, dtype=np.int16)
    lookup[labels.view(np.uint16)] = np.arange(len(labels), dtype=np.int16)
    special = {-32768: 'missing', -32767: 'zero_or_negative', -32766: 'complete', -32765: 'incomplete'}
    text = [special.get(int(v), f'10^{v}') for v in labels]
    return names, text, lookup[encoded]


def summarize_quantity_pairs_compiled(orders, *, workers=1, engine='pairs', prepared=None, table_sink=None, buffer_rows=65536):
    if prepared is None:
        from .c33_prepared import prepare_c33
        prepared = prepare_c33(orders)
    frame, quality = prepared.frame, prepared.quality
    if frame.empty:
        from .c33_contract import summarize_quantity_pairs
        return summarize_quantity_pairs(frame)
    if len(frame) >= 2**31:
        raise ValueError('per-order degree exceeds the supported exact int32 range')
    quantities, qty_ids = prepared.quantity_values, prepared.quantity_ids
    stock_labels, stocks, sides = prepared.stock_labels, prepared.stocks, prepared.sides
    day, times = prepared.day, prepared.times
    order = prepared.pair_groups.quantity_order
    time_unit_ns = prepared.time_unit_ns
    state_names = [name for name in prepared.state_names if not name.startswith('history_')]
    bin_labels, bins = prepared.bin_names, np.ascontiguousarray(prepared.bins[:, :len(state_names)])
    args = (times, stocks, qty_ids, sides, order, bins, prepared.amounts,
            len(quantities), len(stock_labels), len(bin_labels))
    kernel = _quantity_partition
    if engine == 'windows':
        from .c33_quantity_windows import quantity_window_layout
        layout, starts, quantity_groups, masks = quantity_window_layout(times, stocks, qty_ids, sides, groups=prepared.pair_groups, time_unit_ns=time_unit_ns)
        args = (*args[:4], layout, *args[5:], starts, quantity_groups, masks)
    elif engine != 'pairs':
        raise ValueError('unknown exact quantity reduction engine')
    workers = max(1, min(int(workers), len(stock_labels)))
    counts = lag_counts = minutes = incidence = degree = states = None
    relation_parts, gap_parts = [], []
    from .c33_table_sink import pack_recurrence_gaps, pack_indexed_recurrence_gaps, frame_from_columns, table_from_columns
    from .c33_recurrence import expand_gap_entries
    bit_counts = np.array([i.bit_count() for i in range(32)], dtype=np.int64)
    def identifiers(block):
        def labels(values, indices):
            return pd.Categorical.from_codes(indices, values) if table_sink is not None else np.asarray(values)[indices]
        return dict(date=day, mechanism='Q', scale_definition='qty', scale_tolerance_bps=0,
            time_tolerance_ms=np.asarray((20, 100, 1000))[block[:, 4]],
            side_relation=labels(('BB', 'SS', 'BS'), block[:, 3]),
            stock_a=labels(stock_labels, block[:, 1]), stock_b=labels(stock_labels, block[:, 2]), qty=quantities[block[:, 0]])
    def consume(block, gaps, profiles):
        indexed_gaps = engine == 'windows'
        data = identifiers(block)
        data.update(pair_count=block[:, 5], occurrence_count=block[:, 6], minute_count=bit_counts[block[:, 10]],
            max_occurrence_pairs=block[:, 9], mean_gap_ns=np.divide(block[:, 11], block[:, 12],
            out=np.full(len(block), np.nan), where=block[:, 12] > 0) * time_unit_ns)
        data.update(min_occurrence_qty_ratio=1., max_occurrence_qty_ratio=1.,
                    min_occurrence_scale=quantities[block[:, 0]].astype(float),
                    max_occurrence_scale=quantities[block[:, 0]].astype(float), **anchor_profile_columns(profiles))
        relation = table_from_columns(data, len(block)) if table_sink is not None else frame_from_columns(data, len(block))
        if table_sink is None:
            if indexed_gaps:
                gaps = expand_gap_entries(block[:, :5], gaps)
            data = identifiers(gaps)
            data.update(gap_ns=gaps[:, 5] * time_unit_ns, gap_count=gaps[:, 6])
            relation_parts.append(relation)
            gap_parts.append(pd.DataFrame(data))
        else:
            table_sink('pair_recurrence', relation)
            table_sink('recurrence_gaps', pack_indexed_recurrence_gaps(block[:, :5], gaps, identifiers, time_unit_ns=time_unit_ns)
                       if indexed_gaps else pack_recurrence_gaps(gaps, identifiers, time_unit_ns=time_unit_ns))
    if engine == 'windows':
        from .c33_quantity_windows import quantity_totals, quantity_window_stream
        def reduce_partition(part):
            totals = quantity_totals(len(times), len(quantities), len(stock_labels), bins.shape[1], len(bin_labels))
            stream = quantity_window_stream(*args, part, workers, totals, buffer_rows, time_unit_ns)
            for relation, gap, profiles in timed_blocks(stream, table_sink, 'Q'):
                consume(relation, gap, profiles)
            return totals
        empty = [a[:0] if isinstance(a, np.ndarray) else a for a in args]
        totals = quantity_totals(0, len(quantities), len(stock_labels), bins.shape[1], len(bin_labels))
        list(quantity_window_stream(*empty, 0, 1, totals, buffer_rows, time_unit_ns))
        del totals
    else:
        kernel(*[a[:0] if isinstance(a, np.ndarray) else a for a in args], 0, 1, time_unit_ns)
        def reduce_partition(part):
            result = kernel(*args, part, workers, time_unit_ns)
            consume(result[6], result[7], result[8])
            return result[:6]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = {pool.submit(reduce_partition, part) for part in range(workers)}
        while pending:
            completed, pending = wait(pending, return_when=FIRST_COMPLETED)
            for future in completed:
                result = future.result()
                if counts is None:
                    counts, lag_counts, minutes, incidence, degree, states = result
                else:
                    for total, part in zip((counts, lag_counts, minutes, incidence, degree, states), result):
                        total += part
            del completed, future, result
    if engine == 'windows':
        from .cross_stock_prescreen import quantity_order_degrees
        from .c33_quantity_states import quantity_pair_states
        degree = quantity_order_degrees(times, sides, prepared.pair_groups,
            np.asarray((20_000_000, 100_000_000, 1_000_000_000)) // time_unit_ns)
        states[0] = quantity_pair_states(times, stocks, sides, bins, prepared.pair_groups,
            np.asarray((20_000_000, 100_000_000, 1_000_000_000)) // time_unit_ns,
            len(stock_labels), len(bin_labels), workers=workers)
    qrows, erows, lrows, mrows, hrows, srows, trows = [], [], [], [], [], [], []
    changes = []
    inventory = np.bincount(qty_ids, minlength=len(quantities))
    for w, delta in enumerate((20, 100, 1000)):
        for d, direction in enumerate(('BB', 'SS', 'BS')):
            total = int(counts[:, d, w].sum())
            base = [day, 'Q', 'qty', 0, delta, direction]
            participating = degree[w, d] > 0
            participants = np.bincount(qty_ids[participating], minlength=len(quantities))
            stock_participants = np.bincount(stocks[participating], minlength=len(stock_labels))
            stock_presence = np.zeros((len(quantities), len(stock_labels)), dtype=bool)
            stock_presence[qty_ids[participating], stocks[participating]] = True
            stock_count = stock_presence.sum(axis=1)
            eligible = sides != 0 if d == 2 else sides == (1 if d == 0 else -1)
            direction_inventory = np.bincount(qty_ids[eligible], minlength=len(quantities))
            histogram = np.bincount(degree[w, d, eligible])
            for value in np.flatnonzero(histogram):
                hrows.append([day, delta, direction, int(value), int(histogram[value])])
            if not len(histogram) or histogram[0] == 0:
                hrows.append([day, delta, direction, 0, 0])
            for q, quantity in enumerate(quantities):
                n = int(counts[q, d, w])
                qrows.append(base + [int(quantity), n, int(participants[q]), int(stock_count[q]), n / total if total else 0., int(direction_inventory[q])])
                for minute in range(5):
                    mrows.append(base + [int(quantity), minute, int(minutes[q, d, w, minute])])
                for lag in range(4):
                    lrows.append(base + [int(quantity), lag, int(lag_counts[q, d, w, lag])])
            for stock, code in enumerate(stock_labels):
                erows.append(base + [code, int(incidence[stock, d, w]), int(stock_participants[stock])])
            for kind, output in ((0, srows), (1, trows)):
                for state, a, b in np.argwhere(states[kind, w, d] > 0):
                    output.append(base + [state_names[state], bin_labels[a], bin_labels[b], int(states[kind, w, d, state, a, b])])
            for state, a, b in np.argwhere(states[3, w, d] > 0):
                changes.append(base + [state_names[state], bin_labels[a], bin_labels[b],
                    int(states[2, w, d, state, a, b]), int(states[3, w, d, state, a, b])])
    result = {'quality': quality,
        'quantity_inventory': pd.DataFrame({'qty': quantities, 'order_count': inventory}),
        'qty_pairs_exact': pd.DataFrame(qrows, columns=Q_COLUMNS),
        'stock_pair_incidence': pd.DataFrame(erows, columns=PAIR_KEYS + ['code', 'pair_count', 'participating_orders']),
        'pair_lag_bins': pd.DataFrame(lrows, columns=PAIR_KEYS + ['qty', 'lag_bin', 'pair_count']),
        'pair_minutes': pd.DataFrame(mrows, columns=PAIR_KEYS + ['qty', 'minute', 'pair_count']),
        'order_pair_degree': pd.DataFrame(hrows, columns=['date', 'time_tolerance_ms', 'side_relation', 'degree', 'order_count']),
        'quantity_state_stratification': pd.DataFrame(srows, columns=PAIR_KEYS + ['state', 'left_bin', 'right_bin', 'pair_count']),
        'quantity_recurrence_states': pd.DataFrame(trows, columns=PAIR_KEYS + ['state', 'left_bin', 'right_bin', 'occurrence_count']),
        'quantity_recurrence_changes': pd.DataFrame(changes, columns=PAIR_KEYS + STATE_CHANGE_COLUMNS)}
    if table_sink is None:
        result['pair_recurrence'] = pd.concat(relation_parts, ignore_index=True)
        result['recurrence_gaps'] = pd.concat(gap_parts, ignore_index=True)
    elif hasattr(table_sink, 'flush_tables'):
        table_sink.flush_tables(('pair_recurrence', 'recurrence_gaps'))
    return result
