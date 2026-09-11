"""Exact descriptive C3.3 relations over a single accepted stock universe."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from fractions import Fraction
import hashlib
import json

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class C33Config:
    modules: tuple[str, ...] = ('Q', 'T', 'L', 'A', 'W', 'R')
    time_tolerances_ms: tuple[int, ...] = (20, 100, 1000)
    scale_tolerances_bps: tuple[int, ...] = (100, 250, 500, 1000)
    state_lags_ms: tuple[int, ...] = (0, 20, 100)
    trade_windows_ms: tuple[int, ...] = (1000, 10000)
    volatility_windows_s: tuple[int, ...] = (10, 60)
    benchmark_date: str = '2026-04-01'
    schema_version: str = 'c33-complete-prescreen-v1'
    mode: str = 'actual_only'
    interpretation: str = 'descriptive_only'
    block_size: int = 65536

    def __post_init__(self):
        fixed = {'modules': ('Q', 'T', 'L', 'A', 'W', 'R'),
                 'time_tolerances_ms': (20, 100, 1000),
                 'scale_tolerances_bps': (100, 250, 500, 1000),
                 'state_lags_ms': (0, 20, 100), 'trade_windows_ms': (1000, 10000),
                 'volatility_windows_s': (10, 60)}
        if any(getattr(self, key) != value for key, value in fixed.items()):
            raise ValueError('C33 requires all six modules and the complete frozen parameter grid')
        if self.mode != 'actual_only' or self.interpretation != 'descriptive_only' or self.block_size < 1:
            raise ValueError('invalid C33 analysis contract')
        if self.benchmark_date != '2026-04-01' or self.schema_version != 'c33-complete-prescreen-v1':
            raise ValueError('invalid C33 benchmark or schema')

    @property
    def fingerprint(self):
        value = asdict(self)
        value.pop('block_size')
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class C33SummaryConfig:
    schema_version: str = 'c33-full-market-summary-v2'
    modules: tuple[str, ...] = ('Q', 'T', 'L', 'A', 'W', 'R')
    benchmark_date: str = '2026-04-01'
    scope: str = 'full_market'
    mode: str = 'actual_only'
    interpretation: str = 'descriptive_only'
    randomizations: int = 0
    time_tolerances_ms: tuple[int, ...] = (20, 100, 1000)
    scale_tolerances_bps: tuple[int, ...] = (500,)
    state_lags_ms: tuple[int, ...] = (0,)
    trade_windows_ms: tuple[int, ...] = (10000,)
    volatility_windows_s: tuple[int, ...] = ()
    relation_time_ms: int = 100
    wave_ms: int = 1000
    performance_target_seconds: float = 60.

    def __post_init__(self):
        for name, field in self.__dataclass_fields__.items():
            if getattr(self, name) != field.default:
                raise ValueError(f'C33 v2 frozen contract differs: {name}')

    @property
    def fingerprint(self):
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class C33RuntimeConfig:
    schema_version: str = 'c33-runtime-v2'
    cpu_limit: float = 16.
    query_threads: int = 3
    replay_workers: int = 13
    market_workers: int = 16
    relation_workers: int = 16
    wave_workers: int = 16
    internal_threads: int = 1
    relation_block_size: int = 4096
    input_queue_stocks: int = 4
    input_queue_bytes: int = 2147483648
    publication_workers: int = 4
    publication_pending_bytes: int = 1073741824
    parquet_part_bytes: int = 67108864
    row_group_size: int = 131072
    admission_limit_bytes: int = 96636764160
    worker_workspace_bytes: int = 536870912

    def __post_init__(self):
        import math
        if self.schema_version != 'c33-runtime-v2' or self.internal_threads != 1:
            raise ValueError('unsupported C33 runtime or internal thread mode')
        if not math.isfinite(self.cpu_limit) or self.cpu_limit <= 0:
            raise ValueError('positive finite CPU limit required')
        for key in self.__dataclass_fields__:
            if key not in ('schema_version', 'cpu_limit') and (type(getattr(self, key)) is not int or getattr(self, key) < 1):
                raise ValueError(f'positive integer runtime field required: {key}')
        capacity = max(1, int(self.cpu_limit))
        # 单核或分数 quota 由 guard 统一限速，查询与一个回放进程交替使用 CPU。
        input_demand = max(self.replay_workers, self.query_threads) if capacity == 1 else self.replay_workers + self.query_threads
        if self.query_threads not in (1, 2, 3) or max(self.market_workers, self.relation_workers, self.wave_workers, input_demand) > capacity:
            raise ValueError('stage CPU demand exceeds configured boundary')
        if self.admission_limit_bytes > 90 * 1024**3:
            raise ValueError('admission limit must retain at least 10 GiB inside guard')
        if (2 * self.publication_pending_bytes + self.parquet_part_bytes + self.input_queue_bytes
                + self.worker_workspace_bytes * max(self.relation_workers, self.wave_workers, self.replay_workers) >= self.admission_limit_bytes):
            raise ValueError('runtime buffers exceed memory admission')

    @property
    def fingerprint(self):
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()


def load_c33_runtime_config(path):
    import yaml
    from pathlib import Path
    value = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    if not isinstance(value, dict) or set(value) != set(C33RuntimeConfig.__dataclass_fields__):
        raise ValueError('C33 runtime configuration fields differ')
    return C33RuntimeConfig(**value)


def load_c33_config(path):
    import yaml
    from pathlib import Path
    value = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('C33 configuration must be a mapping')
    if value.get('schema_version') == 'c33-full-market-summary-v2':
        fields = C33SummaryConfig.__dataclass_fields__
        if set(value) != set(fields):
            raise ValueError('C33 v2 configuration fields differ')
        for key, field in fields.items():
            if isinstance(field.default, tuple):
                value[key] = tuple(value[key])
        return C33SummaryConfig(**value)
    if value.get('schema_version') != 'c33-complete-prescreen-v1':
        raise ValueError('unknown C33 schema version')
    keys = ('modules', 'time_tolerances_ms', 'scale_tolerances_bps', 'state_lags_ms',
            'trade_windows_ms', 'volatility_windows_s')
    config = C33Config(**{key: tuple(value[key]) for key in keys},
                       benchmark_date=value['benchmark_date'], schema_version=value['schema_version'],
                       mode=value['analysis_mode'], interpretation=value['interpretation'])
    if value['window'] != {'start_inclusive': '09:30:00', 'end_exclusive': '09:35:00'}:
        raise ValueError('C33 time window differs from the frozen contract')
    if value['performance']['full_business_process_seconds'] != 30.:
        raise ValueError('C33 complete process gate must be 30 seconds')
    return config


def validate_orders(frame: pd.DataFrame):
    required = {'date', 'code', 'channel_no', 'order_id', 'seq', 'ts', 'qty', 'side'}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f'missing order columns: {sorted(missing)}')
    if frame.duplicated(['date', 'code', 'channel_no', 'order_id']).any():
        raise ValueError('duplicate order identity')
    result = frame.copy()
    result['ts'] = pd.to_datetime(result.ts, errors='raise')
    if result.ts.isna().any() or result.date.nunique() > 1:
        raise ValueError('requires one valid trading date')
    if not result.empty:
        start = pd.Timestamp(str(result.date.iloc[0])[:10]) + pd.Timedelta(hours=9, minutes=30)
        if not (result.ts.ge(start) & result.ts.lt(start + pd.Timedelta(minutes=5))).all():
            raise ValueError('orders outside [09:30,09:35)')
    qty = pd.to_numeric(result.qty, errors='coerce')
    valid = qty.notna() & np.isfinite(qty) & qty.gt(0) & qty.lt(2**63)
    valid &= qty.eq(np.floor(qty))
    quality = {'input_orders': len(result), 'invalid_qty': int((~valid).sum()),
               'unknown_side': int((~result.side.isin(['B', 'S'])).sum()),
               'duplicate_identity': 0}
    result = result.loc[valid].copy()
    result['qty'] = qty.loc[valid].astype(np.int64)
    if (len(result) and int(result.qty.max()) * len(result) > np.iinfo(np.int64).max
            and sum(map(int, result.qty)) > np.iinfo(np.int64).max):
        raise ValueError('integer quantity aggregation overflow')
    return result.reset_index(drop=True), quality


def _within_scale(a, b, tolerance_bps):
    lo, hi = np.minimum(a, b), np.maximum(a, b)
    lhs, rhs = hi * 10000., lo * (10000 + tolerance_bps)
    result = lhs <= rhs
    boundary = np.abs(lhs - rhs) <= np.maximum(np.abs(lhs), np.abs(rhs)) * 8 * np.finfo(float).eps
    for pos in np.flatnonzero(boundary):
        result[pos] = (Fraction(float(hi[pos])) * 10000
                       <= Fraction(float(lo[pos])) * (10000 + tolerance_bps))
    return result


def iter_scale_pairs(ts_ns, stocks, values, *, time_tolerance_ms, tolerance_bps,
                     block_size=65536, exact=False):
    """Yield bounded pair blocks, retaining every unordered cross-stock relation.

    Time sorting defines traversal only; returned identities refer to input rows.
    Boundary comparisons use exact binary-value rational arithmetic.
    """
    ts = np.asarray(ts_ns, dtype=np.int64)
    stock = np.asarray(stocks)
    x = np.asarray(values)
    if len(ts) != len(stock) or len(ts) != len(x) or block_size < 1:
        raise ValueError('pair arrays or block size are invalid')
    if time_tolerance_ms not in (20, 100, 1000) or tolerance_bps < 0:
        raise ValueError('unsupported pair tolerance')
    eligible = np.flatnonzero(np.isfinite(x) & (x > 0))
    traversal = eligible[np.argsort(ts[eligible], kind='stable')]
    if exact:
        traversal = traversal[np.argsort(x[traversal], kind='stable')]
        boundaries = np.r_[0, np.flatnonzero(np.diff(x[traversal]) != 0) + 1, len(traversal)]
    else:
        boundaries = np.array([0, len(traversal)])
    delta = int(time_tolerance_ms) * 1_000_000
    for left, right in zip(boundaries[:-1], boundaries[1:]):
        group = traversal[left:right]
        times = ts[group]
        for k in range(len(group)):
            beginning = int(np.searchsorted(times, int(times[k]) - delta, side='left'))
            i = group[k]
            for first in range(beginning, k, block_size):
                js = group[first:min(k, first + block_size)]
                mask = stock[js] != stock[i]
                if not exact:
                    mask &= _within_scale(np.full(len(js), x[i], dtype=float),
                                          x[js].astype(float), tolerance_bps)
                js = js[mask]
                if len(js):
                    yield np.minimum(i, js), np.maximum(i, js)


def anchored_occurrences(times, delta):
    values = np.asarray(times, dtype=np.int64)
    if delta < 0 or (len(values) > 1 and np.any(values[1:] < values[:-1])):
        raise ValueError('occurrences require nondecreasing times and nonnegative delta')
    result = np.empty(len(values), dtype=np.int64)
    anchor, group = None, -1
    for i, t in enumerate(values):
        if anchor is None or int(t) - anchor > delta:
            anchor, group = int(t), group + 1
        result[i] = group
    return result


class RecurrenceAccumulator:
    """Sufficient statistics for one relation, in nondecreasing later-hit time."""
    __slots__ = ('delta', 'anchor', 'last_time', 'pairs', 'occurrences', 'mass',
                 'maximum_mass', 'minute_mask', 'gaps', 'state_counts', 'ratio_sum',
                 'scale_sum', 'minimum_ratio', 'maximum_ratio', 'minimum_scale', 'maximum_scale',
                 'last_states', 'state_changes', 'state_comparisons', 'anchor_amount_profile')

    def __init__(self, delta):
        self.delta = delta
        self.anchor = self.last_time = -1
        self.pairs = self.occurrences = self.mass = self.maximum_mass = self.minute_mask = 0
        self.gaps, self.state_counts = Counter(), Counter()
        self.ratio_sum = self.scale_sum = 0.
        self.minimum_ratio = self.minimum_scale = np.inf
        self.maximum_ratio = self.maximum_scale = -np.inf
        self.last_states, self.state_changes, self.state_comparisons = {}, Counter(), Counter()
        self.anchor_amount_profile = [np.inf, -np.inf, 0, np.inf, -np.inf, 0]

    def _finish_occurrence(self):
        if self.mass:
            self.maximum_mass = max(self.maximum_mass, self.mass)
            self.minimum_ratio = min(self.minimum_ratio, self.ratio_sum / self.mass)
            self.maximum_ratio = max(self.maximum_ratio, self.ratio_sum / self.mass)
            self.minimum_scale = min(self.minimum_scale, self.scale_sum / self.mass)
            self.maximum_scale = max(self.maximum_scale, self.scale_sum / self.mass)

    def add(self, later, *, ratio=1., scale=1., states=(), amounts=()):
        if later < self.last_time:
            raise ValueError('recurrence hits must be ordered by later timestamp')
        if not self.occurrences or later - self.anchor > self.delta:
            self._finish_occurrence()
            for state, left, right in states:
                if state in self.last_states:
                    key = (state, left, right)
                    self.state_comparisons[key] += 1
                    self.state_changes[key] += int(self.last_states[state] != (left, right))
                self.last_states[state] = (left, right)
            for coordinate, (a, b) in enumerate(amounts):
                if np.isfinite(a) and np.isfinite(b) and a > 0 and b > 0:
                    start, value = coordinate * 3, a / b
                    self.anchor_amount_profile[start] = min(self.anchor_amount_profile[start], value)
                    self.anchor_amount_profile[start + 1] = max(self.anchor_amount_profile[start + 1], value)
                    self.anchor_amount_profile[start + 2] += 1
            if self.occurrences:
                self.gaps[later - self.anchor] += 1
            self.anchor = later
            self.occurrences += 1
            self.mass, self.ratio_sum, self.scale_sum = 0, 0., 0.
            self.state_counts.update(states)
        self.last_time = later
        self.pairs += 1
        self.mass += 1
        self.ratio_sum += ratio
        self.scale_sum += scale
        self.minute_mask |= 1 << (later // 60_000_000_000)

    def summary(self):
        self._finish_occurrence()
        n = sum(self.gaps.values())
        return [self.pairs, self.occurrences, self.minute_mask.bit_count(), self.maximum_mass,
                sum(gap * count for gap, count in self.gaps.items()) / n if n else np.nan]

    def anchor_summary(self):
        values = self.anchor_amount_profile
        return [value if i % 3 == 2 or values[i // 3 * 3 + 2] else np.nan for i, value in enumerate(values)]


def wave_membership(elapsed_ns, width_ms, offset_ms):
    return (np.asarray(elapsed_ns, dtype=np.int64) - int(offset_ms * 1_000_000)) // (width_ms * 1_000_000)


def prior_ratio_observations(ratios):
    values = np.asarray(ratios, dtype=float)
    reference = np.full(len(values), np.nan)
    if len(values) > 1:
        reference[1:] = np.cumsum(values[:-1]) / np.arange(1, len(values))
    return reference


PAIR_KEYS = ['date', 'mechanism', 'scale_definition', 'scale_tolerance_bps', 'time_tolerance_ms', 'side_relation']
Q_COLUMNS = PAIR_KEYS + ['qty', 'pair_count', 'participating_orders', 'stock_count', 'composition_share', 'order_count']


def quantity_count_reference(frame, *, prepared=None):
    """Independent count kernel sharing validated integer encodings and sort indices."""
    from .cross_stock_prescreen import _pair_count_kernel
    if prepared is None:
        from .c33_prepared import prepare_c33
        prepared = prepare_c33(frame)
    quantities, q, t, stock = prepared.quantity_values, prepared.qty, prepared.times, prepared.stocks
    groups, sides = prepared.pair_groups, prepared.sides
    matrices = {}
    for direction in ('BB', 'SS', 'ALL'):
        eligible = sides != 0 if direction == 'ALL' else sides == (1 if direction == 'BB' else -1)
        qt = groups.quantity_order[eligible[groups.quantity_order]]
        qst = groups.stock_order[eligible[groups.stock_order]]
        matrices[direction] = _pair_count_kernel(q[qt], t[qt], q[qst], stock[qst], t[qst], quantities,
            np.array([20_000_000, 100_000_000, 1_000_000_000], dtype=np.int64) // prepared.time_unit_ns)
    matrices['BS'] = matrices.pop('ALL') - matrices['BB'] - matrices['SS']
    return quantities, matrices


def _frame(rows, columns):
    return pd.DataFrame(rows, columns=columns)


def summarize_quantity_pairs(orders, config=None):
    from .c33_recurrence import amount_coordinates, ANCHOR_AMOUNT_COLUMNS, STATE_CHANGE_COLUMNS
    config = config or C33Config()
    frame, quality = validate_orders(orders)
    amounts = amount_coordinates(frame)
    changes = []
    inventory = frame.groupby('qty').size().rename('order_count').reset_index()
    side = frame.side.to_numpy()
    qty = frame.qty.to_numpy(np.int64)
    stock = frame.code.to_numpy()
    ts = frame.ts.to_numpy(dtype='datetime64[ns]').astype(np.int64)
    day = str(frame.date.iloc[0])[:10] if len(frame) else config.benchmark_date
    start = pd.Timestamp(day + ' 09:30').value
    qrows, erows, lrows, mrows, hrows, rrows, srows, grows, tstates = [], [], [], [], [], [], [], [], []
    state_columns = [name for name in ('spread_0ms', 'depth_0ms', 'volume_1000ms', 'rv_10s', 'rv_60s') if name in frame]
    def state_bin(v):
        return 'missing' if not np.isfinite(v) else 'zero_or_negative' if v <= 0 else f'10^{int(np.floor(np.log10(v)))}'
    state_values = {name: [state_bin(v) for v in frame[name]] for name in state_columns}
    for delta in config.time_tolerances_ms:
        counts, endpoints, minutes, lags = Counter(), Counter(), Counter(), Counter()
        participants, degrees, relations = defaultdict(set), Counter(), {}
        state_counts = Counter()
        for a, b in iter_scale_pairs(ts, stock, qty, time_tolerance_ms=delta,
                                    tolerance_bps=0, exact=True, block_size=config.block_size):
            for i, j in zip(a, b):
                if side[i] not in ('B', 'S') or side[j] not in ('B', 'S'):
                    continue
                direction = side[i] * 2 if side[i] == side[j] else 'BS'
                key = (int(qty[i]), direction)
                counts[key] += 1
                participants[key].update((int(i), int(j)))
                endpoints[(stock[i], direction)] += 1
                endpoints[(stock[j], direction)] += 1
                degrees[(int(i), direction)] += 1
                degrees[(int(j), direction)] += 1
                later = max(int(ts[i]), int(ts[j])) - start
                minutes[(*key, later // 60_000_000_000)] += 1
                lag = abs(int(ts[i]) - int(ts[j]))
                lag_bin = 0 if lag == 0 else 1 if lag <= 20_000_000 else 2 if lag <= 100_000_000 else 3
                lags[(*key, lag_bin)] += 1
                sa, sb = sorted((str(stock[i]), str(stock[j])))
                left, right = (i, j) if stock[i] < stock[j] else (j, i)
                relation_key = (sa, sb, *key)
                if relation_key not in relations:
                    relations[relation_key] = RecurrenceAccumulator(delta * 1_000_000)
                relations[relation_key].add(later, scale=float(qty[i]),
                    amounts=zip(amounts[left], amounts[right]),
                    states=tuple((name, labels[left], labels[right]) for name, labels in state_values.items()))
                for state, labels in state_values.items():
                    left, right = (i, j) if stock[i] < stock[j] else (j, i)
                    state_counts[(direction, state, labels[left], labels[right])] += 1
        totals = {direction: sum(n for (_, d), n in counts.items() if d == direction) for direction in ('BB', 'SS', 'BS')}
        for q in inventory.qty:
            for direction in ('BB', 'SS', 'BS'):
                key = (int(q), direction)
                p = participants[key]
                base = [day, 'Q', 'qty', 0, delta, direction]
                qrows.append(base + [int(q), counts[key], len(p), len({stock[i] for i in p}),
                                      counts[key] / totals[direction] if totals[direction] else 0.,
                                      int(((qty == q) & (np.isin(side, ['B', 'S']) if direction == 'BS' else side == direction[0])).sum())])
                for minute in range(5):
                    mrows.append(base + [int(q), minute, minutes[(*key, minute)]])
                for lag_bin in range(4):
                    lrows.append(base + [int(q), lag_bin, lags[(*key, lag_bin)]])
        stock_participants = Counter((stock[i], d) for i, d in degrees)
        for code in sorted(set(stock)):
            for direction in ('BB', 'SS', 'BS'):
                n = stock_participants[(code, direction)]
                erows.append([day, 'Q', 'qty', 0, delta, direction, code, endpoints[(code, direction)], n])
        for (direction, degree), n in Counter((d, degree) for (_, d), degree in degrees.items()).items():
            hrows.append([day, delta, direction, degree, n])
        for direction in ('BB', 'SS', 'BS'):
            eligible_count = sum(s in ('B', 'S') if direction == 'BS' else s == direction[0] for s in side)
            hrows.append([day, delta, direction, 0, eligible_count - sum(n for (code, d), n in stock_participants.items() if d == direction)])
        for (sa, sb, q, direction), relation in relations.items():
            for interval, n in relation.gaps.items():
                grows.append([day, 'Q', 'qty', 0, delta, direction, sa, sb, q, interval, n])
            for (state, left, right), n in relation.state_counts.items():
                tstates.append([day, 'Q', 'qty', 0, delta, direction, state, left, right, n])
            for key, n in relation.state_comparisons.items():
                changes.append([day, 'Q', 'qty', 0, delta, direction, *key, relation.state_changes[key], n])
            rrows.append([day, 'Q', 'qty', 0, delta, direction, sa, sb, q, *relation.summary(),
                          1., 1., float(q), float(q), *relation.anchor_summary()])
        for (direction, state, left, right), n in state_counts.items():
            srows.append([day, 'Q', 'qty', 0, delta, direction, state, left, right, n])
    return {
        'quality': quality,
        'quantity_inventory': inventory,
        'qty_pairs_exact': _frame(qrows, Q_COLUMNS),
        'stock_pair_incidence': _frame(erows, PAIR_KEYS + ['code', 'pair_count', 'participating_orders']),
        'pair_lag_bins': _frame(lrows, PAIR_KEYS + ['qty', 'lag_bin', 'pair_count']),
        'pair_minutes': _frame(mrows, PAIR_KEYS + ['qty', 'minute', 'pair_count']),
        'order_pair_degree': _frame(hrows, ['date', 'time_tolerance_ms', 'side_relation', 'degree', 'order_count']),
        'pair_recurrence': _frame(rrows, PAIR_KEYS + ['stock_a', 'stock_b', 'qty', 'pair_count',
                                  'occurrence_count', 'minute_count', 'max_occurrence_pairs', 'mean_gap_ns',
                                  'min_occurrence_qty_ratio', 'max_occurrence_qty_ratio', 'min_occurrence_scale', 'max_occurrence_scale',
                                  *ANCHOR_AMOUNT_COLUMNS]),
        'quantity_state_stratification': _frame(srows, PAIR_KEYS + ['state', 'left_bin', 'right_bin', 'pair_count']),
        'recurrence_gaps': _frame(grows, PAIR_KEYS + ['stock_a', 'stock_b', 'qty', 'gap_ns', 'gap_count']),
        'quantity_recurrence_states': _frame(tstates, PAIR_KEYS + ['state', 'left_bin', 'right_bin', 'occurrence_count']),
        'quantity_recurrence_changes': _frame(changes, PAIR_KEYS + STATE_CHANGE_COLUMNS),
    }
