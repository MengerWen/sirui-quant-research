"""已签收因子、精确分钟标签与按 scope 处理的本地纯函数。"""
from __future__ import annotations

from datetime import date
from pathlib import Path
import math

import numpy as np
import pandas as pd

from ..signal_horizon import minute_frame
from .contracts import ContractError
from .open5m_330_data import robust_scale
from .open5m_330_runtime import DayBlock
from .szse344_contract import HORIZONS

KEYS = ['date', 'code']


def validate_panel(frame, columns, *, day=None):
    columns = list(columns)
    if len(columns) != 344 or len(set(columns)) != 344:
        raise ContractError('必须有344个唯一因子列')
    if list(frame.columns) != [*KEYS, *columns]:
        raise ContractError('因子列名或列序不一致')
    result = frame.copy()
    result['date'] = pd.to_datetime(result['date']).dt.strftime('%Y-%m-%d')
    result['code'] = result['code'].astype(str).str.zfill(6)
    if result.empty or result[KEYS].isna().any().any() or result.duplicated(KEYS).any():
        raise ContractError('因子面板为空或有重复/缺失键')
    if not result['code'].str.fullmatch(r'[03]\d{5}').all():
        raise ContractError('因子面板包含非深市股票键')
    if day is not None and not result['date'].eq(str(day)).all():
        raise ContractError('因子面板日期与签收日期不同')
    return result.sort_values(KEYS, kind='stable').reset_index(drop=True)


def combine_batches(history, incremental, columns):
    left, right = (validate_panel(x, columns) for x in (history, incremental))
    if set(left['date']) & set(right['date']):
        raise ContractError('历史与增量批次的日期交叠')
    return validate_panel(pd.concat([left, right], ignore_index=True), columns)


def production_collection(history_store, incremental_store=None, columns=None):
    from ..formal_factor_collection import FactorCollection
    if isinstance(history_store,FactorCollection):
        if incremental_store is not None or history_store.exchange!='XSHE' or history_store.columns!=list(columns):
            raise ContractError('模型输入与深市结果集合的列或交易所不一致')
        return history_store
    stores=list(history_store) if isinstance(history_store,(list,tuple)) else [history_store]
    if incremental_store is not None:stores.append(incremental_store)
    try:
        return FactorCollection(stores,exchange='XSHE',columns=columns)
    except ValueError as error:
        raise ContractError(str(error)) from error


def production_days(history_store, incremental_store, dates, columns):
    """消费任意数量批次的原生签收，保留双批次调用方式。"""
    collection=production_collection(history_store,incremental_store,columns)
    try:
        for day,panel in collection.iter_days(dates):
            yield day,validate_panel(panel,columns,day=day)
    except ValueError as error:
        raise ContractError(str(error)) from error


def label_reference(reference, codes, *, day):
    """验证标签共同股票池和有来源的参考状态。"""
    codes = pd.Index([str(c).zfill(6) for c in codes], name='code')
    if codes.empty or codes.has_duplicates:
        raise ContractError('标签股票池必须非空且唯一')
    required = {'code', 'limit_up', 'limit_down', 'halted', 'new_listing'}
    if not required <= set(reference):
        raise ContractError('缺少停牌、新股或涨跌停参考字段')
    ref = reference.copy()
    ref['code'] = ref['code'].astype(str).str.zfill(6)
    if ref['code'].duplicated().any() or set(ref['code']) != set(codes):
        raise ContractError('参考数据必须完整覆盖本日因子股票池')
    ref = ref.set_index('code').reindex(codes)
    for key in ('halted', 'new_listing'):
        if ref[key].isna().any() or not ref[key].isin([True, False]).all():
            raise ContractError(f'未知参考状态：{key}')
    if 'date' in ref and not pd.to_datetime(ref['date']).dt.strftime('%Y-%m-%d').eq(str(day)).all():
        raise ContractError('参考数据日期不一致')
    return codes, ref


def enforce_label_floor(labels, codes, *, day, horizon):
    if int(labels['label_valid'].sum()) < max(1000, math.ceil(.5 * len(codes))):
        raise ContractError(f'{day}/{horizon}: 有效标签数未达到整日门槛')


def build_labels(bars, reference, codes, *, day, enforce_floor=True):
    """09:36入场，09:46/11:30 VWAP或15:00收盘；缺成交不回退。"""
    codes, ref = label_reference(reference, codes, day=day)
    if bars.empty:
        work = pd.DataFrame(columns=['code', 'timestamp', 'vwap', 'traded', 'low', 'high', 'close'])
    else:
        work = minute_frame(bars, alignment='end')
        if not work['timestamp'].dt.strftime('%Y-%m-%d').eq(str(day)).all():
            raise ContractError('分钟线日期不一致')
    def at(clock):
        stamp = pd.Timestamp(f'{day} {clock}')
        return work.loc[work['timestamp'].eq(stamp)].set_index('code').reindex(codes)
    entry = at('09:36')
    entry_present = entry['traded'].eq(True) & np.isfinite(entry['vwap'].astype(float)) & entry['vwap'].gt(0)
    for field in ('low', 'high'):
        if (entry_present & (~np.isfinite(entry[field].astype(float)) | entry[field].le(0))).any():
            raise ContractError('入场分钟有成交却缺少有效最高/最低价')
    if (entry_present & entry['low'].gt(entry['high'])).any():
        raise ContractError('入场分钟最高价低于最低价')
    base = pd.DataFrame(index=codes)
    base['date'] = str(day)
    base['common_universe'] = True
    base['halted'], base['new_listing'] = ref['halted'].astype(bool), ref['new_listing'].astype(bool)
    base['entry_trade_present'] = entry_present
    base['entry_vwap'] = entry['vwap'].where(entry_present)
    for side, band in (('long', 'limit_up'), ('short', 'limit_down')):
        limit = ref[band].astype(float)
        base[f'no_{side}'] = (entry_present & np.isfinite(limit) & limit.gt(0)
            & entry['low'].sub(limit).abs().le(.005 + 1e-12)
            & entry['high'].sub(limit).abs().le(.005 + 1e-12))
    base['selection_eligible'] = entry_present & ~base['halted']
    result = {}
    for horizon, clock in HORIZONS.items():
        exit_bar = at(clock)
        value = exit_bar['close'] if horizon == 'close' else exit_bar['vwap']
        present = exit_bar['traded'].eq(True) & np.isfinite(value.astype(float)) & value.gt(0)
        labels = base.copy()
        labels['horizon'] = horizon
        labels['exit_trade_present'] = present
        labels['exit_price'] = value.where(present)
        labels['label_valid'] = labels['selection_eligible'] & present
        labels['raw_return'] = (labels['exit_price'] / labels['entry_vwap'] - 1).where(labels['label_valid'])
        labels['exclusion_reason'] = np.select([labels['halted'], ~entry_present, ~present],
            ['halted', 'missing_entry_trade', 'missing_exit_trade'], default='')
        if enforce_floor:
            enforce_label_floor(labels, codes, day=day, horizon=horizon)
        result[horizon] = labels.reset_index()
    return result


def preprocess_features(panel, metadata):
    """完整共同股票池的截面值和仅看过去的市场时间序列。"""
    columns = list(metadata)
    if any(scope not in {'stock', 'industry', 'market'} for scope in metadata.values()):
        raise ContractError('未知特征 scope')
    if panel.duplicated(KEYS).any() or not set([*KEYS, *columns]) <= set(panel):
        raise ContractError('预处理缺少字段或键重复')
    work = panel.sort_values(KEYS, kind='stable').reset_index(drop=True).copy()
    market = [c for c in columns if metadata[c] == 'market']
    stock = [c for c in columns if c not in market]
    for _, group in work.groupby('date', sort=True):
        for column in stock:
            work.loc[group.index, column] = robust_scale(group[column].to_numpy(float), threshold=6).values
    for column in market:
        grouped = work.groupby('date', sort=True)[column]
        if grouped.nunique(dropna=False).gt(1).any():
            raise ContractError(f'{column}: 同日市场层特征不一致')
        series = grouped.first().astype(float).replace([np.inf, -np.inf], np.nan)
        previous = series.shift(1).rolling(60, min_periods=40)
        std = previous.std(ddof=1)
        z = ((series - previous.mean()) / std).where(std.gt(0))
        work[column] = work['date'].map(z)
    return work


def day_block(panel, labels, columns):
    if panel['date'].nunique() != 1 or labels['date'].nunique() != 1:
        raise ContractError('day_block 只接收单日')
    merged = panel.merge(labels, on=KEYS, how='outer', validate='one_to_one', indicator=True)
    if not merged['_merge'].eq('both').all():
        raise ContractError('标签和因子股票日键不一致')
    eligible = merged.loc[merged['selection_eligible']].copy()
    if eligible.empty:
        raise ContractError('本日无入场候选')
    args = (date.fromisoformat(str(eligible['date'].iloc[0])),
        eligible[list(columns)].to_numpy(float), eligible['raw_return'].to_numpy(float),
        eligible['label_valid'].to_numpy(bool), eligible['no_long'].to_numpy(bool),
        eligible['no_short'].to_numpy(bool), eligible['code'].to_numpy())
    if {'short_return', 'mid_return'} <= set(eligible):
        from .szse344_quotes import QuoteDayBlock
        return QuoteDayBlock(*args, eligible['short_return'].to_numpy(float),
                             eligible['mid_return'].to_numpy(float))
    return DayBlock(*args)


def index_members(snapshots, day, index_code):
    """D−1之前最近一个月末的离线成分；禁止退回更早月末。"""
    work = snapshots.loc[snapshots['index_code'].eq(index_code)].copy()
    stamps = pd.to_datetime(work['date'])
    month = pd.Timestamp(day).to_period('M') - 1
    cutoff = pd.Timestamp(day) - pd.Timedelta(days=1)
    for _ in range(2):
        monthly = stamps.loc[stamps.dt.to_period('M').eq(month)]
        dates = monthly.unique()
        if len(dates) != 1:
            raise ContractError(f'{index_code}/{month}: 月末成分快照缺失或日期不唯一')
        stamp = pd.Timestamp(dates[0])
        if stamp < cutoff:
            break
        month -= 1
    selected = work.loc[stamps.eq(stamp) & stamps.lt(cutoff)]
    if selected.empty or selected['code'].duplicated().any():
        raise ContractError(f'{index_code}/{month}: 月末成分快照缺失或重复')
    return set(selected['code'].astype(str).str.zfill(6))


def common_test_end(factor_dates, minute_dates, calendar, *, completed_through):
    complete = str(completed_through)
    overlap = set(map(str, factor_dates)) & set(map(str, minute_dates))
    eligible = [str(d) for d in calendar if '2025-10-09' <= str(d) <= complete and str(d) in overlap]
    if not eligible:
        raise ContractError('尚无完整共同 test 日期')
    end = max(eligible)
    missing = [str(d) for d in calendar if '2025-10-09' <= str(d) <= end and str(d) not in overlap]
    if missing:
        raise ContractError(f'test 覆盖有缺口：{missing[:3]}')
    return end
