"""Explicit XSHG metadata and causal first-stage feature definitions."""
from __future__ import annotations
import re
import numpy as np
import pandas as pd

SCHEMA='xshg-stock-metadata-stage1-v1'
BOARD_RULE='xshg-main-star-l1-board-v1'
BOARD_NAMES={'MainBoard':'Main','Main':'Main','KSH':'STAR','STAR':'STAR'}
ORDINARY=re.compile(r'(?:600|601|603|605|688)\d{3}')


def strict_xshg_fields(row):
    required=('date','code','exchange','board_type','liquidity_bucket','source_sha256')
    missing=[k for k in required if pd.isna(row.get(k)) or str(row.get(k)).strip()=='']
    if missing:raise ValueError('XSHG metadata missing explicit fields: '+','.join(missing))
    if row['exchange']!='XSHG' or row['board_type'] not in ('Main','STAR') or row['liquidity_bucket']!='global':
        raise ValueError('XSHG metadata exchange/board/liquidity contract differs')
    if not ORDINARY.fullmatch(str(row['code'])) or not re.fullmatch(r'[0-9a-f]{64}',str(row['source_sha256'])):
        raise ValueError('XSHG metadata membership/source identity differs')
    pd.Timestamp(row['date'])
    return row['exchange'],row['board_type'],row['liquidity_bucket']


def normalize_boards(frame):
    out=frame.copy()
    out['board_source_value']=out.board_type
    out['board_type']=out.board_type.map(BOARD_NAMES)
    expected=np.where(out.code.str.startswith('688'),'STAR','Main')
    out['board_type']=out.board_type.where(out.board_type.eq(expected))
    return out


def board_history(frame):
    f=normalize_boards(frame).sort_values(['code','date'],kind='stable')
    changes=f.groupby('code').board_type.shift().ne(f.board_type) | f.groupby('code').cumcount().eq(0)
    h=f.loc[changes,['code','date','board_type']].rename(columns={'date':'effective_from'})
    h['effective_to_exclusive']=h.groupby('code').effective_from.shift(-1)
    h['exchange']='XSHG'
    h['board_rule_id']=BOARD_RULE
    h['effective_date_basis']='first observed point-in-time L1 date'
    return h.reset_index(drop=True)


def build_metadata(frame,history,source_hashes,manifest_hash):
    f=normalize_boards(frame)
    rows=[]
    for row in f.to_dict('records'):
        day,code=str(row['date']),str(row['code'])
        reasons=[]
        if row.get('exchange')!='XSHG':reasons.append('exchange_not_XSHG')
        if not ORDINARY.fullmatch(code):reasons.append('not_ordinary_A_member')
        listed=pd.to_datetime(row.get('listed_date'),errors='coerce')
        delisted=pd.to_datetime(row.get('de_listed_date') or None,errors='coerce')
        if pd.isna(listed) or listed>pd.Timestamp(day):reasons.append('listing_interval_unavailable_or_inactive')
        if pd.notna(delisted) and delisted<pd.Timestamp(day):reasons.append('delisted')
        if pd.isna(row['board_type']):reasons.append('board_source_unavailable_or_inconsistent')
        h=history.loc[history.code.eq(code) & history.effective_from.le(day) &
                      (history.effective_to_exclusive.isna() | history.effective_to_exclusive.gt(day))]
        if len(h)!=1:reasons.append('board_history_unavailable')
        item=dict(date=day,code=code,exchange=row.get('exchange'),board_type=row['board_type'],
                  board_source_value=row['board_source_value'],liquidity_bucket='global',
                  listed_date=row.get('listed_date'),de_listed_date=row.get('de_listed_date'),
                  eligible=not reasons,missing_reason=';'.join(reasons),
                  source_sha256=source_hashes[day[:7]],source_manifest_sha256=manifest_hash,
                  schema_version=SCHEMA,board_rule_id=BOARD_RULE,
                  board_effective_from=h.iloc[0].effective_from if len(h)==1 else None,
                  board_effective_to_exclusive=h.iloc[0].effective_to_exclusive if len(h)==1 else None,
                  is_st=row.get('is_st'),is_suspended=row.get('is_suspended'))
        if item['eligible']:strict_xshg_fields(item)
        rows.append(item)
    result=pd.DataFrame(rows)
    if result.duplicated(['date','code']).any():raise ValueError('duplicate XSHG metadata stock-day')
    return result


def causal_features(bars,targets,calendar,min_valid=10,window=20):
    """Compute mean logs over exact preceding trading days, preserving nulls."""
    b=bars.copy()
    if b.duplicated(['date','code']).any():raise ValueError('duplicate L1 stock-day')
    for c in ['num_trades','volume','prev_close']:b[c]=pd.to_numeric(b[c],errors='coerce').replace([np.inf,-np.inf],np.nan)
    groups={code:f.set_index('date') for code,f in b.groupby('code',sort=False)}
    positions={d:i for i,d in enumerate(calendar)}
    rows=[]
    for day,target in targets.groupby('date',sort=True):
        pos=positions[day]
        prior=calendar[max(0,pos-window):pos]
        t1=calendar[pos-1] if pos else None
        for code in target.code:
            f=groups.get(code,b.iloc[:0].set_index('date'))
            h=f.reindex(prior)
            with np.errstate(divide='ignore',invalid='ignore'):
                log_trades=np.log(h.num_trades.where(h.num_trades>0))
                lots=np.log((h.volume/h.num_trades/100).where((h.volume>0)&(h.num_trades>0)))
            current=f.loc[day] if day in f.index else None
            close=current.prev_close if current is not None else np.nan
            log_close=float(np.log(close)) if pd.notna(close) and close>0 else np.nan
            n1=f.loc[t1,'num_trades'] if t1 in f.index else np.nan
            reasons=[]
            if log_trades.count()<min_valid:reasons.append('insufficient_valid_trades_days')
            if lots.count()<min_valid:reasons.append('insufficient_valid_lots_days')
            if not np.isfinite(log_close):reasons.append('previous_close_unavailable')
            if pd.isna(n1):reasons.append('num_trades_t1_unavailable')
            rows.append(dict(date=day,code=code,t1=t1,num_trades_t1=n1,
                log_trades_20d=float(log_trades.mean()) if log_trades.count()>=min_valid else np.nan,
                log_trades_20d__valid_days=int(log_trades.count()),
                log_lots_per_trade_20d=float(lots.mean()) if lots.count()>=min_valid else np.nan,
                log_lots_per_trade_20d__valid_days=int(lots.count()),
                log_prev_close=log_close,log_price_above_5=max(log_close-np.log(5),0) if np.isfinite(log_close) else np.nan,
                feature_missing_reason=';'.join(reasons)))
    return pd.DataFrame(rows)


def market_feature(bars,members,day):
    f=members[['code']].merge(bars[['code','num_trades']],on='code',how='left',validate='one_to_one')
    n=pd.to_numeric(f.num_trades,errors='coerce')
    valid=n.notna() & np.isfinite(n) & n.ge(0)
    complete=bool(valid.all() and len(f))
    total=float(n.sum()) if complete else np.nan
    return dict(t1=day,market_members=len(f),num_trades_available=int(valid.sum()),
                market_num_trades_t1=total,log_trades_t1=float(np.log(total)) if complete and total>0 else np.nan,
                market_missing_reason='' if complete and total>0 else 'market_num_trades_unavailable')
