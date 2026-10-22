"""官方历史快照的有界字段投影，复用研究网关的锁、分页与时段保护。"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import re
import threading
from unittest.mock import patch

import pandas as pd

_PROJECTION_LOCK = threading.RLock()


@contextmanager
def external_gateway(day, columns, *, history, date_column, physical):
    from . import io as gateway, page_processing
    original_group = page_processing.group_code_page
    original_builder = gateway.build_select_sql
    def grouped(frame, codes):
        if history and not frame.empty:
            frame = frame.copy()
            frame['code'] = frame['code'].astype('string').str.split('.').str[0]
        return original_group(frame, codes)
    def sql(spec):
        if spec.table != 'snapshot' or spec.date != day or spec.code_range is None:
            raise ValueError('external snapshot requires the authorized single-day range')
        lo, hi = spec.code_range
        projection = ','.join('`'+physical.get(c, c)+'`' for c in spec.columns)
        if history:
            start = spec.data_time_intervals[0].start_inclusive
            end = spec.data_time_intervals[0].end_exclusive
            def clock(value):
                return int(str(value)[11:19].replace(':', ''))*1000
            return (f'SELECT {projection} FROM l2.official_snapshot_history_raw '
                f"WHERE `{date_column}` = '{day}' AND nescsecurityid >= '{lo}.SH' "
                f"AND nescsecurityid <= '{hi}.SH' AND mdtime >= {clock(start)} AND mdtime < {clock(end)}")
        return re.sub(r'\bdata_time\b', 'source_event_time', original_builder(spec))
    with _PROJECTION_LOCK, patch.dict(gateway.TABLE_COLUMNS, {'snapshot': tuple(columns)}), \
            patch.object(gateway, '_STRING_COLUMNS', gateway._STRING_COLUMNS | set(columns)), \
            patch.object(gateway, 'build_select_sql', sql), \
            patch.object(page_processing, 'group_code_page', grouped):
        yield


def load_sse_phase_codes(day, codes):
    """单日、股票区间分页读取 [09:30,09:35)，不在 SQL 中过滤阶段码。"""
    from .io import DataTimeInterval, StreamMetrics, load_table_code_range, validate_date, validate_codes
    from .query_plan import QueryPlan
    day = validate_date(day)
    codes = tuple(sorted(validate_codes(codes)))
    if any(not c.startswith(('600', '601', '603', '605', '688', '689')) for c in codes):
        raise ValueError('phase projection requires SSE A shares')
    columns = ('code', 'mdtime', 'tradingphasecode')
    frames, pages = [], []
    with external_gateway(day, columns, history=True, date_column='trade_date', physical={'code': 'nescsecurityid'}):
        plan = QueryPlan.for_research(day, codes, tables=('snapshot',), columns_by_table={'snapshot': columns},
            data_time_intervals_by_table={'snapshot': (DataTimeInterval(day+' 09:30:00', day+' 09:35:00'),)})
        for block in plan.code_range_blocks():
            offset, width = 0, 80
            while offset < len(block):
                selected = block[offset:offset+width]
                offset += len(selected)
                spec = plan.code_range_spec('snapshot', selected)
                metrics = StreamMetrics()
                parts = load_table_code_range(spec, arrow_threads=4, metrics=metrics)
                frames.extend(parts.values())
                pages.append(dict(code_range=spec.code_range, **asdict(metrics)))
                limits = [512, width*2]
                if metrics.bytes_read:
                    limits.append(int((48 << 20)*len(selected)/metrics.bytes_read))
                if metrics.read_rows:
                    limits.append(int(800000*len(selected)/metrics.read_rows))
                width = max(1, min(limits))
    result = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=columns)
    result = result.rename(columns={'code': 'nescsecurityid'})
    result['nescsecurityid'] = result.nescsecurityid.astype('string')+'.SH'
    return result, dict(source='l2.official_snapshot_history_raw', date=day, interval=['09:30:00', '09:35:00'],
        pages=pages, rows=len(result), codes=len(codes))
