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


class RelationDistribution:
    """Sparse exact frequencies with one market row and both stock endpoints."""
    def __init__(self, stock_count):
        self.stock_count = stock_count
        self.frequencies = {}
        self.totals = {}

    def frequency(self, metric, bins, a, b, valid=None):
        valid = np.ones(len(bins), dtype=bool) if valid is None else valid
        for bucket in np.unique(bins[valid]):
            selected = valid & (bins == bucket)
            key = (metric, int(bucket))
            counts = self.frequencies.setdefault(key, np.zeros(self.stock_count + 1, dtype=np.int64))
            counts[0] += int(selected.sum())
            counts[1:] += np.bincount(np.r_[a[selected], b[selected]], minlength=self.stock_count)

    def total(self, metric, values, a, b):
        values = np.asarray(values)
        valid = np.isfinite(values)
        kind = np.int64 if values.dtype.kind in 'biu' else np.float64
        if metric not in self.totals:
            self.totals[metric] = (np.zeros(self.stock_count + 1, dtype=kind), np.zeros(self.stock_count + 1, dtype=np.int64))
        sums, counts = self.totals[metric]
        sums[0] += values[valid].sum()
        counts[0] += int(valid.sum())
        np.add.at(sums, a[valid] + 1, values[valid])
        np.add.at(sums, b[valid] + 1, values[valid])
        counts[1:] += np.bincount(np.r_[a[valid], b[valid]], minlength=self.stock_count)

    def frame(self, codes, dimensions):
        rows = []
        labels = ['__market__', *codes]
        for (metric, bucket), values in sorted(self.frequencies.items()):
            if values[1:].sum() != 2 * values[0]:
                raise ValueError('relation frequency endpoint conservation failed')
            for stock in np.flatnonzero(values):
                rows.append((labels[stock], metric, bucket, int(values[stock]), None, None))
        for metric, (values, counts) in sorted(self.totals.items()):
            if counts[1:].sum() != 2 * counts[0] or not np.isclose(values[1:].sum(), 2 * values[0], rtol=1e-12, atol=1e-7):
                raise ValueError('relation aggregate endpoint conservation failed')
            for stock in range(len(labels)):
                integer = int(values[stock]) if values.dtype.kind in 'biu' else None
                floating = float(values[stock]) if values.dtype.kind == 'f' else None
                rows.append((labels[stock], metric, None, int(counts[stock]), integer, floating))
        frame = pd.DataFrame(rows, columns=['code', 'statistic', 'bin', 'relation_count', 'integer_sum', 'value_sum'])
        for key, position in (('bin', 2), ('integer_sum', 4)):
            frame[key] = pd.array([row[position] for row in rows], dtype='Int64')
        for key, value in dimensions.items():
            frame[key] = value
        return frame


def recurrence_distribution_update(reducers, integers, floats, eligible, a, b, time_unit_ns):
    for d, reducer in enumerate(reducers):
        v, f = integers[:, d], floats[:, d].copy()
        f[:, :2] *= time_unit_ns / 1e6
        reducer.frequency('occurrence_count', v[:, 1], a, b)
        reducer.frequency('anchor_minute_count', v[:, 2], a, b)
        for metric, values in [('pair_count', v[:, 0]), ('occurrences', v[:, 1]), ('cross_minute_repeated', v[:, 4]),
                               ('eligible_relations', eligible[:, d].astype(np.int64)), ('positive_relations', (v[:, 0] > 0).astype(np.int64)),
                               ('eligible_zero_relations', (eligible[:, d] & (v[:, 0] == 0)).astype(np.int64)),
                               ('ineligible_relations', (~eligible[:, d]).astype(np.int64))]:
            reducer.total(metric, values, a, b)
        fraction = np.divide(v[:, 3], v[:, 0], out=np.full(len(v), np.nan), where=v[:, 0] > 0)
        reducer.frequency('max_occurrence_pair_fraction', np.searchsorted([0., .1, .25, .5, .75, 1.], fraction, side='left'), a, b, np.isfinite(fraction))
        reducer.frequency('mean_gap_ms', np.searchsorted([0, 100, 200, 500, 1000, 2000, 5000, 10000, 60000, 300000], f[:, 0], side='left'), a, b, np.isfinite(f[:, 0]))
        for k, metric in enumerate(('mean_gap_ms', 'gap_std_ms', 'gap_cv')):
            reducer.total(metric, f[:, k], a, b)


def wave_distribution_update(reducers, counts, stats, eligible, a, b):
    edges = [0., .01, .025, .05, .1, .25, .5, 1., np.inf]
    for d in range(4):
        for coordinate in range(3):
            reducer = reducers[d][coordinate]
            v, f, e = counts[:, d, coordinate], stats[:, d, coordinate], eligible[:, d, coordinate]
            reducer.frequency('common_wave_count', v[:, 0], a, b)
            reducer.frequency('minute_count', v[:, 1], a, b)
            for metric, values in [('eligible_relations', e.astype(np.int64)), ('positive_relations', (v[:, 0] > 0).astype(np.int64)),
                                   ('eligible_zero_relations', (e & (v[:, 0] == 0)).astype(np.int64)),
                                   ('ineligible_relations', (~e).astype(np.int64))]:
                reducer.total(metric, values, a, b)
            for k, metric in enumerate(('log_ratio_mean', 'log_ratio_std', 'adjacent_log_change', 'adjacent_wave_gap_seconds')):
                reducer.total(metric, f[:, k], a, b)
                if k in (1, 2):
                    reducer.frequency(metric, np.searchsorted(edges, f[:, k], side='left'), a, b, np.isfinite(f[:, k]))


def _integer_group_sum(groups, values, size):
    output = np.zeros(size, dtype=np.int64)
    np.add.at(output, groups, values)
    return output


def _direction_counts(sides, degree, prior, direction):
    if direction < 2:
        mask = sides == (1 if direction == 0 else -1)
        return np.where(mask, degree[:, direction], 0), np.where(mask, prior[:, direction], 0), mask
    index = (sides == 1).astype(np.int64)
    rows = np.arange(len(sides))
    return degree[rows, index], prior[rows, index], sides != 0


def _order_coverage_tables(prepared, degree, prior, eligible, dimensions):
    p, rows, states, sections, summaries = prepared, [], [], [], []
    stock_count = len(p.stock_labels)
    activity = np.bincount(p.stocks, minlength=stock_count)
    activity_order = np.lexsort((p.stock_labels, activity))
    groups = np.empty(stock_count, dtype=np.int64)
    groups[activity_order] = np.arange(stock_count) * 5 // max(1, stock_count)
    state_arrays = []
    if 'spread_bps' in p.frame:
        values = p.frame.spread_bps.to_numpy(float)
        bins = np.searchsorted([0., 5., 10., 20.], values, side='left')
        bins[values < 0] = -2
        bins[~np.isfinite(values)] = -1
        state_arrays.append(('spread_bps', bins))
    if 'volume_10000ms' in p.frame:
        values = p.frame.volume_10000ms.to_numpy(float)
        bins = np.searchsorted([0., 1000., 10000., 100000.], values, side='left')
        bins[p.frame.history_10000ms.to_numpy(float) < 10.] = -1
        state_arrays.append(('prior_volume_10s', bins))
    for d, label in enumerate(('BB', 'SS', 'BS')):
        degrees, earlier, side_valid = _direction_counts(p.sides, degree, prior, d)
        valid = eligible & side_valid
        hit = degrees > 0
        denominators = np.bincount(p.stocks[valid], minlength=stock_count)
        all_orders = np.bincount(p.stocks[side_valid], minlength=stock_count)
        participants = np.bincount(p.stocks[hit], minlength=stock_count)
        endpoints = _integer_group_sum(p.stocks, degrees, stock_count)
        if int(degrees.sum()) != 2 * int(earlier.sum()) or np.any(hit & ~valid):
            raise ValueError('order coverage or pair endpoint conservation failed')
        for s, code in enumerate(p.stock_labels):
            rows.append((code, label, int(all_orders[s]), int(denominators[s]), int(participants[s]),
                         int(endpoints[s]), participants[s] / denominators[s] if denominators[s] else np.nan))
        summaries.append((label, int(side_valid.sum()), int(valid.sum()), int(earlier.sum()), int(hit.sum()), int(np.count_nonzero(participants))))
        for state, bins in state_arrays:
            for bucket in np.unique(bins):
                selected = bins == bucket
                denominator, participating = int((selected & valid).sum()), int((selected & hit).sum())
                states.append((label, state, int(bucket), denominator, participating,
                               len(np.unique(p.stocks[selected & valid])), len(np.unique(p.stocks[selected & hit])),
                               participating / denominator if denominator else np.nan))
        rates = np.divide(participants, denominators, out=np.full(stock_count, np.nan), where=denominators > 0)
        for group in [-1, *range(5)]:
            members = np.ones(stock_count, dtype=bool) if group == -1 else groups == group
            observed = rates[members & np.isfinite(rates)]
            quantiles = np.quantile(observed, [.1, .25, .5, .75, .9]) if len(observed) else [np.nan] * 5
            sections.append((label, group, int(members.sum()), len(observed),
                int(activity[members].min()) if members.any() else 0, int(activity[members].max()) if members.any() else 0,
                np.mean(observed == 0) if len(observed) else np.nan, np.mean(observed == 1) if len(observed) else np.nan, *quantiles))
    tables = {
        'stock_coverage': pd.DataFrame(rows, columns=['code', 'side_relation', 'all_known_orders', 'eligible_orders', 'participating_orders', 'pair_endpoints', 'participation_rate']),
        'state_summary': pd.DataFrame(states, columns=['side_relation', 'state', 'bin', 'eligible_orders', 'participating_orders', 'eligible_stocks', 'participating_stocks', 'participation_rate']),
        'cross_section_summary': pd.DataFrame(sections, columns=['side_relation', 'activity_group', 'member_stocks', 'effective_stocks', 'min_order_count', 'max_order_count', 'zero_rate_fraction', 'one_rate_fraction', 'p10', 'p25', 'p50', 'p75', 'p90']),
        'market_coverage': pd.DataFrame(summaries, columns=['side_relation', 'all_known_orders', 'eligible_orders', 'pair_count', 'participating_orders', 'participating_stocks'])}
    for table in tables.values():
        for key, value in dimensions.items():
            table[key] = value
    return tables


def _quantity_distribution(prepared, degree, prior, delta):
    p, parts = prepared, []
    nq = len(p.quantity_values)
    for d, label in enumerate(('BB', 'SS', 'BS')):
        degrees, earlier, valid = _direction_counts(p.sides, degree, prior, d)
        denominator = np.bincount(p.quantity_ids[valid], minlength=nq)
        hit = degrees > 0
        participants = np.bincount(p.quantity_ids[hit], minlength=nq)
        pairs = _integer_group_sum(p.quantity_ids, earlier, nq)
        distinct = np.unique(p.quantity_ids[hit] * max(1, len(p.stock_labels)) + p.stocks[hit])
        stocks = np.bincount(distinct // max(1, len(p.stock_labels)), minlength=nq)
        base = pd.DataFrame({'qty': p.quantity_values, 'eligible_orders': denominator,
                             'participating_orders': participants, 'pair_count': pairs, 'participating_stocks': stocks})
        minute = p.times // (60_000_000_000 // p.time_unit_ns)
        for k in range(5):
            base[f'minute_{k}_pairs'] = _integer_group_sum(p.quantity_ids, np.where(minute == k, earlier, 0), nq)
        buckets = np.searchsorted([0, 1, 2, 4, 9, 19, 49, 99], degrees, side='left')
        for k in range(9):
            base[f'degree_bin_{k}_orders'] = np.bincount(p.quantity_ids[valid & (buckets == k)], minlength=nq)
        base['side_relation'], base['time_tolerance_ms'] = label, delta
        base['quantity_group'] = 'exact'
        extras = []
        for group, mask in [('100', p.quantity_values == 100), ('non100', p.quantity_values != 100)]:
            row = {key: int(base.loc[mask, key].sum()) for key in base if key not in ('qty', 'side_relation', 'time_tolerance_ms', 'quantity_group', 'participating_stocks')}
            order_mask = p.qty == 100 if group == '100' else p.qty != 100
            row.update(qty=0, side_relation=label, time_tolerance_ms=delta, quantity_group=group,
                       participating_stocks=len(np.unique(p.stocks[hit & order_mask])))
            extras.append(row)
        parts.extend([base, pd.DataFrame(extras)])
    return pd.concat(parts, ignore_index=True)


def analyze_market_day(frame, config, *, codes, workers=1, block_size=4096,
                       table_sink=None, progress=None, validated_input=False, admission=None, wave_workers=None,
                       checkpoint_root=None, market_workers=None):
    """Execute the v2 full-universe summary contract with bounded relation blocks."""
    from concurrent.futures import ThreadPoolExecutor
    from .c33_contract import C33SummaryConfig
    from .c33_prepared import RelationUniverse, prepare_c33, validate_relation_receipts
    from .c33_quantity_windows import full_market_quantity_counts, count_group_layout
    from .c33_continuous_accel import full_market_scale_counts
    from .c33_recurrence import relation_count_layout, recurrence_relation_block
    from .c33_wave_accel import full_market_wave_layout, wave_relation_block
    from .c33_table_sink import value_digest
    import pyarrow as pa
    if not isinstance(config, C33SummaryConfig):
        raise ValueError('full-market summary requires the registered v2 contract')
    universe = RelationUniverse(tuple(codes))
    p = prepare_c33(frame, validated=validated_input, universe=universe, summary=True)
    frame = p.frame
    required = {'q_volume_10s', 'q_opposite_depth5', 'amount_limit', 'amount_mid',
                'spread_bps', 'volume_10000ms', 'history_10000ms'}
    if not required.issubset(frame):
        raise ValueError(f'missing v2 state columns: {sorted(required - set(frame))}')
    tables = defaultdict(list)
    def emit(name, table, **dimensions):
        for key, value in dict(date=p.day, schema=config.schema_version, config_hash=config.fingerprint,
                               scope=config.scope, **dimensions).items():
            table[key] = value
        if table_sink is None:
            tables[name].append(table)
        else:
            table_sink(name, table)
    def checkpoint(name):
        if progress is not None:
            progress(name)
    def coverage(degree, prior, eligible, dimensions):
        values = _order_coverage_tables(p, degree, prior, eligible, dimensions)
        for name in ('stock_coverage', 'state_summary', 'cross_section_summary'):
            emit(name, values[name])
        return values['market_coverage']
    known = p.sides != 0
    expected_pair_totals = {}
    layouts = [count_group_layout(p.times, key, known) for key in
               (p.quantity_ids, p.quantity_ids * max(1, len(codes)) + p.stocks)]
    quantity_tables = []
    previous_prior = None
    for delta in (0, *config.time_tolerances_ms):
        degrees, prior = full_market_quantity_counts(p.times, p.stocks, p.qty, p.sides,
                                                     delta * 1_000_000 // p.time_unit_ns, layouts=layouts)
        distribution = _quantity_distribution(p, degrees, prior, delta)
        if delta == 0:
            previous_prior = distribution[['pair_count']].to_numpy().ravel()
            zero = previous_prior.copy()
            continue
        distribution['lag_bin_0_pairs'] = zero
        current = distribution.pair_count.to_numpy()
        incremental = current - previous_prior
        for k in range(1, 4):
            if k == (1 if delta == 20 else 2 if delta == 100 else 3):
                distribution[f'lag_bin_{k}_pairs'] = incremental
            elif quantity_tables:
                distribution[f'lag_bin_{k}_pairs'] = quantity_tables[-1][f'lag_bin_{k}_pairs'].to_numpy()
            else:
                distribution[f'lag_bin_{k}_pairs'] = 0
        previous_prior = current.copy()
        quantity_tables.append(distribution)
        market = coverage(degrees, prior, known, dict(mechanism='Q', coordinate='qty', time_tolerance_ms=delta))
        if delta == 100:
            expected_pair_totals['qty'] = market.pair_count.to_numpy()
    emit('quantity_summary', pd.concat(quantity_tables, ignore_index=True))
    del degrees, prior, layouts, quantity_tables
    checkpoint('Q_full_market')
    coordinates = ('q_volume_10s', 'q_opposite_depth5', 'amount_limit', 'amount_mid')
    market_workers = market_workers or workers
    for coordinate in coordinates:
        values = frame[coordinate].to_numpy(float)
        eligible = known & np.isfinite(values) & (values > 0)
        mechanism = 'L' if coordinate.startswith('q_') else 'A'
        dimensions = dict(mechanism=mechanism, coordinate=coordinate, time_tolerance_ms=100)
        previous, distance_counts = np.zeros(3, dtype=np.int64), []
        for tolerance in (100, 250, 500):
            degrees, prior = full_market_scale_counts(p.times, p.stocks, p.qty, p.sides, values,
                                                       100_000_000 // p.time_unit_ns, tolerance,
                                                       workers=market_workers if admission is None else admission(market_workers))
            pairs = np.array([_direction_counts(p.sides, degrees, prior, d)[1].sum() for d in range(3)], dtype=np.int64)
            distance_counts.append(pairs - previous)
            previous = pairs
        summary = coverage(degrees, prior, eligible, dimensions)
        expected_pair_totals[coordinate] = summary.pair_count.to_numpy()
        for k, counts in enumerate(distance_counts):
            summary[f'distance_bin_{k}_pairs'] = counts
        minute = p.times // (60_000_000_000 // p.time_unit_ns)
        for k in range(5):
            summary[f'minute_{k}_pairs'] = [int(_direction_counts(p.sides, degrees, prior, d)[1][minute == k].sum()) for d in range(3)]
        summary['different_qty_pairs'] = pd.array([None] * 3, dtype='Int64')
        summary['different_qty_participating_orders'] = pd.array([None] * 3, dtype='Int64')
        summary['both_100_pairs'] = pd.array([None] * 3, dtype='Int64')
        if mechanism == 'A':
            other_degree, other_prior = full_market_scale_counts(p.times, p.stocks, p.qty, p.sides, values,
                100_000_000 // p.time_unit_ns, 500, different_qty=True,
                workers=market_workers if admission is None else admission(market_workers))
            summary['different_qty_pairs'] = pd.array([int(_direction_counts(p.sides, other_degree, other_prior, d)[1].sum()) for d in range(3)], dtype='Int64')
            summary['different_qty_participating_orders'] = pd.array([int((_direction_counts(p.sides, other_degree, other_prior, d)[0] > 0).sum()) for d in range(3)], dtype='Int64')
            coverage(other_degree, other_prior, eligible, dict(dimensions, coordinate=coordinate + '_different_qty'))
            hundred_degree, hundred_prior = full_market_scale_counts(p.times, p.stocks, p.qty, p.sides,
                np.where(p.qty == 100, values, np.nan), 100_000_000 // p.time_unit_ns, 500,
                workers=market_workers if admission is None else admission(market_workers))
            summary['both_100_pairs'] = pd.array([int(_direction_counts(p.sides, hundred_degree, hundred_prior, d)[1].sum()) for d in range(3)], dtype='Int64')
        emit('continuous_summary', summary)
        if mechanism == 'A':
            bins = np.searchsorted([0., 1000., 3000., 10000., 30000., 100000., 300000., 1000000., np.inf], values, side='right') - 1
            bins[~np.isfinite(values) | (values <= 0)] = -1
            rows = []
            for d, side in ((1, 'B'), (-1, 'S'), (0, 'unknown')):
                for bucket in range(-1, 8):
                    rows.append((side, bucket, int(((p.sides == d) & (bins == bucket)).sum())))
            emit('amount_distribution', pd.DataFrame(rows, columns=['side', 'bin', 'order_count']), coordinate=coordinate)
        checkpoint(coordinate + '_full_market')
    input_hash = value_digest(pa.Table.from_pandas(frame, preserve_index=False))
    identity = dict(schema=config.schema_version, config_hash=config.fingerprint, date=p.day,
                    input_hash=input_hash, universe_hash=universe.fingerprint)
    emit('relation_universe', pd.DataFrame({'code': universe.codes, 'stock_index': np.arange(len(codes)),
                                          'universe_hash': universe.fingerprint, 'theoretical_pair_count': universe.pair_count}))
    coverage_receipts = []
    def execute_blocks(function, checkpoint_name):
        from .c33_day_state import reusable_relation_block, commit_relation_block
        def compute(start, stop, a, b):
            block_identity = dict(identity, computation=checkpoint_name)
            if checkpoint_root is not None:
                path = checkpoint_root / checkpoint_name
                restored = reusable_relation_block(path, identity=block_identity, start=start, stop=stop)
                if restored is not None:
                    return restored
            result = function(a, b)
            if checkpoint_root is not None:
                commit_relation_block(path, identity=block_identity, start=start, stop=stop, arrays=result)
            return result
        # Limit queued numeric work to one batch so memory does not grow with pair count.
        iterator = iter(universe.blocks(block_size))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            while True:
                batch = []
                effective = workers if admission is None else admission(workers)
                for _ in range(effective):
                    item = next(iterator, None)
                    if item is None:
                        break
                    start, stop, a, b = item
                    batch.append((start, stop, a, b, pool.submit(compute, start, stop, a, b)))
                if not batch:
                    break
                for start, stop, a, b, future in batch:
                    yield start, stop, a, b, future.result()
    for coordinate in ('qty', *coordinates):
        values = p.qty if coordinate == 'qty' else frame[coordinate].to_numpy(float)
        layout = relation_count_layout(p.times, p.stocks, p.sides, values, len(codes))
        reducers = [RelationDistribution(len(codes)) for _ in range(3)]
        receipts = []
        def compute(a, b):
            return recurrence_relation_block(p.times, p.sides, values, *layout, a, b,
                100_000_000 // p.time_unit_ns, 60_000_000_000 // p.time_unit_ns, coordinate == 'qty')
        for start, stop, a, b, result in execute_blocks(compute, 'T_' + coordinate):
            recurrence_distribution_update(reducers, *result, a, b, p.time_unit_ns)
            receipts.append(dict(identity, start=start, stop=stop, complete=True))
        coverage_receipts.append(dict(validate_relation_receipts(universe, receipts, identity), module='T', coordinate=coordinate))
        actual_pairs = np.array([reducer.totals['pair_count'][0][0] if 'pair_count' in reducer.totals else 0
                                 for reducer in reducers], dtype=np.int64)
        if not np.array_equal(actual_pairs, expected_pair_totals[coordinate]):
            raise ValueError(f'complete relation pair counts differ from market counts: {coordinate}')
        for direction, reducer in zip(('BB', 'SS', 'BS'), reducers):
            emit('recurrence_summary', reducer.frame(universe.codes, dict(mechanism='T', coordinate=coordinate, side_relation=direction)))
        checkpoint('T_' + coordinate)
    counts, quantities, scales = full_market_wave_layout(p.times, p.stocks, p.sides, p.qty, p.amounts,
                                                         len(codes), 1_000_000_000 // p.time_unit_ns)
    wave_rows = []
    for d, direction in enumerate(('B', 'S')):
        for second in range(300):
            for k, coordinate in enumerate(('qty', 'amount_limit', 'amount_mid')):
                values = scales[:, d, second, k]
                valid = np.isfinite(values) & (values > 0)
                total = values[valid].sum()
                wave_rows.append((direction, second, coordinate, int(np.count_nonzero(counts[:, d, second])),
                    int(valid.sum()), int(counts[:, d, second].sum()), int(quantities[:, d, second].sum()),
                    total, values[valid].max() / total if total > 0 else np.nan,
                    np.square(values[valid] / total).sum() if total > 0 else np.nan))
    emit('wave_summary', pd.DataFrame(wave_rows, columns=['side', 'second', 'coordinate', 'active_stocks', 'valid_scale_stocks', 'order_count', 'qty_sum', 'scale_sum', 'max_stock_share', 'hhi']))
    reducers = [[RelationDistribution(len(codes)) for _ in range(3)] for _ in range(4)]
    workers = wave_workers or workers
    receipts = []
    for start, stop, a, b, result in execute_blocks(lambda a, b: wave_relation_block(scales, a, b), 'W'):
        wave_distribution_update(reducers, *result, a, b)
        receipts.append(dict(identity, start=start, stop=stop, complete=True))
    coverage_receipts.append(dict(validate_relation_receipts(universe, receipts, identity), module='W', coordinate='all_three'))
    for d, direction in enumerate(('BB', 'SS', 'BS_ab', 'BS_ba')):
        for k, coordinate in enumerate(('qty', 'amount_limit', 'amount_mid')):
            emit('ratio_summary', reducers[d][k].frame(universe.codes, dict(mechanism='W', coordinate=coordinate, side_relation=direction)))
    emit('relation_coverage', pd.DataFrame(coverage_receipts))
    checkpoint('W_R_full_market')
    return {name: pd.concat(parts, ignore_index=True) for name, parts in tables.items()}


def verify_market_actual_subset(frame):
    from .c33_prepared import prepare_c33
    from .c33_quantity_windows import full_market_quantity_counts
    from .c33_continuous_accel import full_market_scale_counts
    selected = frame.groupby('code', sort=True).head(20)
    selected = selected.loc[selected.code.isin(sorted(selected.code.unique())[:4])].reset_index(drop=True)
    p = prepare_c33(selected, summary=True)
    checks = []
    for coordinate in ('qty', 'q_volume_10s', 'q_opposite_depth5', 'amount_limit', 'amount_mid'):
        x = p.qty if coordinate == 'qty' else selected[coordinate].to_numpy(float)
        for delta in ((20, 100, 1000) if coordinate == 'qty' else (100,)):
            if coordinate == 'qty':
                degree, prior = full_market_quantity_counts(p.times, p.stocks, p.qty, p.sides, delta * 1_000_000 // p.time_unit_ns)
            else:
                degree, prior = full_market_scale_counts(p.times, p.stocks, p.qty, p.sides, x, delta * 1_000_000 // p.time_unit_ns, 500)
            expected = np.zeros_like(degree)
            pairs = 0
            for i, j in combinations(range(len(p.times)), 2):
                if p.stocks[i] == p.stocks[j] or not p.sides[i] or not p.sides[j] or abs(int(p.times[i]) - int(p.times[j])) * p.time_unit_ns > delta * 1_000_000:
                    continue
                if coordinate == 'qty':
                    match = x[i] == x[j]
                else:
                    match = (np.isfinite(x[i]) and np.isfinite(x[j]) and min(x[i], x[j]) > 0
                             and Fraction(float(max(x[i], x[j]))) * 10000 <= Fraction(float(min(x[i], x[j]))) * 10500)
                if match:
                    expected[i, int(p.sides[j] == -1)] += 1
                    expected[j, int(p.sides[i] == -1)] += 1
                    pairs += 1
            if not np.array_equal(expected, degree) or int(prior.sum()) != pairs:
                raise ValueError('v2 real subset differs from independent enumeration')
            checks.append(dict(coordinate=coordinate, delta_ms=delta, pair_count=pairs))
    return dict(rows=len(selected), stocks=int(selected.code.nunique()), passed=True, checks=checks)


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
    if config is not None and config.schema_version != 'c33-complete-prescreen-v1':
        raise ValueError('v2 requires analyze_market_day with the explicit complete PIT universe')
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
