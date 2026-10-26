"""Complete SSE context from bounded research pages, held only in memory."""
from __future__ import annotations

from dataclasses import asdict
import time
import pandas as pd

from .paths import ensure_reuse_paths
ensure_reuse_paths(prefer=True)
from snapshot.io import TABLE_COLUMNS
from snapshot.query_plan import QueryPlan, load_raw_day
from .formal_exactness import frame_exactness_identity

TABLES = ('order', 'trade', 'cancel')
COMPONENTS = ((600000,605999), (688000,689999))
FIELDS = {name:tuple(c for c in TABLE_COLUMNS[name] if c != 'received_time') for name in TABLES}


def context_plan(day):
    codes = tuple(f'{code:06}' for lower, upper in COMPONENTS for code in range(lower, upper+1))
    return QueryPlan.for_research(day, codes, tables=TABLES, columns_by_table=FIELDS,
        data_time_upper_bound=day+' 09:35:00')


def load_memory_day(day):
    """Keep non-PIT context securities for the native channel sequence clock."""
    telemetry = []
    started = time.perf_counter()
    raw = load_raw_day(context_plan(day), arrow_threads=4, telemetry_sink=telemetry.append)
    return raw, dict(date=day, elapsed_seconds=time.perf_counter()-started,
        tables=[asdict(row) for row in telemetry], raw_three_table_persisted=False)


def normalized_stock_rows(frame, fields, dtypes):
    if not set(fields).issubset(frame.columns):
        raise ValueError('SSE raw source is missing certified fields')
    result = frame.loc[:,list(fields)].copy()
    result['code'] = result.code.map(lambda value:(value.decode() if isinstance(value,bytes) else str(value)).split('.')[0])
    for name in fields:
        before = result[name]
        converted = before.astype(dtypes[name])
        if not before.isna().equals(converted.isna()):
            raise ValueError('SSE dtype normalization changed a null mask')
        if getattr(converted.dtype, 'kind', None) in ('i','u','f'):
            numeric = pd.to_numeric(before, errors='raise')
            if not (numeric.eq(converted) | (numeric.isna() & converted.isna())).all():
                raise ValueError('SSE dtype normalization changed a numeric value')
        result[name] = converted
    return result.sort_values(list(fields), kind='stable', na_position='last').reset_index(drop=True)


def stock_row_identity(frame, fields, dtypes):
    return frame_exactness_identity(normalized_stock_rows(frame, fields, dtypes))
