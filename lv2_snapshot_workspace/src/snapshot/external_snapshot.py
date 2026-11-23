"""官方历史快照的有界字段投影，复用研究网关的锁、分页与时段保护。"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import json
import re
import threading
from unittest.mock import patch

import pandas as pd

_PROJECTION_LOCK = threading.RLock()


def event_time_sql(spec, rules):
    """按已核实的时间来源与入库批次选择原生时钟窗口。"""
    from algobench.factor_candidates_gap import TIME_BASES
    from .native_query_sql import query_library, render_snapshot_event_time

    if spec.table!='snapshot' or spec.code_range is None or not rules:
        raise ValueError('single-day snapshot range and verified clocks required')
    clocks = []
    for key,hours in rules.items():
        basis,run_id=key.split('|',1)
        if basis not in TIME_BASES or not re.fullmatch(r'[A-Za-z0-9_-]+',run_id) or hours not in (0,8):
            raise ValueError('unverified native clock mapping')
        clocks.append((basis,run_id,hours))
    library = query_library()
    if library is not None:
        return render_snapshot_event_time(library,spec,clocks)
    lo,hi=spec.code_range;branches=[];known=[]
    for basis,run_id,hours in clocks:
        identity=f"(source_time_basis = '{basis}' AND run_id = '{run_id}')";known.append(identity)
        ranges=[]
        for interval in spec.data_time_intervals:
            start=str(pd.Timestamp(interval.start_inclusive)+pd.Timedelta(hours=hours))
            end=str(pd.Timestamp(interval.end_exclusive)+pd.Timedelta(hours=hours))
            ranges.append(f"(source_event_time >= '{start}' AND source_event_time < '{end}')")
        branches.append(f"({identity} AND ({' OR '.join(ranges)}))")
    branches.append(f"(source_time_basis IS NULL OR run_id IS NULL OR NOT ({' OR '.join(known)}))")
    return (f"SELECT {','.join(spec.columns)} FROM l2.snapshot WHERE date = '{spec.date}' "
        f"AND code >= '{lo}' AND code <= '{hi}' AND ({' OR '.join(branches)})")


@contextmanager
def external_gateway(day, columns, *, history, date_column, physical, clock_rules=None):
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
        if history:
            from .native_query_sql import query_library, render_history_snapshot

            library = query_library()
            if library is not None:
                return render_history_snapshot(library, spec, date_column, physical)
            projection = ','.join('`'+physical.get(c, c)+'`' for c in spec.columns)
            start = spec.data_time_intervals[0].start_inclusive
            end = spec.data_time_intervals[0].end_exclusive
            def clock(value):
                return int(str(value)[11:19].replace(':', ''))*1000
            return (f'SELECT {projection} FROM l2.official_snapshot_history_raw '
                f"WHERE `{date_column}` = '{day}' AND nescsecurityid >= '{lo}.SH' "
                f"AND nescsecurityid <= '{hi}.SH' AND mdtime >= {clock(start)} AND mdtime < {clock(end)}")
        if clock_rules is not None:return event_time_sql(spec,clock_rules)
        return re.sub(r'\bdata_time\b', 'source_event_time', original_builder(spec))
    with _PROJECTION_LOCK, patch.dict(gateway.TABLE_COLUMNS, {'snapshot': tuple(columns)}), \
            patch.object(gateway, '_STRING_COLUMNS', gateway._STRING_COLUMNS | set(columns)), \
            patch.object(gateway, 'build_select_sql', sql), \
            patch.object(page_processing, 'group_code_page', grouped):
        yield


def _load_phase_projection(day, codes, columns, *, history, clock_rules=None):
    from .io import DataTimeInterval, StreamMetrics, load_table_code_range
    from .query_plan import QueryPlan
    frames, pages = [], []
    with external_gateway(day, columns, history=history,
            date_column='trade_date' if history else 'date',
            physical={'code': 'nescsecurityid'} if history else {},clock_rules=clock_rules):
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
    return (pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=columns)), pages


def project_current_sse_phases(frame, day, *, clock_rules=None):
    """投影已登记来源的真实阶段；3表示连续交易，0是本地非连续排除哨兵。"""
    if clock_rules is not None and not frame.empty:
        from algobench.factor_candidates_gap import normalized_snapshots
        frame=normalized_snapshots(frame,clock_rules)
    rows=[]
    for row in frame.itertuples(index=False):
        stamp=pd.Timestamp(row.source_event_time)
        if pd.isna(stamp) or stamp.strftime('%Y-%m-%d')!=day or stamp.microsecond%1000:
            raise ValueError('当前沪市阶段源的日期或毫秒时间身份不一致')
        decoded=json.loads(row.decoded_json)
        if (row.mapping_status=='SSE_HEAD_V2_FULL_STOCK'
                and row.schema_version=='disk-snapshot-import/v1'
                and row.source_time_basis=='DISK_SSE_BUSINESS_DATETIME_SECONDS'):
            if stamp.microsecond:raise ValueError('磁盘沪市阶段源的秒时间身份不一致')
            phase=decoded.get('trading_phase')
        elif (row.mapping_status=='SSE72_EMPIRICAL_V1' and row.schema_version=='native-snapshot-v1'
                and row.source_time_basis=='SSE_VENDOR_RECEIVE_DATE_PLUS_HHMMSS'):
            raw=decoded.get('RAW',{})
            if (stamp.microsecond or decoded.get('mapping')!=row.mapping_status or decoded.get('classification')!='stock'
                    or raw.get('securityID')!=row.code or raw.get('exchangeID')!='1'
                    or str(raw.get('timeStamp'))!=str(int(stamp.strftime('%H%M%S')))):
                raise ValueError('原生沪市阶段源的股票或业务时间身份不一致')
            phase=raw.get('phase')
        elif (row.mapping_status=='mapped_rebuild_completeness_unproven'
                and row.schema_version=='zt-xtp736-primary-20261016-v1'
                and row.source_time_basis=='xtp_data_time;receiver_unavailable'):
            sdk=decoded.get('sdk',{})
            expected_time=stamp.strftime('%Y%m%d%H%M%S')+f'{stamp.microsecond//1000:03d}'
            if (sdk.get('ticker')!=row.code or sdk.get('exchange_id')!=1
                    or str(sdk.get('data_time'))!=expected_time):
                raise ValueError('XTP沪市阶段源的股票或业务时间身份不一致')
            phase=sdk.get('ticker_status')
        else:
            raise ValueError('当前沪市阶段源的布局或时间来源未登记')
        if (not isinstance(phase,str) or not 1<=len(phase)<=8 or phase[0] not in 'SCTBEPMNDU'
                or any(c not in '01 ' for c in phase[1:4]) or phase[4:].strip()):
            raise ValueError('当前沪市阶段源缺少明确的交易阶段')
        clock=(stamp.hour*10000+stamp.minute*100+stamp.second)*1000+stamp.microsecond//1000
        rows.append((row.code,clock,3 if phase[0]=='T' else 0))
    return pd.DataFrame(rows,columns=('code','mdtime','tradingphasecode'))


def load_sse_phase_codes(day, codes, *, current_snapshot_fallback=False, clock_rules=None):
    """单日、股票区间分页读取 [09:30,09:35)，不在 SQL 中过滤阶段码。"""
    from .io import validate_date, validate_codes
    day = validate_date(day)
    codes = tuple(sorted(validate_codes(codes)))
    if any(not c.startswith(('600', '601', '603', '605', '688', '689')) for c in codes):
        raise ValueError('phase projection requires SSE A shares')
    result,pages=_load_phase_projection(day,codes,('code','mdtime','tradingphasecode'),history=True)
    source='l2.official_snapshot_history_raw'
    extra={}
    if result.empty and current_snapshot_fallback:
        columns=('code','source_event_time','source_time_basis','mapping_status','schema_version','decoded_json')
        options={}
        if clock_rules is not None:columns=(*columns,'run_id');options['clock_rules']=clock_rules
        current,current_pages=_load_phase_projection(day,codes,columns,history=False,**options)
        result=project_current_sse_phases(current,day,**options)
        source='l2.snapshot'
        extra=dict(phase_projection_policy='sse-phase-first-character-v1',
            phase_classes=dict(continuous=3,noncontinuous_exclusion_sentinel=0),
            layouts=sorted(current.mapping_status.unique()),history_probe_pages=pages)
        pages=current_pages
        if clock_rules is not None:extra['clock_offsets_hours']=clock_rules
    result = result.rename(columns={'code': 'nescsecurityid'})
    result['nescsecurityid'] = result.nescsecurityid.astype('string')+'.SH'
    return result, dict(source=source, date=day, interval=['09:30:00', '09:35:00'],
        pages=pages, rows=len(result), codes=len(codes),**extra)
