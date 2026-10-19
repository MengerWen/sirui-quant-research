"""通过研究计划及有界页网关读取授权单日快照，原始行只驻留内存。"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict
import re
from unittest.mock import patch

import numpy as np
import pandas as pd

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import ROOT
from snapshot import io as gateway
from snapshot.query_plan import QueryPlan

DAY='2026-06-30'
COLUMNS=('code','source_event_time',*(f'{side}_{field}_{i}' for side in ('bid','ask')
          for field in ('price','qty') for i in range(1,11)))


@contextmanager
def snapshot_gateway(*, day=DAY, columns=None):
    """只为本次显式快照计划注册schema；默认三表schema与入口不变。"""
    columns = COLUMNS if columns is None else tuple(columns)
    original=gateway.build_select_sql
    def sql(spec):
        if spec.table!='snapshot' or spec.date!=day or spec.code_range is None:
            raise ValueError('only authorized single-day snapshot range pages are allowed')
        statement=original(spec)
        return re.sub(r'\bdata_time\b','source_event_time',statement)
    with patch.dict(gateway.TABLE_COLUMNS,{'snapshot':columns}), \
         patch.object(gateway,'_STRING_COLUMNS',gateway._STRING_COLUMNS | set(columns)), \
         patch.object(gateway,'build_select_sql',sql):
        yield


def read_snapshots(codes, *, day=DAY, columns=None, intervals=None):
    """逐完整页解析，按已返回行字节预算调整下一页宽度。"""
    from snapshot.io import DataTimeInterval, StreamMetrics, load_table_code_range
    columns = COLUMNS if columns is None else tuple(columns)
    frames,telemetry={},[]
    with snapshot_gateway(day=day, columns=columns):
        selected = (DataTimeInterval(day+' 09:30:00',day+' 09:35:00'),) if intervals is None else tuple(intervals)
        if not selected:
            raise ValueError('snapshot research intervals cannot be empty')
        plan=QueryPlan.for_research(day,codes,tables=('snapshot',),columns_by_table={'snapshot':columns},
            data_time_intervals_by_table={'snapshot':selected})
        for block in plan.code_range_blocks():
            offset,width=0,80
            while offset<len(block):
                page=block[offset:offset+width];offset+=len(page)
                spec=plan.code_range_spec('snapshot',page)
                metrics=StreamMetrics()
                found=load_table_code_range(spec,arrow_threads=4,metrics=metrics)
                frames.update(found)
                telemetry.append(dict(code_range=spec.code_range,**asdict(metrics)))
                limits=[512]
                if metrics.bytes_read:limits.append(int((48<<20)*len(page)/metrics.bytes_read))
                if metrics.read_rows:limits.append(int(800000*len(page)/metrics.read_rows))
                width=max(1,min(limits))
    return frames,telemetry


def quiet_frames(snapshots,event_times, *, day=DAY):
    if snapshots is None or snapshots.empty:return []
    stamps=pd.to_datetime(snapshots.source_event_time,errors='coerce')
    ts=stamps.to_numpy(dtype='datetime64[ns]').astype(np.int64)
    event_times=np.sort(np.asarray(event_times,dtype=np.int64))
    pos=np.searchsorted(event_times,ts)
    left=np.where(pos>0,event_times[np.maximum(pos-1,0)],np.iinfo(np.int64).min//2)
    right=np.where(pos<len(event_times),event_times[np.minimum(pos,len(event_times)-1)],np.iinfo(np.int64).max//2)
    keep=stamps.notna().to_numpy() & (ts-left>500000000) & (right-ts>500000000)
    # 截止之后没有授权事件上下文，末500ms不能认证完整静默窗。
    keep &= ts <= pd.Timestamp(day+' 09:35:00').value-500000000
    result=[]
    for index in np.flatnonzero(keep):
        row=snapshots.iloc[index]
        levels=[]
        for side in ('bid','ask'):
            prices=pd.to_numeric(row[[f'{side}_price_{i}' for i in range(1,11)]],errors='coerce').to_numpy(float)
            qty=pd.to_numeric(row[[f'{side}_qty_{i}' for i in range(1,11)]],errors='coerce').to_numpy(float)
            known=np.isfinite(prices)&np.isfinite(qty)&(prices>0)&(qty>0)
            levels.append((np.rint(prices[known]*10000).astype(np.int64).tolist(),
                           np.rint(qty[known]).astype(np.int64).tolist()))
        result.append((int(ts[index]),levels))
    return sorted(result,key=lambda r:r[0])
