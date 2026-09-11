"""One numeric encoding and one time layout for all C3.3 consumers."""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
import numpy as np
import pandas as pd
from .c33_contract import validate_orders
from .cross_stock_prescreen import PairGroups, prepare_pair_groups
from .c33_quantity_accel import _state_bins


@dataclass(frozen=True)
class RelationUniverse:
    codes: tuple[str, ...]

    def __post_init__(self):
        codes = tuple(sorted(map(str, self.codes)))
        if len(set(codes)) != len(codes):
            raise ValueError('duplicate PIT member')
        object.__setattr__(self, 'codes', codes)

    @property
    def pair_count(self):
        return len(self.codes) * (len(self.codes) - 1) // 2

    @property
    def fingerprint(self):
        import hashlib
        import json
        return hashlib.sha256(json.dumps(self.codes, ensure_ascii=True).encode()).hexdigest()

    def blocks(self, block_size):
        if not isinstance(block_size, int) or isinstance(block_size, bool) or block_size < 1:
            raise ValueError('positive integer relation block size required')
        n = len(self.codes)
        rows = np.arange(n, dtype=np.int64)
        offsets = rows * (2 * n - rows - 1) // 2
        for start in range(0, self.pair_count, block_size):
            stop = min(self.pair_count, start + block_size)
            ids = np.arange(start, stop, dtype=np.int64)
            a = np.searchsorted(offsets, ids, side='right') - 1
            b = a + 1 + ids - offsets[a]
            yield start, stop, a, b


def validate_relation_receipts(universe, receipts, identity):
    required = {'schema', 'config_hash', 'date', 'input_hash', 'universe_hash'}
    if set(identity) != required or identity['universe_hash'] != universe.fingerprint:
        raise ValueError('relation receipt identity differs')
    cursor = 0
    for receipt in sorted(receipts, key=lambda row: row['start']):
        if (any(receipt.get(key) != identity[key] for key in required)
                or receipt.get('complete') is not True or receipt['start'] != cursor
                or not cursor < receipt['stop'] <= universe.pair_count):
            raise ValueError('incomplete, overlapping or incompatible relation receipt')
        cursor = receipt['stop']
    if cursor != universe.pair_count:
        raise ValueError('relation universe coverage incomplete')
    return dict(identity, theoretical_pair_count=universe.pair_count,
                covered_pair_count=cursor, complete=True)


@dataclass
class PreparedC33:
    frame: pd.DataFrame
    quality: dict
    day: str
    times: np.ndarray
    stocks: np.ndarray
    stock_labels: np.ndarray
    qty: np.ndarray
    quantity_values: np.ndarray
    quantity_ids: np.ndarray
    sides: np.ndarray
    time_order: np.ndarray
    state_names: list
    bin_names: list
    bins: np.ndarray
    pair_groups: PairGroups
    time_unit_ns: int

    @cached_property
    def amounts(self):
        from .c33_recurrence import amount_coordinates
        return amount_coordinates(self.frame)


def prepare_c33(orders, *, validated=False, universe=None, summary=False):
    if validated:
        frame = orders
        quality = dict(input_orders=len(frame), invalid_qty=0, unknown_side=int((~frame.side.isin(['B', 'S'])).sum()), duplicate_identity=0)
    else:
        frame, quality = validate_orders(orders)
    day = str(frame.date.iloc[0])[:10] if len(frame) else '2026-04-01'
    times = frame.ts.to_numpy(dtype='datetime64[ns]').astype(np.int64) - pd.Timestamp(day + ' 09:30').value
    stocks, labels = pd.factorize(frame.code, sort=True)
    if universe is not None:
        labels = np.asarray(universe.codes)
        stocks = pd.Index(labels).get_indexer(frame.code)
        if np.any(stocks < 0):
            raise ValueError('order stock is outside the accepted PIT universe')
    qty = frame.qty.to_numpy(np.int64)
    quantities, qids = np.unique(qty, return_inverse=True)
    sides = np.where(frame.side.eq('B'), 1, np.where(frame.side.eq('S'), -1, 0)).astype(np.int64)
    time_unit_ns = 10_000_000 if np.all(times % 10_000_000 == 0) else 1
    if time_unit_ns > 1:
        times = (times // time_unit_ns).astype(np.int32)
    time_order = np.argsort(times, kind='stable')
    groups = None if summary else prepare_pair_groups(qty, stocks, times, time_order=time_order)
    names, bin_names, bins = ([], [], np.empty((len(frame), 0), dtype=np.int64)) if summary else _state_bins(frame, include_history=True)
    return PreparedC33(frame, quality, day, times, stocks.astype(np.int64), np.asarray(labels.astype(str)), qty,
        quantities, qids.astype(np.int64), sides, time_order, names, bin_names, bins, groups, time_unit_ns)
