"""Estimate extraction priority from accepted same-day activity, without SQL scans."""
from dataclasses import dataclass
import hashlib
import json

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class HeavyStockPriority:
    enabled: bool = False
    maximum_codes: int = 16
    minimum_daily_trades: int = 100_000

    def __post_init__(self):
        if (type(self.enabled) is not bool or type(self.maximum_codes) is not int
                or not 1 <= self.maximum_codes <= 32 or type(self.minimum_daily_trades) is not int
                or self.minimum_daily_trades < 0):
            raise ValueError('invalid automatic heavy-stock priority limits')


def rank_heavy_stocks(frame, codes, settings):
    """Daily trades proxy message activity; actual buffered raw rows refine dispatch."""
    values = frame.loc[frame.code.astype(str).isin(codes), ['code', 'num_trades']].copy()
    values['code'] = values.code.astype(str)
    if values.code.duplicated().any():
        raise ValueError('automatic stock priority requires unique daily stock rows')
    values['num_trades'] = pd.to_numeric(values.num_trades, errors='coerce')
    values = values.loc[np.isfinite(values.num_trades) & (values.num_trades >= 0)]
    canonical = values.sort_values('code', kind='stable')
    inputs = [dict(code=row.code, num_trades=float(row.num_trades)) for row in canonical.itertuples(index=False)]
    ordered = values.loc[values.num_trades >= settings.minimum_daily_trades].sort_values(
        ['num_trades', 'code'], ascending=[False, True], kind='stable').head(settings.maximum_codes)
    return dict(schema_version='automatic-heavy-stock-priority-v1',
        estimator='accepted_same_day_num_trades_descending',
        refinement='scheduler_buffered_input_rows_descending',
        input_sha256=hashlib.sha256(json.dumps(inputs, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
        observed_codes=len(values), missing_codes=sorted(set(codes)-set(values.code)),
        priority_codes=ordered.code.tolist(),
        selected=[dict(code=row.code, num_trades=float(row.num_trades)) for row in ordered.itertuples(index=False)])


def automatic_stock_priority(cfg, day, codes, settings):
    from .formal_reference import _read_l1_dataset, _date_series
    frame = _read_l1_dataset(cfg, 'daily_price', required_columns=('code', 'date', 'num_trades'),
        start_date=day, end_date=day)
    frame['code'] = frame.code.astype('string').str.zfill(6)
    frame['date'] = _date_series(frame.date)
    return {'date':day, **rank_heavy_stocks(frame.loc[frame.date.eq(day)], codes, settings)}
