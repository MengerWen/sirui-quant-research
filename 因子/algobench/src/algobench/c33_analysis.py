"""Complete descriptive reductions shared by C3.3 single-day and history runs."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations
from fractions import Fraction

import numpy as np
import pandas as pd

from .c33_contract import (C33Config, PAIR_KEYS, anchored_occurrences, iter_scale_pairs,
                           summarize_quantity_pairs, wave_membership, quantity_count_reference)
from .c33_contract import RecurrenceAccumulator


@dataclass
class RatioAccumulator:
    observations: int = 0
    valid_count: int = 0
    total: float = 0.
    prior_total: float = 0.
    change_total: float = 0.
    first_wave: int = 0
    last_wave: int = 0
    partial_count: int = 0
    minimum: float = np.inf
    maximum: float = -np.inf

    def add(self, ratio, wave, partial):
        if self.observations == 0:
            self.first_wave = wave
        self.observations += 1
        self.last_wave = wave
        self.partial_count += int(partial)
        if np.isfinite(ratio):
            if self.valid_count:
                reference = self.total / self.valid_count
                self.prior_total += reference
                self.change_total += ratio / reference - 1
            self.total += ratio
            self.valid_count += 1
            self.minimum = min(self.minimum, ratio)
            self.maximum = max(self.maximum, ratio)


def _bin(value):
    if not np.isfinite(value):
        return 'missing'
    if value <= 0:
        return 'zero_or_negative'
    return f'10^{int(np.floor(np.log10(value)))}'


def state_labels(frame):
    names = ['spread_0ms', 'depth_0ms', 'volume_1000ms', 'rv_10s', 'rv_60s']
    result = {name: np.array([_bin(v) for v in frame[name].to_numpy(float)]) for name in names}
    for window in (1000, 10000):
        name = f'history_{window}ms'
        if name in frame:
            result[name] = np.where(frame[name].ge(window / 1000.), 'complete', 'incomplete')
    return result


def continuous_relations(frame, config=None):
    from .c33_recurrence import amount_coordinates, ANCHOR_AMOUNT_COLUMNS, STATE_CHANGE_COLUMNS
    config = config or C33Config()
    day = str(frame.date.iloc[0])[:10] if len(frame) else config.benchmark_date
    start = pd.Timestamp(day + ' 09:30').value
    ts = frame.ts.to_numpy(dtype='datetime64[ns]').astype(np.int64)
    stocks = frame.code.astype(str).to_numpy()
    side = frame.side.to_numpy()
    qty = frame.qty.to_numpy(np.int64)
    amounts, changes = amount_coordinates(frame), []
    coordinates = [name for name in frame if name.startswith(('q_volume_', 'q_depth_', 'amount_'))]
    states = state_labels(frame)
    summary, recurrence, state_rows, distributions, gaps, tstates = [], [], [], [], [], []
    for coordinate in coordinates:
        mechanism = 'A' if coordinate.startswith('amount_') else 'L'
        x = frame[coordinate].to_numpy(float)
        for direction in ('B', 'S', 'unknown'):
            mask = (side == direction) if direction != 'unknown' else ~np.isin(side, ['B', 'S'])
            for label, count in Counter(_bin(v) for v in x[mask]).items():
                distributions.append([day, mechanism, coordinate, direction, label, count])
        for delta in config.time_tolerances_ms:
            for tolerance in config.scale_tolerances_bps:
                counts, equal_qty, distance_sum, lags, minute_counts = Counter(), Counter(), Counter(), Counter(), Counter()
                rounding, distance_bins = Counter(), Counter()
                participants, stock_sets, relations = defaultdict(set), defaultdict(set), {}
                strata = Counter()
                for a, b in iter_scale_pairs(ts, stocks, x, time_tolerance_ms=delta,
                                            tolerance_bps=tolerance, block_size=config.block_size):
                    for i, j in zip(a, b):
                        if side[i] not in ('B', 'S') or side[j] not in ('B', 'S'):
                            continue
                        direction = side[i] * 2 if side[i] == side[j] else 'BS'
                        counts[direction] += 1
                        equal_qty[direction] += int(qty[i] == qty[j])
                        distance = max(x[i], x[j]) / min(x[i], x[j]) - 1
                        distance_sum[direction] += distance
                        distance_bin = int(np.searchsorted([.01, .025, .05, .1], distance, side='left'))
                        distance_bins[(direction, distance_bin)] += 1
                        if mechanism == 'A':
                            rounding[(direction, 'hundred_share_pairs')] += int(qty[i] == 100 or qty[j] == 100)
                            if qty[i] % 100 == 0 and qty[j] % 100 == 0:
                                rounding[(direction, 'round_lot_pairs')] += 1
                                pa, pb = x[i] / qty[i], x[j] / qty[j]
                                rounding[(direction, 'floor_compatible_pairs')] += int(max(x[i], x[j]) < min(x[i] + 100 * pa, x[j] + 100 * pb))
                                rounding[(direction, 'nearest_compatible_pairs')] += int(max(x[i] - 50 * pa, x[j] - 50 * pb) < min(x[i] + 50 * pa, x[j] + 50 * pb))
                        participants[direction].update((int(i), int(j)))
                        stock_sets[direction].update((stocks[i], stocks[j]))
                        later = max(int(ts[i]), int(ts[j])) - start
                        minute_counts[(direction, later // 60_000_000_000)] += 1
                        lag = abs(int(ts[i]) - int(ts[j]))
                        lag_bin = 0 if lag == 0 else 1 if lag <= 20_000_000 else 2 if lag <= 100_000_000 else 3
                        lags[(direction, lag_bin)] += 1
                        sa, sb = sorted((stocks[i], stocks[j]))
                        key = (sa, sb, direction)
                        left, right = (i, j) if stocks[i] < stocks[j] else (j, i)
                        if key not in relations:
                            relations[key] = RecurrenceAccumulator(delta * 1_000_000)
                        relations[key].add(later,
                            amounts=zip(amounts[left], amounts[right]),
                            ratio=float(qty[left]) / float(qty[right]), scale=(x[i] + x[j]) / 2,
                            states=tuple((state, labels[left], labels[right]) for state, labels in states.items()))
                        for state, labels in states.items():
                            left, right = (i, j) if stocks[i] < stocks[j] else (j, i)
                            strata[(direction, state, labels[left], labels[right])] += 1
                for direction in ('BB', 'SS', 'BS'):
                    base = [day, mechanism, coordinate, tolerance, delta, direction]
                    summary.append(base + [counts[direction], len(participants[direction]), len(stock_sets[direction]),
                                            equal_qty[direction], counts[direction] - equal_qty[direction],
                                            distance_sum[direction] / counts[direction] if counts[direction] else np.nan,
                                            *[lags[(direction, k)] for k in range(4)],
                                            *[minute_counts[(direction, k)] for k in range(5)],
                                            *[rounding[(direction, name)] for name in ('hundred_share_pairs', 'round_lot_pairs', 'floor_compatible_pairs', 'nearest_compatible_pairs')],
                                            *[distance_bins[(direction, k)] for k in range(5)]])
                for (sa, sb, direction), relation in relations.items():
                    for gap, n in relation.gaps.items():
                        gaps.append([day, mechanism, coordinate, tolerance, delta, direction, sa, sb, -1, gap, n])
                    for (state, left, right), n in relation.state_counts.items():
                        tstates.append([day, mechanism, coordinate, tolerance, delta, direction, state, left, right, n])
                    base = relation.summary()
                    for key, n in relation.state_comparisons.items():
                        changes.append([day, mechanism, coordinate, tolerance, delta, direction, *key, relation.state_changes[key], n])
                    recurrence.append([day, mechanism, coordinate, tolerance, delta, direction, sa, sb, -1, *base,
                                       relation.minimum_ratio, relation.maximum_ratio, relation.minimum_scale, relation.maximum_scale,
                                       *relation.anchor_summary()])
                for (direction, state, left, right), n in strata.items():
                    state_rows.append([day, mechanism, coordinate, tolerance, delta, direction, state, left, right, n])
    return {
        'scale_pair_distances': pd.DataFrame(summary, columns=PAIR_KEYS + ['pair_count', 'participating_orders',
                'stock_count', 'same_qty_pairs', 'additional_pairs', 'mean_relative_distance',
                'lag_zero', 'lag_0_20', 'lag_20_100', 'lag_100_1000', *[f'minute_{k}' for k in range(5)],
                'hundred_share_pairs', 'round_lot_pairs', 'floor_compatible_pairs', 'nearest_compatible_pairs',
                *[f'distance_bin_{k}' for k in range(5)]]),
        'continuous_recurrence': pd.DataFrame(recurrence, columns=PAIR_KEYS + ['stock_a', 'stock_b', 'qty',
                'pair_count', 'occurrence_count', 'minute_count', 'max_occurrence_pairs', 'mean_gap_ns',
                'min_occurrence_qty_ratio', 'max_occurrence_qty_ratio', 'min_occurrence_scale', 'max_occurrence_scale', *ANCHOR_AMOUNT_COLUMNS]),
        'state_stratification': pd.DataFrame(state_rows, columns=PAIR_KEYS + ['state', 'left_bin', 'right_bin', 'pair_count']),
        'liquidity_response': pd.DataFrame(distributions, columns=['date', 'mechanism', 'scale_definition',
                                                                               'side', 'value_bin', 'order_count']),
        'continuous_gaps': pd.DataFrame(gaps, columns=PAIR_KEYS + ['stock_a', 'stock_b', 'qty', 'gap_ns', 'gap_count']),
        'continuous_recurrence_states': pd.DataFrame(tstates, columns=PAIR_KEYS + ['state', 'left_bin', 'right_bin', 'occurrence_count']),
        'continuous_recurrence_changes': pd.DataFrame(changes, columns=PAIR_KEYS + STATE_CHANGE_COLUMNS),
    }


def wave_relations(frame, config=None):
    config = config or C33Config()
    day = str(frame.date.iloc[0])[:10] if len(frame) else config.benchmark_date
    start = pd.Timestamp(day + ' 09:30').value
    elapsed = frame.ts.to_numpy(dtype='datetime64[ns]').astype(np.int64) - start
    rows, sets, aggregates, state_rows = [], [], [], []
    valid = frame.side.isin(['B', 'S'])
    for delta in config.time_tolerances_ms:
        for offset in (0, delta / 2):
            data = frame.loc[valid].copy()
            data['wave'] = wave_membership(elapsed[valid], delta, offset)
            grouped = data.groupby(['wave', 'code', 'side'], sort=True).agg(
                qty_sum=('qty', 'sum'), order_count=('qty', 'size'),
                amount_limit=('amount_limit', lambda v: v.sum() if v.notna().all() else np.nan),
                amount_mid=('amount_mid', lambda v: v.sum() if v.notna().all() else np.nan),
                spread=('spread_0ms', 'mean'), depth=('depth_0ms', 'mean'),
                volume=('volume_1000ms', 'mean'), rv10=('rv_10s', 'mean'), rv60=('rv_60s', 'mean'))
            prior, prior_sets = {}, {}
            strata = Counter()
            previous = set()
            for wave, current in grouped.groupby(level='wave', sort=True):
                members = list(current.reset_index().itertuples(index=False))
                stock_set = frozenset(str(m.code) for m in members)
                boundary = wave * delta + offset < 0 or (wave + 1) * delta + offset > 300000
                sets.append([day, delta, offset, int(wave), boundary, len(stock_set),
                             prior_sets.get(stock_set, 0), len(previous & stock_set), len(previous | stock_set)])
                prior_sets[stock_set] = prior_sets.get(stock_set, 0) + 1
                previous = stock_set
                for member in members:
                    aggregates.append([day, delta, offset, int(wave), boundary, str(member.code), member.side,
                                       int(member.order_count), int(member.qty_sum), member.amount_limit, member.amount_mid])
                for left, right in combinations(members, 2):
                    if left.code == right.code:
                        continue
                    if left.code > right.code:
                        left, right = right, left
                    direction = left.side * 2 if left.side == right.side else 'BS'
                    for state in ('spread', 'depth', 'volume', 'rv10', 'rv60'):
                        strata[(direction, state, _bin(getattr(left, state)), _bin(getattr(right, state)))] += 1
                    for scale in ('qty_sum', 'amount_limit', 'amount_mid'):
                        a, b = float(getattr(left, scale)), float(getattr(right, scale))
                        ratio = a / b if np.isfinite(a) and np.isfinite(b) and a > 0 and b > 0 else np.nan
                        key = (left.code, right.code, left.side, right.side, scale)
                        if key not in prior:
                            prior[key] = RatioAccumulator()
                        prior[key].add(ratio, int(wave), boundary)
            for (sa, sb, side_a, side_b, scale), value in prior.items():
                count = max(0, value.valid_count - 1)
                direction = side_a * 2 if side_a == side_b else 'BS'
                rows.append([day, delta, offset, value.first_wave, bool(value.partial_count), str(sa), str(sb),
                    direction, side_a, side_b, scale, value.total / value.valid_count if value.valid_count else np.nan,
                    count, value.prior_total / count if count else np.nan,
                    value.change_total / count if count else np.nan, value.last_wave, value.observations,
                    value.valid_count, value.partial_count, value.minimum if value.valid_count else np.nan,
                    value.maximum if value.valid_count else np.nan])
            for (direction, state, left, right), count in strata.items():
                state_rows.append([day, delta, offset, direction, state, left, right, count])
    return {
        'repeated_scale_ratios': pd.DataFrame(rows, columns=['date', 'time_tolerance_ms', 'grid_offset_ms', 'wave',
            'partial_wave', 'stock_a', 'stock_b', 'side_relation', 'side_a', 'side_b', 'scale_definition',
            'ratio', 'prior_count', 'prior_mean_ratio', 'relative_change_from_prior', 'last_wave',
            'observation_count', 'valid_ratio_count', 'partial_wave_count', 'minimum_ratio', 'maximum_ratio']),
        'wave_sets': pd.DataFrame(sets, columns=['date', 'time_tolerance_ms', 'grid_offset_ms', 'wave',
            'partial_wave', 'stock_count', 'prior_set_count', 'intersection_previous', 'union_previous']),
        'wave_aggregates': pd.DataFrame(aggregates, columns=['date', 'time_tolerance_ms', 'grid_offset_ms', 'wave',
            'partial_wave', 'code', 'side', 'order_count', 'qty_sum', 'amount_limit', 'amount_mid']),
        'wave_state_stratification': pd.DataFrame(state_rows, columns=['date', 'time_tolerance_ms', 'grid_offset_ms',
            'side_relation', 'state', 'left_bin', 'right_bin', 'stock_pair_wave_count']),
    }


def amount_and_state_inventory(frame):
    """Exact observed amount support and separately labelled lot-rounding intervals."""
    rows, quality = [], []
    day = str(frame.date.iloc[0])[:10] if len(frame) else '2026-04-01'
    for scale in ('amount_limit', 'amount_mid'):
        data = frame.loc[np.isfinite(frame[scale]) & frame[scale].gt(0), ['code', 'qty', 'side', scale]].copy()
        data['amount_yuan'] = data[scale]
        data['price_yuan'] = data[scale] / data.qty
        data['qty_is_100'] = data.qty.eq(100)
        grouped = data.groupby(['amount_yuan', 'side'], as_index=False).agg(
            order_count=('qty', 'size'), stock_count=('code', 'nunique'),
            min_price_yuan=('price_yuan', 'min'), max_price_yuan=('price_yuan', 'max'),
            min_qty=('qty', 'min'), max_qty=('qty', 'max'), hundred_share_orders=('qty_is_100', 'sum'))
        grouped['date'], grouped['scale_definition'] = day, scale
        rows.append(grouped)
    for name in frame:
        if name.startswith(('q_volume_', 'q_depth_', 'amount_', 'rv_')):
            values = frame[name].to_numpy(float)
            quality.append([day, name, len(values), int(np.isfinite(values).sum()), int((~np.isfinite(values)).sum())])
    return {
        'amount_support': pd.concat(rows, ignore_index=True).loc[:, ['date', 'scale_definition', 'side', 'amount_yuan',
            'order_count', 'stock_count', 'min_price_yuan', 'max_price_yuan', 'min_qty', 'max_qty', 'hundred_share_orders']],
        'state_coverage': pd.DataFrame(quality, columns=['date', 'coordinate', 'order_count', 'valid_count', 'missing_count']),
    }


def analyze_day(frame, config=None, progress=None, workers=1, validated_input=False, table_sink=None, reference_sink=None):
    config = config or C33Config()
    progress = progress or (lambda name: None)
    from .c33_prepared import prepare_c33
    prepared = prepare_c33(frame, validated=validated_input)
    frame = prepared.frame
    progress('shared_numeric_layout_complete')
    if reference_sink is not None:
        reference_sink(verify_actual_subset(frame, config, prepared=prepared))
        progress('independent_real_subset_reference_complete')
    quantities, reference = quantity_count_reference(frame, prepared=prepared)
    reference_parts = []
    for direction, counts in reference.items():
        for k, delta in enumerate(config.time_tolerances_ms):
            reference_parts.append(pd.DataFrame(dict(qty=quantities, side_relation=direction,
                time_tolerance_ms=delta, pair_count=counts[:, k],
                order_count=np.bincount(prepared.quantity_ids[prepared.sides != 0 if direction == 'BS' else prepared.sides == (1 if direction == 'BB' else -1)], minlength=len(quantities)))))
    reference_table = pd.concat(reference_parts, ignore_index=True)
    if table_sink is not None:
        table_sink('quantity_count_reference', reference_table)
        if hasattr(table_sink, 'finish_table'):
            table_sink.finish_table('quantity_count_reference')
    progress('independent_quantity_reference_complete')
    progress('Q_T_quantity_start')
    from .c33_quantity_accel import summarize_quantity_pairs_compiled
    result = summarize_quantity_pairs_compiled(frame, workers=workers, prepared=prepared, engine='windows', table_sink=table_sink)
    progress('Q_T_quantity_complete')
    for direction, counts in reference.items():
        for k, delta in enumerate(config.time_tolerances_ms):
            actual = result['qty_pairs_exact']
            actual = actual.loc[actual.side_relation.eq(direction) & actual.time_tolerance_ms.eq(delta)].set_index('qty').reindex(quantities)
            if not np.array_equal(actual.pair_count.to_numpy(), counts[:, k]):
                raise ValueError('Q disagrees with the independent shared sliding-window kernel')
    if table_sink is not None:
        return _analyze_to_sink(frame, config, prepared, result, progress, table_sink, workers)
    result['quantity_count_reference'] = reference_table
    from .c33_continuous_accel import continuous_relations_compiled
    result.update(continuous_relations_compiled(frame, config, progress=progress, prepared=prepared))
    progress('L_A_T_continuous_complete')
    result['pair_recurrence'] = pd.concat([result['pair_recurrence'], result.pop('continuous_recurrence')], ignore_index=True)
    result['recurrence_gaps'] = pd.concat([result['recurrence_gaps'], result.pop('continuous_gaps')], ignore_index=True)
    result['state_stratification'] = pd.concat([result['state_stratification'], result.pop('quantity_state_stratification')], ignore_index=True)
    result['recurrence_state_stratification'] = pd.concat([result.pop('quantity_recurrence_states'), result.pop('continuous_recurrence_states')], ignore_index=True)
    result['recurrence_state_changes'] = pd.concat([result.pop('quantity_recurrence_changes'), result.pop('continuous_recurrence_changes')], ignore_index=True)
    from .c33_wave_accel import wave_relations_compiled
    result.update(wave_relations_compiled(frame, config, progress=progress))
    progress('W_wave_complete')
    result.update(amount_and_state_inventory(frame))
    progress('R_state_inventory_complete')
    validate_reductions(result)
    return result


def _analyze_to_sink(frame, config, prepared, quantity_tables, progress, sink, workers):
    from .c33_continuous_accel import continuous_relations_compiled
    from .c33_wave_accel import wave_relations_compiled
    core = {'quality': quantity_tables.pop('quality')}
    keep = {'qty_pairs_exact', 'stock_pair_incidence', 'pair_lag_bins', 'pair_minutes', 'scale_pair_distances'}
    aliases = {'quantity_state_stratification': 'state_stratification',
               'quantity_recurrence_states': 'recurrence_state_stratification',
               'quantity_recurrence_changes': 'recurrence_state_changes',
               'continuous_recurrence_changes': 'recurrence_state_changes',
               'continuous_recurrence': 'pair_recurrence', 'continuous_gaps': 'recurrence_gaps',
               'continuous_recurrence_states': 'recurrence_state_stratification'}
    def emit(tables):
        for source in list(tables):
            table = tables.pop(source)
            name = aliases.get(source, source)
            sink(name, table)
            if name in keep:
                core[name] = table
    emit(quantity_tables)
    emit(continuous_relations_compiled(frame, config, progress=progress, prepared=prepared, table_sink=sink, workers=workers))
    progress('L_A_T_continuous_complete')
    emit(wave_relations_compiled(frame, config, progress=progress, table_sink=sink, workers=workers, prepared=prepared))
    progress('W_wave_complete')
    emit(amount_and_state_inventory(frame))
    progress('R_state_inventory_complete')
    validate_reductions(core)
    return core


def validate_reductions(tables):
    q = tables['qty_pairs_exact']
    endpoints = tables['stock_pair_incidence']
    lags = tables['pair_lag_bins']
    minutes = tables['pair_minutes']
    for delta in (20, 100, 1000):
        n = int(q.loc[q.time_tolerance_ms.eq(delta), 'pair_count'].sum())
        if int(endpoints.loc[endpoints.time_tolerance_ms.eq(delta), 'pair_count'].sum()) != 2 * n:
            raise ValueError('stock endpoint conservation failed')
        if any(int(t.loc[t.time_tolerance_ms.eq(delta), 'pair_count'].sum()) != n for t in (lags, minutes)):
            raise ValueError('lag/minute conservation failed')
    continuous = tables['scale_pair_distances']
    if len(continuous):
        if not (continuous.same_qty_pairs + continuous.additional_pairs).eq(continuous.pair_count).all():
            raise ValueError('continuous overlap conservation failed')
        if not continuous[['lag_zero', 'lag_0_20', 'lag_20_100', 'lag_100_1000']].sum(axis=1).eq(continuous.pair_count).all():
            raise ValueError('continuous lag conservation failed')


def verify_actual_subset(frame, config=None, prepared=None):
    """Independent enumeration of a bounded real-data engineering sample."""
    config = config or C33Config()
    if prepared is None:
        pieces = []
        for _, stock in frame.groupby('code', sort=True):
            stock = stock.sort_values(['ts', 'seq'])
            pieces.append(stock.iloc[np.unique([0, len(stock) // 2, len(stock) - 1])])
            if len(pieces) == 16:
                break
        sample = pd.concat(pieces, ignore_index=True)
    else:
        order = prepared.pair_groups.stock_time_order
        boundaries = np.searchsorted(prepared.stocks[order], np.arange(min(16, len(prepared.stock_labels)) + 1))
        indices = []
        for start, end in zip(boundaries[:-1], boundaries[1:]):
            if end > start:
                indices.extend(order[np.unique([start, (start + end) // 2, end - 1])])
        sample = frame.iloc[indices].reset_index(drop=True)
    times = sample.ts.to_numpy(dtype='datetime64[ns]').astype(np.int64)
    stocks = sample.code.to_numpy()
    names = ['qty'] + [name for name in sample if name.startswith(('amount_', 'q_volume_', 'q_depth_'))]
    checked = []
    for name in names:
        values = sample[name].to_numpy()
        for delta in config.time_tolerances_ms:
            for tolerance in ((0,) if name == 'qty' else config.scale_tolerances_bps):
                expected = set()
                for i, j in combinations(range(len(sample)), 2):
                    a, b = values[i], values[j]
                    if stocks[i] == stocks[j] or abs(int(times[i]) - int(times[j])) > delta * 1_000_000:
                        continue
                    if not (np.isfinite(a) and np.isfinite(b) and a > 0 and b > 0):
                        continue
                    accepted = a == b if name == 'qty' else Fraction(float(max(a, b))) * 10000 <= Fraction(float(min(a, b))) * (10000 + tolerance)
                    if accepted:
                        expected.add((i, j))
                actual = {(int(i), int(j)) for a, b in iter_scale_pairs(times, stocks, values,
                    time_tolerance_ms=delta, tolerance_bps=tolerance, exact=name == 'qty') for i, j in zip(a, b)}
                if actual != expected:
                    raise ValueError(f'real subset relation mismatch: {name}/{delta}/{tolerance}')
                checked.append({'coordinate': name, 'time_tolerance_ms': delta,
                                'scale_tolerance_bps': tolerance, 'pair_count': len(actual)})
    native_checks = []
    if prepared is not None:
        from .c33_prepared import prepare_c33
        from .c33_quantity_accel import summarize_quantity_pairs_compiled
        from .c33_continuous_accel import continuous_relations_compiled
        from .c33_wave_accel import wave_relations_compiled
        sample_prepared = prepare_c33(sample, validated=True)
        expected = summarize_quantity_pairs(sample, config)
        actual = summarize_quantity_pairs_compiled(sample, prepared=sample_prepared, engine='windows')
        if expected.pop('quality') != actual.pop('quality'):
            raise ValueError('real subset native quantity quality mismatch')
        native_checks.extend(_compare_reference_tables(expected, actual))
        native_checks.extend(_compare_reference_tables(continuous_relations(sample, config),
            continuous_relations_compiled(sample, config, prepared=sample_prepared)))
        native_checks.extend(_compare_reference_tables(wave_relations(sample, config),
            wave_relations_compiled(sample, config, prepared=sample_prepared)))
    return {'scope': 'engineering reference only; full daily workload is unchanged',
            'orders': len(sample), 'stocks': int(sample.code.nunique()), 'correctness_passed': True,
            'comparisons': checked, 'native_table_comparisons': native_checks}


def _compare_reference_tables(expected, actual):
    if set(expected) != set(actual):
        raise ValueError('real subset native table inventory mismatch')
    checks = []
    for name, reference in expected.items():
        frames = []
        for value in (reference, actual[name]):
            value = value.astype({column: object for column in value.select_dtypes('category')})
            if name.endswith(('recurrence_states', 'recurrence_changes')) and len(value):
                measures = [column for column in value if column.endswith('occurrence_count')]
                keys = [column for column in value if column not in measures]
                value = value.groupby(keys, as_index=False, dropna=False)[measures].sum()
            keys = [column for column in value if not pd.api.types.is_float_dtype(value[column])]
            frames.append(value.sort_values(keys).reset_index(drop=True))
        left, right = frames
        floating = [column for column in reference if pd.api.types.is_float_dtype(reference[column])]
        exact = [column for column in reference if column not in floating]
        pd.testing.assert_frame_equal(left[exact], right[exact], check_dtype=False, check_exact=True, obj=name)
        pd.testing.assert_frame_equal(left[floating], right[floating], check_dtype=False, check_exact=False,
                                      rtol=1e-13, atol=1e-12, obj=name)
        checks.append({'table': name, 'rows': len(left), 'correctness_passed': True})
    return checks
