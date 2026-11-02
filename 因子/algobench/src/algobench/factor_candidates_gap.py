"""Event-time opening availability and the five authorized gap variants."""
from __future__ import annotations


import numpy as np
import pandas as pd

from .factor_candidates_batch1a import history_z,industry_relative,positive

SNAPSHOT_COLUMNS=('code','source_event_time','total_volume','num_trades','open_price')
SNAPSHOT_SOURCE_COLUMNS=(*SNAPSHOT_COLUMNS,'source_time_basis','run_id')
TIME_BASES=('OFFICIAL_MDDATE_MDTIME','SZ_VENDOR_EVENT_TIMESTAMP_AND_RECEIVE_TIMESTAMP','SSE_VENDOR_RECEIVE_DATE_PLUS_HHMMSS',
    'DISK_SZ_ORIGTIME_MILLISECONDS','DISK_SSE_BUSINESS_DATETIME_SECONDS','xtp_data_time;receiver_unavailable')
GAP_COLUMNS=['VAR-GAP-STATE-001-01','VAR-GAP-STATE-001-02','VAR-GAP-STATE-001-03']
MARKET_COLUMNS=['VAR-MARKET-GAP-001-01','VAR-MARKET-GAP-001-02']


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


def calculate_gaps(frame,calendar):
    """Only gap features; no other stock-factor computation is reachable here."""
    f=frame.copy()
    f[GAP_COLUMNS[0]]=((positive(f.l1_open)/positive(f.prev_close)-1)*10000).where(f.open_valid)
    f[GAP_COLUMNS[1]]=industry_relative(f,f[GAP_COLUMNS[0]])
    z=pd.Series(np.nan,index=f.index)
    for _,positions in f.groupby('code',sort=False).indices.items():
        part=f.iloc[positions].set_index('date')[GAP_COLUMNS[0]].reindex(calendar)
        z.iloc[positions]=history_z(part).reindex(f.iloc[positions].date).to_numpy()
    f[GAP_COLUMNS[2]]=z
    market=f.groupby('date',sort=True)[GAP_COLUMNS[0]].median().reindex(calendar).to_frame(MARKET_COLUMNS[0])
    market[MARKET_COLUMNS[1]]=history_z(market[MARKET_COLUMNS[0]])
    usable=f.open_valid & f[GAP_COLUMNS[0]].notna()
    coverage=f.assign(valid=usable).groupby('date').agg(pool_size=('code','size'),valid_stocks=('valid','sum'))
    coverage['valid_fraction']=coverage.valid_stocks/coverage.pool_size
    return f,market.reset_index(),coverage.reset_index()
