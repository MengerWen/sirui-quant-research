"""D2对手价时间加权标签及分钟容量，纯内存归约。"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import time

import numpy as np
import pandas as pd

from ..signal_horizon import minute_frame
from .contracts import ContractError
from .open5m_330_runtime import DayBlock
from .szse344_data import enforce_label_floor, label_reference

SNAPSHOT_COLUMNS = ('code', 'source_event_time', 'bid_price_1', 'bid_qty_1',
                    'ask_price_1', 'ask_qty_1', 'last_price')
WINDOWS = {'entry': ('09:35:00', '09:36:00'), 'm10': ('09:45:00', '09:46:00'),
           'morning': ('11:00:00', '11:30:00'), 'close': ('14:27:00', '14:57:00')}


@lru_cache(maxsize=8)
def window_bounds(day):
    return tuple((name, pd.Timestamp(f'{day} {start}').value, pd.Timestamp(f'{day} {end}').value)
                 for name, (start, end) in WINDOWS.items())


@dataclass(frozen=True)
class QuoteDayBlock(DayBlock):
    short_return: object
    mid_return: object
    security_flags: object = None


def snapshot_intervals(day):
    from snapshot.io import DataTimeInterval
    return tuple(DataTimeInterval(str(pd.Timestamp(f'{day} {start}') - pd.Timedelta(seconds=3)),
                                  f'{day} {end}') for start, end in WINDOWS.values())


class QuoteDuplicateAudit:
    def __init__(self):
        self.parts = []

    def consume(self, counts):
        self.parts.append(counts)

    def result(self):
        if not self.parts:
            return dict(duplicate_stocks=0, duplicate_keys=0, extra_rows=0, maximum_rows_per_key=0,
                        rows_per_key_distribution={}, codes=[])
        counts = pd.concat(self.parts, ignore_index=True).groupby(['code','source_event_time']).rows.agg(['min','max'])
        if not counts['min'].eq(counts['max']).all():
            raise ContractError('同一重复键的来源张数在查询间变化，须交审')
        rows = counts['max']
        return dict(duplicate_stocks=int(counts.index.get_level_values('code').nunique()),
            duplicate_keys=len(counts), extra_rows=int((rows-1).sum()), maximum_rows_per_key=int(rows.max()),
            rows_per_key_distribution={str(k):int(v) for k,v in rows.value_counts().sort_index().items()},
            codes=sorted(counts.index.get_level_values('code').unique().tolist()))


def normalize_quotes(frame, *, day, codes, duplicate_sink=None):
    if not set(SNAPSHOT_COLUMNS) <= set(frame):
        raise ContractError('快照缺少一档报价投影列')
    work = frame[list(SNAPSHOT_COLUMNS)].copy()
    work['code'] = work['code'].astype(str).str.zfill(6)
    work['source_event_time'] = pd.to_datetime(work['source_event_time'])
    if work['source_event_time'].dt.tz is not None:
        work['source_event_time'] = work['source_event_time'].dt.tz_convert('Asia/Shanghai').dt.tz_localize(None)
    if (work['source_event_time'].isna().any()
            or not work['source_event_time'].dt.strftime('%Y-%m-%d').eq(str(day)).all()
            or not set(work.code) <= set(codes)):
        raise ContractError('快照日期或股票身份不一致')
    for column in SNAPSHOT_COLUMNS[2:]:
        work[column] = pd.to_numeric(work[column], errors='raise').astype(float)
        if (work[column].dropna() < 0).any() or np.isinf(work[column]).any():
            raise ContractError(f'快照含负值或无穷：{column}')
    duplicated = work.duplicated(['code','source_event_time'], keep=False)
    if duplicated.any():
        repeated = work.loc[duplicated]
        unique = work.drop_duplicates()
        conflicts = unique.loc[unique.duplicated(['code','source_event_time'], keep=False)]
        if not conflicts.empty:
            first = conflicts.iloc[0]
            group = conflicts.loc[conflicts.code.eq(first.code) & conflicts.source_event_time.eq(first.source_event_time)]
            fields = [c for c in SNAPSHOT_COLUMNS[2:] if group[c].nunique(dropna=False)>1]
            raise ContractError(f'同股同时间快照存在投影字段冲突：{first.code}/{first.source_event_time}，{fields}')
        if duplicate_sink is not None:
            duplicate_sink(repeated.groupby(['code','source_event_time'],sort=False).size().rename('rows').reset_index())
        work = unique
    return work.sort_values(['code', 'source_event_time'], kind='stable').reset_index(drop=True)


def minute_capacity(bars, codes, *, day):
    """整分钟区间完全落入窗口，收盘另含有成交的14:58线。"""
    codes = pd.Index(codes, name='code')
    if bars.empty:
        work = pd.DataFrame(columns=['code', 'timestamp', 'minute_start', 'traded', 'volume', 'total_turnover'])
    else:
        work = minute_frame(bars, alignment='end')
        if not work.timestamp.dt.strftime('%Y-%m-%d').eq(day).all():
            raise ContractError('容量分钟线日期不同')
        for column in ('volume', 'total_turnover'):
            if work[column].lt(0).any() or np.isinf(work[column]).any():
                raise ContractError('容量分钟线含负值或无穷')
    rows = []
    for window, (start, end) in WINDOWS.items():
        left, right = (pd.Timestamp(f'{day} {clock}') for clock in (start, end))
        keep = work.minute_start.ge(left) & work.timestamp.le(right)
        if window == 'close':
            keep |= work.timestamp.eq(pd.Timestamp(f'{day} 14:58:00')) & work.traded.eq(True)
        selected = work.loc[keep & work.code.isin(codes)]
        grouped = selected.groupby('code', sort=False)
        values = grouped[['volume', 'total_turnover']].sum(min_count=1).reindex(codes)
        values = values.rename(columns={'volume': 'window_volume', 'total_turnover': 'window_turnover'})
        values['minute_rows'] = grouped.size().reindex(codes, fill_value=0)
        values['minute_traded_rows'] = grouped.traded.sum().reindex(codes, fill_value=0).astype(int)
        values['minute_vwap'] = (values.window_turnover / values.window_volume).where(values.window_volume.gt(0))
        values['date'], values['window'] = day, window
        rows.append(values.reset_index())
    return pd.concat(rows, ignore_index=True)


def summarize_stock_quotes(frame, reference, *, day, code, diagnostic_sink=None, start_quotes=None,
                           search_complete=None, queried_spans=None, duplicate_sink=None):
    """对单股有界四窗归约；未覆盖时段明确留空，不延伸首张报价。"""
    work = normalize_quotes(frame, day=day, codes=[code],duplicate_sink=duplicate_sink)
    if diagnostic_sink is not None:
        diagnostic_sink(work)
    return _summarize_normalized(work, reference, day=day, code=code, start_quotes=start_quotes,
                                 search_complete=search_complete, queried_spans=queried_spans)


def _summarize_normalized(work, reference, *, day, code, start_quotes=None,
                          search_complete=None, queried_spans=None):
    stamps = work.source_event_time.to_numpy(dtype='datetime64[ns]').astype(np.int64)
    floor = pd.Timestamp(f'{day} 09:25:00').value
    rows = []
    for window, left, right in window_bounds(day):
        duration = (right - left) / 1e9
        within = (stamps >= left) & (stamps < right)
        candidate = int(np.searchsorted(stamps, left, side='right')) - 1
        start_stamp = (int(stamps[candidate]) if candidate >= 0 and stamps[candidate] >= floor else None)
        if start_quotes is not None:
            start_stamp = start_quotes.get(window)
        start_present = start_stamp is not None
        row = dict(date=day, code=code, window=window, window_seconds=duration,
                   snapshot_count=int(within.sum()), bid_mean=np.nan, ask_mean=np.nan,
                   mid_mean=np.nan, bid_qty_mean=np.nan, ask_qty_mean=np.nan,
                   bid_notional_mean=np.nan, ask_notional_mean=np.nan,
                   no_bid_seconds=0., no_ask_seconds=0., both_missing_seconds=0.,
                   uncovered_seconds=duration, max_gap_seconds=duration,
                   crossed_count=0, off_grid_count=0, missing_quote=not within.any() or not start_present,
                   start_quote_present=start_present,
                   start_quote_time=str(pd.Timestamp(start_stamp)) if start_present else None,
                   lookback_seconds=(left-start_stamp)/1e9 if start_present else np.nan,
                   lookback_queried_seconds=float((queried_spans or {}).get(window, 3.)),
                   start_search_complete=bool((search_complete or {}).get(window, start_present)),
                   no_limit_price=False)
        if not within.any():
            rows.append(row)
            continue
        first = (int(np.searchsorted(stamps, start_stamp, side='left')) if start_present
                 else int(np.searchsorted(stamps, left, side='left')))
        stop = int(np.searchsorted(stamps, right, side='left'))
        selected = work.iloc[first:stop]
        times = stamps[first:stop]
        ends = np.r_[times[1:], right]
        seconds = (ends - np.maximum(times, left)).clip(min=0) / 1e9
        bid, ask = selected.bid_price_1.to_numpy(), selected.ask_price_1.to_numpy()
        bqty, aqty = selected.bid_qty_1.to_numpy(), selected.ask_qty_1.to_numpy()
        has_bid = np.isfinite(bid) & (bid > 0) & np.isfinite(bqty) & (bqty > 0)
        has_ask = np.isfinite(ask) & (ask > 0) & np.isfinite(aqty) & (aqty > 0)
        both, either = has_bid & has_ask, has_bid | has_ask
        mid = np.where(both, (bid + ask) / 2, np.where(has_bid, bid, ask))
        covered = float(seconds.sum())
        row.update(no_bid_seconds=float(seconds[~has_bid].sum()), no_ask_seconds=float(seconds[~has_ask].sum()),
                   both_missing_seconds=float(seconds[~either].sum()), uncovered_seconds=duration-covered,
                   max_gap_seconds=float(np.diff(np.r_[left, times[times > left], right]).max() / 1e9),
                   crossed_count=int((both & (bid > ask) & (seconds > 0)).sum()),
                   off_grid_count=int(((stamps[within] % 3_000_000_000) != 0).sum()))
        mid_seconds = float(seconds[either].sum())
        if mid_seconds:
            row['mid_mean'] = float(np.dot(mid[either], seconds[either]) / mid_seconds)
        if covered == duration:
            for side, prices, quantities, present, limit_name in (
                    ('bid', bid, bqty, has_bid, 'limit_down'), ('ask', ask, aqty, has_ask, 'limit_up')):
                limit = float(reference[limit_name])
                effective = np.where(present, prices, limit)
                if ((~present) & (seconds > 0)).any() and (not np.isfinite(limit) or limit <= 0):
                    row['no_limit_price'] = True
                if (np.isfinite(effective) & (effective > 0)).all():
                    row[f'{side}_mean'] = float(np.dot(effective, seconds) / duration)
                row[f'{side}_qty_mean'] = float(np.dot(np.where(present, quantities, 0.), seconds) / duration)
                row[f'{side}_notional_mean'] = float(np.dot(
                    prices[present] * quantities[present], seconds[present]) / duration)
        rows.append(row)
    return pd.DataFrame(rows)


def build_quote_labels(summaries, reference, codes, *, day, enforce_floor=True):
    codes, ref = label_reference(reference, codes, day=day)
    if (summaries.duplicated(['code', 'window']).any() or not summaries.date.eq(day).all()
            or set(summaries.window) != set(WINDOWS)
            or set(summaries.code) != set(codes) or len(summaries) != len(codes)*len(WINDOWS)):
        raise ContractError('窗口汇总没有完整唯一覆盖标签股票池')
    entry = summaries.loc[summaries.window.eq('entry')].set_index('code').reindex(codes)
    result = {}
    for horizon in ('m10', 'morning', 'close'):
        exit_ = summaries.loc[summaries.window.eq(horizon)].set_index('code').reindex(codes)
        labels = pd.DataFrame(index=codes)
        labels['date'], labels['horizon'], labels['common_universe'] = day, horizon, True
        labels['halted'], labels['new_listing'] = ref.halted.astype(bool), ref.new_listing.astype(bool)
        labels['entry_quote_present'], labels['exit_quote_present'] = ~entry.missing_quote, ~exit_.missing_quote
        labels['no_long'] = ~entry.missing_quote & entry.no_ask_seconds.eq(entry.window_seconds)
        labels['no_short'] = ~entry.missing_quote & entry.no_bid_seconds.eq(entry.window_seconds)
        labels['selection_eligible'] = ~labels.halted & labels.entry_quote_present
        labels['quote_review_required'] = ((entry.uncovered_seconds > 0) & ~entry.missing_quote
            | (exit_.uncovered_seconds > 0) & ~exit_.missing_quote
            | (entry.both_missing_seconds > 0) | (exit_.both_missing_seconds > 0)
            | (entry.crossed_count > 0) | (exit_.crossed_count > 0))
        for side in ('bid', 'ask', 'mid'):
            labels[f'entry_{side}'] = entry[f'{side}_mean']
            labels[f'exit_{side}'] = exit_[f'{side}_mean']
        labels['label_valid'] = (labels.selection_eligible & labels.exit_quote_present
            & np.isfinite(labels[['entry_bid', 'entry_ask', 'entry_mid', 'exit_bid', 'exit_ask', 'exit_mid']]).all(axis=1))
        labels['raw_return'] = (labels.exit_bid / labels.entry_ask - 1).where(labels.label_valid)
        labels['short_return'] = (labels.entry_bid / labels.exit_ask - 1).where(labels.label_valid)
        labels['mid_return'] = (labels.exit_mid / labels.entry_mid - 1).where(labels.label_valid)
        labels['exclusion_reason'] = np.select([labels.halted, ~labels.entry_quote_present | ~labels.exit_quote_present,
                                               entry.no_limit_price | exit_.no_limit_price],
                                               ['halted', 'missing_quote', 'no_limit_price'], default='')
        if ((~labels.label_valid) & labels.exclusion_reason.eq('')).any():
            unknown = labels.index[(~labels.label_valid) & labels.exclusion_reason.eq('')].tolist()
            raise ContractError(f'{day}/{horizon}: 无效标签有未审定的排除口径：{unknown[:20]}')
        if enforce_floor:
            enforce_label_floor(labels, codes, day=day, horizon=horizon)
        result[horizon] = labels.reset_index()
    return result


def iter_snapshot_summaries(day, codes, reference, *, telemetry_sink=None, diagnostic_sink=None,
                            backfill_sink=None, duplicate_sink=None, parser_threads=4, loader=None):
    from snapshot.external_snapshot import external_gateway
    from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
    lookup = reference.set_index('code')
    bounds = window_bounds(day)
    floor = pd.Timestamp(f'{day} 09:25:00').value
    pending = {}
    def read(selected, intervals):
        if loader is not None:
            yield from loader(selected, intervals)
            return
        plan = QueryPlan.for_research(day, selected, tables=('snapshot',),
            columns_by_table={'snapshot': SNAPSHOT_COLUMNS},
            data_time_intervals_by_table={'snapshot': intervals})
        for stock in iter_raw_day_by_code(plan, arrow_threads=parser_threads, telemetry_sink=telemetry_sink):
            yield stock.code, stock.snapshot
    with external_gateway(day, SNAPSHOT_COLUMNS, history=False, date_column='date', physical={}):
        for code, frame in read(codes, snapshot_intervals(day)):
            work = normalize_quotes(frame, day=day, codes=[code],duplicate_sink=duplicate_sink)
            if diagnostic_sink is not None:
                diagnostic_sink(work)
            stamps = work.source_event_time.to_numpy(dtype='datetime64[ns]').astype(np.int64)
            starts = {}
            for window, left, _ in bounds:
                index = int(np.searchsorted(stamps, left, side='right'))-1
                starts[window] = int(stamps[index]) if index >= 0 and stamps[index] >= left-3_000_000_000 else None
            if all(value is not None for value in starts.values()):
                yield _summarize_normalized(work, lookup.loc[code], day=day, code=code, start_quotes=starts)
            else:
                pending[code] = dict(work=work, starts=starts, complete={w:v is not None for w,v in starts.items()},
                                     spans={w:3. for w in WINDOWS}, context=[])
        from snapshot.io import DataTimeInterval
        for window, left, _ in bounds:
            upper = left-3_000_000_000
            for seconds in (120, 900, 3600, None):
                selected = sorted(c for c,v in pending.items() if v['starts'][window] is None)
                if not selected or upper <= floor:
                    break
                lower = floor if seconds is None else max(floor, left-seconds*1_000_000_000)
                if lower >= upper:
                    continue
                interval = DataTimeInterval(str(pd.Timestamp(lower)), str(pd.Timestamp(upper)))
                started = time.perf_counter(); found = 0
                for code, frame in read(selected, (interval,)):
                    work = normalize_quotes(frame, day=day, codes=[code],duplicate_sink=duplicate_sink)
                    state = pending[code]; state['spans'][window] = (left-lower)/1e9
                    if not work.empty:
                        last = work.iloc[[-1]].copy()
                        state['starts'][window] = pd.Timestamp(last.source_event_time.iloc[0]).value
                        state['complete'][window] = True; state['context'].append(last); found += 1
                    elif lower == floor:
                        state['complete'][window] = True
                if backfill_sink is not None:
                    backfill_sink(dict(window=window, start=str(pd.Timestamp(lower)), end=str(pd.Timestamp(upper)),
                        codes=len(selected), found=found, terminal=lower == floor,
                        wall_seconds=time.perf_counter()-started))
                upper = lower
        for code, state in pending.items():
            work = state['work']
            if state['context']:
                work = pd.concat([work, *state['context']], ignore_index=True).drop_duplicates()
                if work.duplicated(['code','source_event_time']).any():
                    raise ContractError('回溯上下文的同时间报价身份不一致')
                work = work.sort_values('source_event_time', kind='stable').reset_index(drop=True)
            yield _summarize_normalized(work, lookup.loc[code], day=day, code=code,
                start_quotes=state['starts'], search_complete=state['complete'], queried_spans=state['spans'])
