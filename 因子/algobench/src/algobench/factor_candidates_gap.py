"""Event-time opening availability and the five authorized gap variants."""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import multiprocessing as mp
import time


import numpy as np
import pandas as pd

from .factor_candidates_batch1a import history_z,industry_relative,positive

SNAPSHOT_COLUMNS=('code','source_event_time','total_volume','num_trades','open_price')
SNAPSHOT_SOURCE_COLUMNS=(*SNAPSHOT_COLUMNS,'source_time_basis','run_id')
TIME_BASES=('OFFICIAL_MDDATE_MDTIME','SZ_VENDOR_EVENT_TIMESTAMP_AND_RECEIVE_TIMESTAMP','SSE_VENDOR_RECEIVE_DATE_PLUS_HHMMSS',
    'DISK_SZ_ORIGTIME_MILLISECONDS','DISK_SSE_BUSINESS_DATETIME_SECONDS','xtp_data_time;receiver_unavailable')
GAP_COLUMNS=['VAR-GAP-STATE-001-01','VAR-GAP-STATE-001-02','VAR-GAP-STATE-001-03']
MARKET_COLUMNS=['VAR-MARKET-GAP-001-01','VAR-MARKET-GAP-001-02']
_HISTORY_PANEL=None


def _history_chunk(groups):
    values,dates,calendar=_HISTORY_PANEL;started=time.process_time();out=[]
    for positions in groups:
        part=pd.Series(values[positions],index=dates[positions]).reindex(calendar)
        out.append((positions,history_z(part).reindex(dates[positions]).to_numpy()))
    return out,time.process_time()-started


def normalized_snapshots(frame,clock_offsets):
    """Restore event clocks using verified basis/ingestion-batch identities."""
    f=frame.copy()
    keys=f.source_time_basis.astype('string').str.cat(f.run_id.astype('string'),sep='|')
    offsets=keys.map(clock_offsets)
    if offsets.isna().any():raise ValueError('unknown snapshot event time basis/batch: '+str(keys.loc[offsets.isna()].unique().tolist()))
    f['source_event_time']=pd.to_datetime(f.source_event_time,errors='raise')-pd.to_timedelta(offsets,unit='h')
    return f


def last_snapshots(frame,day):
    """Select the final pre-decision cumulative state, including auction matches."""
    columns=['code','last_event_time','snapshot_volume','snapshot_num_trades','snapshot_open','open_valid']
    if frame.empty:return pd.DataFrame(columns=columns)
    f=frame.loc[:,SNAPSHOT_COLUMNS].copy()
    f['source_event_time']=pd.to_datetime(f.source_event_time,errors='raise')
    f=f.loc[f.source_event_time.ge(pd.Timestamp(day))&f.source_event_time.lt(pd.Timestamp(day+' 09:35:00'))]
    if f.empty:return pd.DataFrame(columns=columns)
    for c in ['total_volume','num_trades','open_price']:f[c]=pd.to_numeric(f[c],errors='coerce').astype('float64')
    # Equal event timestamps use cumulative progress; contradictory terminal prices fail closed.
    f=f.sort_values(['code','source_event_time','num_trades','total_volume'],kind='stable',na_position='first')
    terminal=f.groupby('code',sort=False).tail(1)
    if terminal.total_volume.isna().any() or terminal.total_volume.lt(0).any():raise ValueError('unknown/negative final cumulative snapshot volume')
    tied=f.merge(terminal[['code','source_event_time','num_trades','total_volume']],on=['code','source_event_time','num_trades','total_volume'])
    if tied.groupby('code').open_price.nunique(dropna=False).gt(1).any():raise ValueError('ambiguous final snapshot opening price')
    terminal=terminal.rename(columns=dict(source_event_time='last_event_time',total_volume='snapshot_volume',num_trades='snapshot_num_trades',open_price='snapshot_open'))
    terminal['open_valid']=terminal.snapshot_volume.gt(0)
    return terminal[columns].sort_values('code').reset_index(drop=True)


def opening_table(pool,last):
    """Missing frames are invalid; daily volume is a diagnostic, never a validity input."""
    f=pool.merge(last,on='code',how='left',validate='one_to_one')
    f['open_valid']=f.open_valid.fillna(False).astype(bool)
    for c in ['snapshot_volume','snapshot_num_trades','snapshot_open']:f[c]=pd.to_numeric(f[c],errors='coerce').astype('float64')
    f['last_event_time']=pd.to_datetime(f.last_event_time)
    return f.sort_values('code').reset_index(drop=True)


def calculate_gaps(frame,calendar,workers=1):
    """Only gap features; no other stock-factor computation is reachable here."""
    global _HISTORY_PANEL
    if not 1<=workers<=16:raise ValueError('gap workers must be between 1 and 16')
    started=time.perf_counter();cpu=time.process_time();f=frame.copy()
    f[GAP_COLUMNS[0]]=((positive(f.l1_open)/positive(f.prev_close)-1)*10000).where(f.open_valid)
    f[GAP_COLUMNS[1]]=industry_relative(f,f[GAP_COLUMNS[0]])
    z=pd.Series(np.nan,index=f.index)
    groups=list(f.groupby('code',sort=False).indices.values());history_started=time.perf_counter()
    _HISTORY_PANEL=(f[GAP_COLUMNS[0]].to_numpy(),f.date.to_numpy(),calendar)
    chunks=[groups[i::workers*4] for i in range(min(len(groups),workers*4))];worker_cpu=0.
    try:
        if workers>1:
            with ProcessPoolExecutor(max_workers=workers,mp_context=mp.get_context('fork')) as executor:results=list(executor.map(_history_chunk,chunks))
        else:results=[_history_chunk(groups)]
        for rows,seconds in results:
            worker_cpu+=seconds
            for positions,values in rows:z.iloc[positions]=values
    finally:_HISTORY_PANEL=None
    history_wall=time.perf_counter()-history_started
    f[GAP_COLUMNS[2]]=z
    market=f.groupby('date',sort=True)[GAP_COLUMNS[0]].median().reindex(calendar).to_frame(MARKET_COLUMNS[0])
    market[MARKET_COLUMNS[1]]=history_z(market[MARKET_COLUMNS[0]])
    usable=f.open_valid & f[GAP_COLUMNS[0]].notna()
    coverage=f.assign(valid=usable).groupby('date').agg(pool_size=('code','size'),valid_stocks=('valid','sum'))
    coverage['valid_fraction']=coverage.valid_stocks/coverage.pool_size
    f.attrs.update(wall_seconds=time.perf_counter()-started,cpu_seconds=time.process_time()-cpu+(worker_cpu if workers>1 else 0),workers=workers,
        history_worker_cpu_seconds=worker_cpu,history_wall_seconds=history_wall,history_effective_cores=worker_cpu/history_wall)
    return f,market.reset_index(),coverage.reset_index()
