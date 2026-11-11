"""Signed baseline inputs and bounded official snapshot access for F1–F9."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from functools import lru_cache

import numpy as np
import pandas as pd

from algobench.ml.baseline_fill_rules import DECISION, SECOND, book_present
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_fill_correction import window_side_fill
from algobench.ml.szse344_quotes import SNAPSHOT_COLUMNS
from replay_baseline_d2e_fills import Inputs, WINDOW_FIELDS, exact_carry_gateway
from snapshot.external_snapshot import external_gateway
from snapshot.io import DataTimeInterval
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code


BOOK_FIELDS = SNAPSHOT_COLUMNS[:-1]
LABEL_FIELDS = ('code', 'date', 'horizon', 'selection_eligible', 'raw_return', 'short_return',
                'mid_return', 'no_long', 'no_short', 'new_listing', 'delisting',
                'halted', 'missing_reference', 'exclusion_reason')
REFERENCE_FIELDS = ('date', 'code', 'limit_up', 'limit_down', 'volume', 'is_st',
                    'de_listed_date', 'close', 'prev_close')
MARKET_PREFIXES = {'wangly': ('000', '001', '002', '003', '300', '301'),
                   'wenjie': ('600', '601', '603', '605', '688', '689')}


class FillInputs(Inputs):
    def __init__(self, account, hot):
        super().__init__(account, hot)
        self.missing_reference = {}
        if account == 'wangly':
            import measure_szse344_quotes as source
            doc, _ = source.read_b4_json('reference-supplements.json', source.b4.MISSING_REFERENCE_SHA)
            self.missing_reference = {r['date']: set(r['codes']) for r in doc['days']}

    @lru_cache(maxsize=3)
    def reference_month(self, month):
        record = self.reference_records.get(month)
        if record is None:
            return pd.DataFrame(columns=REFERENCE_FIELDS).set_index(['date', 'code'])
        frame = self.read(record, columns=REFERENCE_FIELDS)
        frame = frame.loc[frame.code.str.startswith(MARKET_PREFIXES[self.account])].copy()
        numbers = ['limit_up', 'limit_down', 'volume', 'close', 'prev_close']
        frame[numbers] = frame[numbers].apply(pd.to_numeric, errors='coerce')
        return frame.set_index(['date', 'code'], verify_integrity=True).sort_index()

    def windows(self, day):
        fields = (*WINDOW_FIELDS, 'start_quote_time', 'max_gap_seconds', 'minute_traded_rows')
        return self.read(self.labels[day]['windows'], columns=fields)

    def label(self, day, horizon):
        return self.read(self.labels[day][horizon], columns=LABEL_FIELDS)


def query(day, codes, intervals, stats, *, columns=SNAPSHOT_COLUMNS, sparse=False):
    """Yield one stock at a time and reuse the account SQL governor."""
    if not codes:
        return
    bounds = tuple(DataTimeInterval(str(pd.Timestamp(day) + pd.Timedelta(left, unit='ns')),
                                    str(pd.Timestamp(day) + pd.Timedelta(right, unit='ns')))
                   for left, right in intervals)

    @contextmanager
    def gateway():
        if sparse:
            with exact_carry_gateway(day, columns):
                yield
        else:
            with external_gateway(day, columns, history=False, date_column='date', physical={}):
                yield

    def telemetry(row):
        stats.update(sql=row.query_count, rows=row.read_rows, bytes=row.bytes_read,
                     sql_work_seconds=row.elapsed_seconds)

    with gateway():
        plan = QueryPlan.for_research(day, sorted(set(codes)), tables=('snapshot',),
                                     columns_by_table={'snapshot': columns},
                                     data_time_intervals_by_table={'snapshot': bounds},
                                     code_range_page_size=24 if sparse else 512,
                                     adaptive_page_size=False)
        for stock in iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=telemetry):
            yield stock.code, stock.snapshot


def open_book(day, codes, stats):
    result = {}
    remaining = set(codes)
    cutoff = day + ' 09:35:00.000000000'
    for start, end, sparse in ((DECISION - 6 * SECOND, DECISION + SECOND, False),
                               (DECISION - 5 * 60 * SECOND, DECISION - 6 * SECOND, True),
                               (0, DECISION - 5 * 60 * SECOND, True)):
        for code, raw in query(day, remaining, [(start, end)], stats,
                               columns=BOOK_FIELDS, sparse=sparse):
            if raw.empty:
                continue
            latest = None
            for _, stamp, *book in raw.to_numpy(dtype=object, copy=False):
                if not isinstance(stamp, str) or not stamp.startswith(day + ' '):
                    raise ContractError(f'Invalid snapshot source event time: {day}/{code}')
                if stamp <= cutoff and (latest is None or stamp >= latest[0]):
                    if latest is not None and stamp == latest[0] and tuple(book) != latest[1:]:
                        raise ContractError(f'Conflicting decision snapshots: {day}/{code}/{stamp}')
                    latest = (stamp, *book)
            if latest is None:
                continue
            result[code] = latest
            remaining.remove(code)
    frame = pd.DataFrame.from_dict(result, orient='index', columns=BOOK_FIELDS[1:]).reindex(sorted(codes))
    frame.index.name = 'code'
    frame['source_event_time'] = pd.to_datetime(frame.source_event_time, format='mixed')
    numeric = frame[list(BOOK_FIELDS[2:])].apply(pd.to_numeric, errors='raise')
    frame['has_bid'] = book_present(numeric.bid_price_1, numeric.bid_qty_1)
    frame['has_ask'] = book_present(numeric.ask_price_1, numeric.ask_qty_1)
    return frame[['source_event_time', 'has_bid', 'has_ask']]


def bool_values(series):
    """Decode the signed Boolean flags regardless of historic Parquet metadata."""
    converted = series.astype('string').str.lower().map(
        {'true': True, 'false': False, '1': True, '0': False, '1.0': True, '0.0': False})
    if (series.notna() & converted.isna()).any():
        raise ContractError(f'Unrecognized signed Boolean: {series.name}')
    return converted.astype('boolean')


def security_state(inputs, day, reference, labels):
    labels = labels.set_index('code', verify_integrity=True)
    codes = sorted(set(reference.index) | set(labels.index) | inputs.missing_reference.get(day, set()))
    ref, label = reference.reindex(codes), labels.reindex(codes)
    flags = pd.DataFrame(index=pd.Index(codes, name='code'))
    flags['halted'] = bool_values(label.halted).fillna(ref.volume.eq(0))
    flags['reference_missing'] = ref.volume.isna() | bool_values(label.missing_reference).fillna(False)
    flags['risk_warning'] = bool_values(ref.is_st)
    flags['delisting_period'] = bool_values(label.delisting)
    if inputs.account == 'wenjie' and set(codes) - set(labels.index):
        names = sse_names(inputs, day).reindex(codes)
        flags['delisting_period'] = flags.delisting_period.fillna(
            names.astype('string').str.contains('退', regex=False))
    flags['delisted_date'] = pd.to_datetime(ref.de_listed_date, errors='coerce')
    flags['close'] = ref.close
    flags['prev_close'] = ref.prev_close
    return flags


@lru_cache(maxsize=3)
def name_month(inputs, month):
    return inputs.read(inputs.reference_records[month], columns=['date', 'code', 'name']).set_index(
        ['date', 'code'], verify_integrity=True).sort_index()


def sse_names(inputs, day):
    return name_month(inputs, day[:7]).loc[day, 'name']


def recover_windows(windows, reference, codes):
    """Recover signed executions where the original observed side is identifiable."""
    recovered = {}
    for window, group in windows.groupby('window', sort=False):
        if window == 'm10':
            continue
        group = group.set_index('code', verify_integrity=True)
        limits = reference.reindex(group.index)
        valid_rows = group.index.intersection(codes).intersection(reference.index)
        group, limits = group.loc[valid_rows], limits.loc[valid_rows]
        for side, limit in (('bid', limits.limit_down), ('ask', limits.limit_up)):
            side_fill = window_side_fill(group, limit, side)
            part = pd.DataFrame({'fraction': side_fill.fraction, 'price': side_fill.price},
                                index=group.index).reindex(codes)
            part['signed_fraction'] = part.fraction
            part['signed_price'] = part.price
            part['minute_traded_rows'] = group.minute_traded_rows.reindex(codes)
            part['max_gap_seconds'] = group.max_gap_seconds.reindex(codes)
            recovered[window, side] = part
    return recovered


def open_book_stage(inputs, days, control, output, objects, publish, *, pilot=False):
    """Write monthly state shards, with local daily checkpoints while a month is in progress."""
    from algobench.durable_control import durable_json
    from replay_baseline_d2e_fills import active_monotonic
    import json
    import os

    local = control / 'market-open-book'
    local.mkdir(exist_ok=True)
    total = Counter()
    for month, dates in pd.Series(days).groupby(lambda i: days[i][:7], sort=False):
        shard = local / f'{month}.parquet'
        seal = local / f'{month}.json'
        if seal.exists() and shard.exists():
            completed = json.loads(seal.read_text())
            if completed['identity'] != inputs.identity or completed['dates'] != list(dates):
                raise ContractError(f'Open-book shard identity mismatch: {month}')
            total.update(completed['totals'])
            continue
        rows, monthly = [], Counter()
        for day in dates:
            partial = local / f'{day}.parquet'
            receipt = local / f'{day}.json'
            if receipt.exists() and partial.exists():
                checkpoint = json.loads(receipt.read_text())
                if checkpoint.get('identity') != inputs.identity:
                    raise ContractError(f'Open-book checkpoint identity mismatch: {day}')
                stats = checkpoint['stats']
                frame = pd.read_parquet(partial)
            else:
                started = active_monotonic()
                ref = inputs.reference(day)
                labels = inputs.label(day, 'morning')
                frame = security_state(inputs, day, ref, labels)
                stats = Counter()
                book = open_book(day, frame.index.tolist(), stats)
                frame = frame.join(book, validate='one_to_one').reset_index().assign(date=day)
                stats.update(seconds=active_monotonic() - started, stock_days=len(frame),
                             no_snapshot=int(frame.source_event_time.isna().sum()))
                tmp = partial.with_suffix('.tmp')
                frame.to_parquet(tmp, index=False, compression='zstd')
                os.replace(tmp, partial)
                durable_json(receipt, dict(identity=inputs.identity, stats=stats))
                print(json.dumps(dict(event='open_book_day', date=day, **stats)), flush=True)
            rows.append(frame)
            monthly.update(stats)
        if not pilot:
            pd.concat(rows, ignore_index=True).to_parquet(shard, index=False, compression='zstd')
            artifact = publish(shard, output / 'open-book' / shard.name, objects)
            durable_json(seal, dict(identity=inputs.identity, dates=list(dates), totals=monthly,
                                    artifact=artifact))
        total.update(monthly)
    return dict(total)
