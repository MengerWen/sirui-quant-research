"""One numeric encoding and one time layout for all C3.3 consumers."""
from __future__ import annotations

from dataclasses import dataclass
import numpy as np
import pandas as pd
from .c33_contract import validate_orders
from .c33_quantity_accel import _state_bins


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


def prepare_c33(orders, *, validated=False):
    if validated:
        frame = orders
        quality = dict(input_orders=len(frame), invalid_qty=0, unknown_side=int((~frame.side.isin(['B', 'S'])).sum()), duplicate_identity=0)
    else:
        frame, quality = validate_orders(orders)
    day = str(frame.date.iloc[0])[:10] if len(frame) else '2026-04-01'
    times = frame.ts.to_numpy(dtype='datetime64[ns]').astype(np.int64) - pd.Timestamp(day + ' 09:30').value
    stocks, labels = pd.factorize(frame.code, sort=True)
    qty = frame.qty.to_numpy(np.int64)
    quantities, qids = np.unique(qty, return_inverse=True)
    sides = np.where(frame.side.eq('B'), 1, np.where(frame.side.eq('S'), -1, 0)).astype(np.int64)
    names, bin_names, bins = _state_bins(frame, include_history=True)
    return PreparedC33(frame, quality, day, times, stocks.astype(np.int64), np.asarray(labels.astype(str)), qty,
        quantities, qids.astype(np.int64), sides, np.argsort(times, kind='stable'), names, bin_names, bins)
