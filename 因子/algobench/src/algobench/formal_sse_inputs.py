"""Complete SSE context from bounded research pages, held only in memory."""
from __future__ import annotations

from dataclasses import asdict
import time
import numpy as np
import pandas as pd

from .paths import ensure_reuse_paths
ensure_reuse_paths(prefer=True)
from snapshot.io import TABLE_COLUMNS
from snapshot.query_plan import QueryPlan, load_raw_day
from .formal_exactness import frame_exactness_identity,frame_exactness_identities
from .formal_sse_clock_native import has_strict_sequence

TABLES = ('order', 'trade', 'cancel')
COMPONENTS = ((600000,605999), (688000,689999))
FIELDS = {name:tuple(c for c in TABLE_COLUMNS[name] if c != 'received_time') for name in TABLES}


def stock_event_stream(order, trade, cancel, *, day, cutoff=None):
    """复用网关的稳定排序；截窗和保留首条去重保持相同事件次序。"""
    from snapshot.events import build_event_stream
    events = build_event_stream(order, trade, cancel)
    keep = events.ts.lt(cutoff if cutoff is not None else day+' 09:35:00')
    if not keep.all():
        events = events.loc[keep]
    if events.channel_no.nunique() != 1:
        raise ValueError('stock requires one certified channel')
    # 序号也参与去重。严格递增时，每条记录的去重键已经唯一。
    if not has_strict_sequence(events.seq.to_numpy()):
        events = events.drop_duplicates([name for name in events if name != 'received_ts'])
    events.index = pd.RangeIndex(len(events))
    events['event_pos'] = np.arange(len(events), dtype=np.int64)
    return events


def context_plan(day, *, page_density_history_path=None,workload_by_code=None,workload_target=.8):
    codes = tuple(f'{code:06}' for lower, upper in COMPONENTS for code in range(lower, upper+1))
    return QueryPlan.for_research(day, codes, tables=TABLES, columns_by_table=FIELDS,
        data_time_upper_bound=day+' 09:35:00',page_density_history_path=page_density_history_path,
        workload_by_code=workload_by_code,workload_target=workload_target)


def load_memory_day(day, *, maximum_bytes=None,page_density_history_path=None,workload_by_code=None,
                    workload_target=.8,arrow_threads=4,popen_factory=None,group_arrow_pages=False):
    """Keep non-PIT context securities for the native channel sequence clock."""
    telemetry = []
    started = time.perf_counter()
    options={}
    if page_density_history_path is not None:options['page_density_history_path']=page_density_history_path
    if workload_by_code is not None:options.update(workload_by_code=workload_by_code,workload_target=workload_target)
    plan=context_plan(day,**options)
    raw = load_raw_day(plan, arrow_threads=arrow_threads, telemetry_sink=telemetry.append,
        popen_factory=popen_factory, group_arrow_pages=group_arrow_pages)
    retained = raw.parent_retained_bytes()
    if maximum_bytes is not None and retained > maximum_bytes:
        raise ValueError('SSE memory day exceeds its admitted raw-input budget')
    return raw, dict(date=day, elapsed_seconds=time.perf_counter()-started,
        tables=[asdict(row) for row in telemetry], raw_three_table_persisted=False,
        raw_retained_bytes=retained)


def workload_page_hints(frame,model):
    """只用已签收的L1代理与非原始行遥测估计完整代码范围的页负载。"""
    proxy=pd.to_numeric(frame.num_trades,errors='raise').to_numpy(float)
    if (model['schema_version']!='sse-code-page-workload-v1' or not np.isfinite(proxy).all()
            or np.any(proxy<0) or frame.code.duplicated().any()):
        raise ValueError('page workload requires unique certified codes and finite nonnegative proxies')
    codes=frame.code.astype(str).tolist()
    load=np.zeros(len(codes))
    for table in TABLES:
        spec=model['tables'][table]
        ratios=np.array([spec['by_code'].get(code,spec['global_ratio']) for code in codes])
        rows=spec['floor_rows']+ratios*proxy
        load=np.maximum(load,rows/min(800_000,(48<<20)/spec['bytes_per_row']))
    if not np.isfinite(load).all() or np.any(load<0):
        raise ValueError('page workload model produced invalid load')
    return dict(zip(codes,load))


def iter_memory_days(days, *, prefetch=True, raw_memory_budget_bytes=16*1024**3):
    """Hold the current and next raw day within an explicitly split memory budget."""
    from snapshot.day_pipeline import prefetch_days
    if type(raw_memory_budget_bytes) is not int or raw_memory_budget_bytes <= 0:
        raise ValueError('SSE raw-memory budget must be a positive integer')
    per_day = raw_memory_budget_bytes // (2 if prefetch else 1)
    yield from prefetch_days(days, lambda day:load_memory_day(day, maximum_bytes=per_day), enabled=prefetch)


def load_verified_equity_indices(root, day, *, source_sha256, expected_identities):
    """Reuse certified derivative indices, including payload, code and source identity."""
    from pathlib import Path
    from .sse_channel_sequence import ChannelSequenceIndex, EQUITY_CLOCK
    if (set(expected_identities) != set(range(1,7)) or len(source_sha256) != 64
            or any(c not in '0123456789abcdef' for c in source_sha256)):
        raise ValueError('SSE index reuse requires six certified channels and a source SHA')
    result = {}
    for channel, expected in sorted(expected_identities.items()):
        if (expected['day'] != day or expected['channel_no'] != channel
                or expected['input_sha256'] != source_sha256
                or expected['completeness']['cutoff_exclusive'] != day+' 09:35:00'):
            raise ValueError('SSE index source, date, channel or cutoff differs')
        result[channel] = ChannelSequenceIndex.load(Path(root)/f'equity-{day}-channel-{channel}.npz',
            expected_identity=expected, expected_clock=EQUITY_CLOCK)
    return result


def normalized_native_codes(values):
    def normalize(value):
        return (value.decode() if isinstance(value,bytes) else str(value)).split('.')[0]
    if values.empty or values.isna().any():
        return values.map(normalize)
    positions,labels=pd.factorize(values,sort=False)
    if any(not isinstance(value,(str,bytes)) for value in labels):
        return values.map(normalize)
    codes=np.asarray([normalize(value) for value in labels],dtype=object)
    return pd.Series(codes[positions],index=values.index)


def _normalized_stock_fields(frame, fields, dtypes):
    if not set(fields).issubset(frame.columns):
        raise ValueError('SSE raw source is missing certified fields')
    result = frame.loc[:,list(fields)].copy()
    result['code'] = normalized_native_codes(result.code)
    for name in fields:
        before = result[name]
        if before.dtype==pd.api.types.pandas_dtype(dtypes[name]):
            continue
        converted = before.astype(dtypes[name])
        if not before.isna().equals(converted.isna()):
            raise ValueError('SSE dtype normalization changed a null mask')
        if getattr(converted.dtype, 'kind', None) in ('i','u','f'):
            numeric = pd.to_numeric(before, errors='raise')
            if not (numeric.eq(converted) | (numeric.isna() & converted.isna())).all():
                raise ValueError('SSE dtype normalization changed a numeric value')
        result[name] = converted
    return result


def _order_stock_rows(frame, fields):
    keys = [fields[0]] if fields and frame[fields[0]].is_unique else list(fields)
    return frame.sort_values(keys, kind='stable', na_position='last').reset_index(drop=True)


def normalized_stock_rows(frame, fields, dtypes):
    return _order_stock_rows(_normalized_stock_fields(frame, fields, dtypes), fields)


def stock_row_identity(frame, fields, dtypes):
    return frame_exactness_identity(normalized_stock_rows(frame, fields, dtypes))


def batch_stock_row_identities(frames, fields):
    """Share column hashes in bounded groups, retaining each stock's v1 identity."""
    result={}
    batch={}
    rows=0
    for code,frame in sorted(frames.items()):
        if batch and (len(batch)>=32 or rows+len(frame)>131_072):
            result.update(_batch_identity_group(batch,fields))
            batch={};rows=0
        batch[code]=frame;rows+=len(frame)
    result.update(_batch_identity_group(batch,fields))
    return result


def _batch_identity_group(frames,fields):
    if not frames:
        return {}
    schemas={tuple((name,str(frame[name].dtype)) for name in fields) for frame in frames.values()}
    if len(schemas)!=1:
        return {code:stock_row_identity(frame,fields,frame.dtypes.to_dict()) for code,frame in frames.items()}
    source=pd.concat(list(frames.values()),ignore_index=True)
    normalized = _normalized_stock_fields(source, fields, source.dtypes.to_dict())
    if fields and fields[0] == 'seq' and normalized.seq.dtype == np.dtype('int64'):
        sequences = normalized.seq.to_numpy()
        codes = normalized.code.to_numpy()
        positions = {}
        start = 0
        for code, frame in frames.items():
            stop = start + len(frame)
            if not np.all(codes[start:stop] == code) or not has_strict_sequence(sequences[start:stop]):
                break
            positions[code] = slice(start, stop)
            start = stop
        if len(positions) == len(frames):
            return frame_exactness_identities(normalized, {code:fields for code in frames}, row_positions=positions)
    normalized = _order_stock_rows(normalized, fields)
    positions={str(code):indices for code,indices in normalized.groupby('code',sort=False,dropna=False).indices.items()}
    if set(positions)!=set(frames) or any(len(positions[code])!=len(frame) for code,frame in frames.items()):
        return {code:stock_row_identity(frame,fields,frame.dtypes.to_dict()) for code,frame in frames.items()}
    return frame_exactness_identities(normalized,{code:fields for code in frames},row_positions=positions)
