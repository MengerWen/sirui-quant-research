"""Replay the two registered baselines with observed fills and delayed liquidation."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_evaluation import select_quantile_group
from algobench.ml.szse344_contract import QUANTILES
from algobench.ml.szse344_evaluation import accumulator, metrics, portfolio_day
from algobench.ml.szse344_fill_correction import (
    SideFill, fill_adjusted_returns, first_continuous_quote, window_side_fill,
)
from algobench.ml.szse344_quotes import SNAPSHOT_COLUMNS, normalize_quotes
from cleanup_s3_retired_trials import client
from recompute_szse344_absolute_returns import block_from_labels, scope_sample
from report_szse344_d19 import read_oof
from release_factor_computation_h0 import quota
from run_szse344_d19 import w5
from sirui_trading_window import active_monotonic, is_trading_day
from snapshot import io as snapshot_io
from snapshot.external_snapshot import external_gateway
from snapshot.io import DataTimeInterval
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
from sse340_evaluation import bind


ROOT = Path(__file__).resolve().parents[1]
MARKETS = {'wangly': 'szse344', 'wenjie': 'sse340'}
REGISTRY_DATE = {'szse344': '2026-11-08', 'sse340': '2026-11-09'}
STAGES = {'development': 'oof', 'seen': 'test_seen', 'unseen': 'test_unseen'}
SIDES = {'long': ('ask', 'bid'), 'short': ('bid', 'ask')}
LANES = [(strategy, q) for strategy in ('L', 'A') for q in QUANTILES]
LABEL_FIELDS = ['date', 'code', 'horizon', 'selection_eligible', 'raw_return', 'short_return',
                'mid_return', 'no_long', 'no_short', 'new_listing', 'delisting']
WINDOW_FIELDS = ['code', 'window', 'ask_mean', 'bid_mean', 'window_seconds', 'snapshot_count',
                 'no_ask_seconds', 'no_bid_seconds', 'both_missing_seconds', 'uncovered_seconds',
                 'missing_quote']
DAY_FIELDS = ['date', 'code', 'limit_up', 'limit_down', 'volume']
OUTPUT_LIMIT = 192 << 20
EXACT_PAGE_WIDTH = 24
COMPATIBLE_CARRY_REVISIONS = {'d1f82fa2c264eabc93a1be283725a2dff55485d9'}


class Inputs:
    def __init__(self, account, hot):
        self.account = account
        self.market = MARKETS[account]
        self.home = Path.home()
        filename = f'{REGISTRY_DATE[self.market]}-model-{self.market}-baseline-registration.json'
        registry = (ROOT / 'reports/2026-11' / filename).read_bytes()
        self.registry = json.loads(registry)
        self.identity = dict(registry_sha256=hashlib.sha256(registry).hexdigest())
        self.objects = self.registry['objects']
        if account == 'wangly':
            import measure_szse344_quotes as source
            self.read = source.sources.read_frame
            source.sources.HOT = hot
            (hot / 'reads').mkdir(exist_ok=True)
            context = source.load_quote_sources()
            self.reference_records = {r['month']: r for r in context['l1_manifest']['files']}
            self.identity.update(context['identity'])
            path = self.home / 'hdd-store/outputs/sirui/szse344-quotes-v3-20261104-01a1a0ce/collection.json'
            collection, digest = ObjectPublication.for_path(path).read_json(path, with_sha256=True)
            if digest != self.registry['identity']['input_hash']:
                raise ContractError('SZSE label collection hash differs from the registry')
        else:
            import sse340_sources as source
            self.read = source.read_frame
            base = source.read_json(source.BASE / 'manifest.json', source.BASE_SHA)
            increment = source.read_json(source.INCREMENT, source.INCREMENT_SHA)
            self.reference_records = {
                month: dict(r, path=str(source.BASE / r['path']))
                for month, record in base['months'].items()
                for r in record['files'] if r['dataset'] == 'universe'
            }
            self.reference_records.update({
                month: r for month, record in increment['months'].items()
                for r in record['artifacts'] if '/reference/universe/' in r['path']
            })
            self.identity.update(base_reference_sha256=source.BASE_SHA, increment_sha256=source.INCREMENT_SHA)
            record, = [r for r in self.objects if r['kind'] == 'label_collection']
            digest = record['sha256']
            collection = source.read_json(record['path'], digest)
        self.identity['collection_sha256'] = digest
        self.dates = collection['dates']
        self.labels = {r['date']: r['artifacts'] for r in collection['days']}
        if not collection['complete'] or len(self.dates) != 683 or list(self.labels) != self.dates:
            raise ContractError('Incomplete signed label calendar')
        self.read_member = bind(read_oof, w5=SimpleNamespace(v4=SimpleNamespace(sources=self)))

    def read_frame(self, record):
        return self.read(record, columns=['date', 'code', 'score'])

    @lru_cache(maxsize=3)
    def reference_month(self, month):
        record = self.reference_records.get(month)
        if record is None:
            return pd.DataFrame(columns=DAY_FIELDS).set_index(['date', 'code'])
        frame = self.read(record, columns=DAY_FIELDS)
        numeric = ['limit_up', 'limit_down', 'volume']
        frame[numeric] = frame[numeric].apply(pd.to_numeric, errors='coerce')
        return frame.set_index(['date', 'code'], verify_integrity=True).sort_index()

    def reference(self, day):
        month = self.reference_month(day[:7])
        if day not in month.index.levels[0]:
            return month.droplevel('date').iloc[:0]
        return month.loc[day]

    def predictions(self, horizon, stage, pool):
        if stage == 'development':
            records = [r for r in self.objects if r['kind'] == 'oof_prediction' and r['horizon'] == horizon]
            if len({r['id'] for r in records}) != 25 or len(records) != 25:
                raise ContractError('Expected 25 distinct signed OOF member predictions')
            first = self.read_frame(records[0])
            keys = first[['date', 'code']]
            expected = pa.Table.from_pandas(keys, preserve_index=False)
            scores = first.score.to_numpy()
            if scores.dtype != np.float32 or not np.isfinite(scores).all():
                raise ContractError('Invalid signed OOF member score')
            others = pool.map(lambda r: self.read_member(dict(prediction=r, prediction_rows=len(keys)),
                                                         expected), records[1:])
            result = keys.assign(ensemble=np.mean([scores, *others], axis=0, dtype=np.float64))
        else:
            record, = [r for r in self.objects if r['kind'] == 'test_prediction' and r['horizon'] == horizon
                       and r['id'] in (stage, f'{horizon}-{stage}')]
            result = self.read(record, columns=['date', 'code', 'ensemble'])
        if result.ensemble.dtype != np.float64 or not np.isfinite(result.ensemble).all():
            raise ContractError('Invalid frozen ensemble')
        coverage = self.registry['coverage'][STAGES[stage]]
        expected = [d for d in self.dates if coverage['start'] <= d <= coverage['end']]
        if list(result.date.drop_duplicates()) != expected or len(expected) != coverage['days']:
            raise ContractError('Frozen ensemble calendar differs')
        return result


@dataclass
class Leg:
    indices: np.ndarray
    entry: SideFill
    exit: SideFill
    old_priced: np.ndarray
    original_limit: np.ndarray
    carry_price: np.ndarray
    carry_delay: np.ndarray
    carry_time: np.ndarray
    incomplete: np.ndarray


def make_leg(side, indices, entry, exit_, reference, block):
    e, x = SIDES[side]
    entry = entry.iloc[indices]
    exit_ = exit_.iloc[indices]
    reference = reference.reindex(entry.index)
    limits = {'ask': reference.limit_up, 'bid': reference.limit_down}
    original = block.raw_return if side == 'long' else block.short_return
    blocked = block.no_long if side == 'long' else block.no_short
    entry_fill = window_side_fill(entry, limits[e], e)
    exit_fill = window_side_fill(exit_, limits[x], x)
    if not np.array_equal((entry_fill.fraction == 0), blocked[indices]):
        raise ContractError('Recovered full entry block differs from the signed labels')
    priced = np.isfinite(original[indices]) & ~blocked[indices]
    if not (np.isfinite(entry_fill.price[priced]) &
            ((exit_fill.fraction[priced] == 0) | np.isfinite(exit_fill.price[priced]))).all():
        raise ContractError('Signed trade is missing an input needed for execution correction')
    n = len(indices)
    return Leg(indices, entry_fill, exit_fill, priced, limits[x].to_numpy(float),
               np.full(n, np.nan), np.full(n, -1, dtype=np.int8),
               np.full(n, np.datetime64('NaT', 'ns')), np.zeros(n, bool))


def window_counts(entry, exit_, side):
    e, x = SIDES[side]
    entry_known = ~entry.missing_quote & entry.uncovered_seconds.eq(0)
    exit_known = ~exit_.missing_quote & exit_.uncovered_seconds.eq(0)
    no_entry = entry[f'no_{e}_seconds']
    no_exit = exit_[f'no_{x}_seconds']
    return dict(stock_days=len(entry), entry_known=int(entry_known.sum()), exit_known=int(exit_known.sum()),
                entry_missing=int((entry_known & no_entry.gt(0)).sum()),
                exit_missing=int((exit_known & no_exit.gt(0)).sum()),
                requires_carry=int((entry_known & exit_known & no_entry.lt(entry.window_seconds)
                                    & no_exit.gt(0)).sum()))


def day_input(inputs, horizon, group):
    day, frame = group
    labels = inputs.read(inputs.labels[day][horizon], columns=LABEL_FIELDS)
    block = block_from_labels(labels, frame[['date', 'code']], day, horizon)
    scores = frame.ensemble.to_numpy()
    windows = inputs.read(inputs.labels[day]['windows'], columns=WINDOW_FIELDS)
    entry = windows.loc[windows.window.eq('entry')].set_index('code', verify_integrity=True).sort_index()
    exit_ = windows.loc[windows.window.eq(horizon)].set_index('code', verify_integrity=True).sort_index()
    if not entry.index.equals(exit_.index) or not set(block.stock_codes) <= set(entry.index):
        raise ContractError('Signed quote window stock keys differ')
    reference = inputs.reference(day)
    active = reference.volume.reindex(entry.index).gt(0)
    market = {side: window_counts(entry.loc[active], exit_.loc[active], side) for side in SIDES}
    entry = entry.loc[block.stock_codes]
    exit_ = exit_.loc[block.stock_codes]
    legs = {}
    for side, q, tail in (('long', .20, 'top'), ('short', .10, 'bottom')):
        indices = np.flatnonzero(select_quantile_group(scores, quantile=q, tail=tail).members)
        legs[side] = make_leg(side, indices, entry, exit_, reference, block)
    original = {}
    for q in QUANTILES:
        row = portfolio_day(scores, block.raw_return, block.no_long, block.no_short, q=q,
                            short_return=block.short_return, mid_return=block.mid_return, a_allocation='d23')
        original.update({(strategy, q): row[strategy] for strategy in ('L', 'A')})
    return SimpleNamespace(day=day, horizon=horizon, block=block, scores=scores, legs=legs,
                           original=original, market=market)


def verify_original(inputs, horizon, stage, days):
    group, = [r for r in inputs.registry['ensemble_results'] if (r['horizon'], r['stage']) == (horizon, stage)]
    expected = {(r['strategy'], r['q']): r for r in group['metrics'] if r['subset'] == 'all'}
    if set(expected) != set(LANES):
        raise ContractError('Original registry lacks a full-market L/A cell')
    for lane, ref in expected.items():
        actual = metrics(accumulator([d.original[lane] for d in days]))
        if any(value != ref[k] for k, value in actual.items()):
            raise ContractError(f'Original replay mismatch: {horizon}/{stage}/{lane}')


def add_trading_tail(days):
    end = date.fromisoformat(days[-1])
    tail = []
    while len(tail) < 5:
        end += timedelta(days=1)
        if is_trading_day(end):
            tail.append(end.isoformat())
    return [*days, *tail]


def windows_for_day(day, *, afternoon):
    if afternoon:
        return ('13:00:00', '13:05:00'), ('13:05:00', '14:57:00')
    return ('09:30:00', '09:35:00'), ('09:35:00', '11:30:00')


def exact_page_sql(builder, spec):
    sql = builder(spec)
    if len(spec.codes) == 1:
        return sql
    if len(spec.codes) > EXACT_PAGE_WIDTH:
        raise ContractError('Carry page exceeds the exact code range budget')
    ranges = []
    for code in sorted(spec.codes):
        if ranges and int(code) == int(ranges[-1][1]) + 1:
            ranges[-1] = ranges[-1][0], code
        else:
            ranges.append((code, code))
    predicate = ' OR '.join(f"(code >= '{lo}' AND code <= '{hi}')" for lo, hi in ranges)
    return sql.removesuffix(';') + ' AND (' + predicate + ');'


@contextmanager
def exact_carry_gateway(day, columns):
    with external_gateway(day, columns, history=False, date_column='date', physical={}):
        builder = snapshot_io.build_select_sql
        with patch.object(snapshot_io, 'build_select_sql', lambda spec: exact_page_sql(builder, spec)):
            yield


def resolve_session(day, pending, start, end, log, *, require_trade=False):
    if not pending:
        return {}
    codes = sorted({c for c, _ in pending})
    start, end = (pd.Timestamp(f'{day} {clock}') for clock in (start, end))
    intervals = (DataTimeInterval(str(start), str(end)),)
    columns = (*SNAPSHOT_COLUMNS, 'total_volume') if require_trade else SNAPSHOT_COLUMNS
    found, covered, traded = {}, set(), set()
    with exact_carry_gateway(day, columns):
        plan = QueryPlan.for_research(day, codes, tables=('snapshot',), columns_by_table={'snapshot': columns},
                                     data_time_intervals_by_table={'snapshot': intervals},
                                     code_range_page_size=EXACT_PAGE_WIDTH, adaptive_page_size=False)
        for stock in iter_raw_day_by_code(plan, arrow_threads=2, telemetry_sink=lambda t: log.append(asdict(t))):
            quotes = normalize_quotes(stock.snapshot, day=day, codes=[stock.code])
            if not quotes.empty:
                covered.add(stock.code)
            if require_trade and pd.to_numeric(stock.snapshot.total_volume, errors='coerce').gt(0).any():
                traded.add(stock.code)
            for side in SIDES:
                key = (stock.code, side)
                if key in pending:
                    result = first_continuous_quote(quotes, side=side, start=start, end=end, halted=False)
                    if result is not None:
                        stamp, price = result
                        found[key] = str(stamp), price
    return found, covered, traded


def lots_for_day(day):
    for side, leg in day.legs.items():
        carry = leg.old_priced & (leg.entry.fraction > 0) & (leg.exit.fraction < 1)
        for i in np.flatnonzero(carry):
            yield (str(day.block.stock_codes[leg.indices[i]]), side), (day, leg, int(i))


def carry_day(inputs, day, prior, same_day):
    log = []
    volume = inputs.reference(day).volume
    unknown = {key for key in prior if key[0] not in volume.index or pd.isna(volume[key[0]])}
    known_prior = {key for key in prior - unknown if volume[key[0]] > 0}
    if any(code not in volume.index or not volume[code] > 0 for code, _ in same_day):
        raise ContractError('Same-day carry position lacks signed active reference')
    prior_fill, same_day_fill = {}, {}
    seen_am, seen_pm = set(), set()
    for start, end in windows_for_day(day, afternoon=False):
        pending = known_prior - prior_fill.keys()
        if pending:
            found, covered, _ = resolve_session(day, pending, start, end, log)
            prior_fill.update(found)
            seen_am.update(covered)
    for start, end in windows_for_day(day, afternoon=True):
        pending = (known_prior - prior_fill.keys()) | (same_day - same_day_fill.keys())
        if pending:
            found, covered, _ = resolve_session(day, pending, start, end, log)
            prior_fill.update({k: v for k, v in found.items() if k in known_prior and k not in prior_fill})
            same_day_fill.update({k: v for k, v in found.items() if k in same_day})
            seen_pm.update(covered)
    unknown_seen, unknown_trade, unknown_fill = set(), set(), {}
    for start, end in (('09:30:00', '11:30:00'), ('13:00:00', '14:57:00')):
        if unknown:
            found, covered, traded = resolve_session(day, unknown, start, end, log, require_trade=True)
            unknown_fill.update({k: v for k, v in found.items() if k not in unknown_fill})
            unknown_seen.update(covered)
            unknown_trade.update(traded)
    prior_fill.update({k: v for k, v in unknown_fill.items() if k[0] in unknown_trade})
    incomplete_prior = {key for key in known_prior if key[0] not in seen_am | seen_pm}
    incomplete_prior.update(key for key in unknown if key[0] not in unknown_seen & unknown_trade)
    incomplete_same_day = {key for key in same_day if key[0] not in seen_pm}

    def encode(found):
        return [[*key, *value] for key, value in sorted(found.items())]

    return dict(prior=encode(prior_fill), same_day=encode(same_day_fill),
                incomplete_prior=sorted(incomplete_prior), incomplete_same_day=sorted(incomplete_same_day),
                sql_queries=sum(t['query_count'] for t in log), rows=sum(t['read_rows'] for t in log),
                bytes=sum(t['bytes_read'] for t in log), sql_work_seconds=sum(t['elapsed_seconds'] for t in log))


def resolve_carry(inputs, days, control, revision, *, pilot_days=0):
    calendar = add_trading_tail(inputs.dates)
    ordinal = {day: i for i, day in enumerate(calendar)}
    scheduled = defaultdict(lambda: {'morning': defaultdict(list), 'close': defaultdict(list)})
    for day in days:
        for key, lot in lots_for_day(day):
            scheduled[day.day][day.horizon][key].append(lot)
    pending = defaultdict(list)
    total, recovered_totals, recovered, processed = Counter(), Counter(), 0, 0
    for day in calendar:
        today = scheduled.get(day)
        morning = today['morning'] if today else {}
        if pending or morning:
            identity = dict(revision=revision, inputs=inputs.identity, day=day, prior=sorted(pending),
                            same_day=sorted(morning))
            path = control / 'carry' / f'{day}.json'
            if path.exists():
                receipt = json.loads(path.read_text())
                observed_identity = receipt['identity']
                expected_identity = json.loads(json.dumps(identity))
                if observed_identity['revision'] in COMPATIBLE_CARRY_REVISIONS:
                    expected_identity['revision'] = observed_identity['revision']
                if observed_identity != expected_identity:
                    raise ContractError(f'Carry receipt identity differs: {day}')
                values = receipt['values']
                recovered += 1
                recovered_totals.update({k: values[k] for k in ('sql_queries', 'rows', 'bytes', 'sql_work_seconds')})
            else:
                values = carry_day(inputs, day, set(pending), set(morning))
                durable_json(path, dict(identity=identity, values=values))
            for source, mapping in (('prior', pending), ('same_day', morning)):
                for code, side, stamp, price in values[source]:
                    for origin, leg, i in mapping.pop((code, side)):
                        leg.carry_price[i] = price
                        leg.carry_time[i] = np.datetime64(stamp, 'ns')
                        leg.carry_delay[i] = ordinal[day] - ordinal[origin.day]
                for code, side in values['incomplete_' + source]:
                    for _, leg, i in mapping.pop((code, side)):
                        leg.incomplete[i] = True
            total.update({k: values[k] for k in ('sql_queries', 'rows', 'bytes', 'sql_work_seconds')})
            processed += 1
            print(json.dumps(dict(event='carry_day', date=day, pending=len(pending),
                                  recovered=recovered, **total)), flush=True)
            if processed == pilot_days:
                return dict(total, recovered_dates=recovered, recovered_sql=dict(recovered_totals),
                            processed_dates=processed)
        for key, lots in list(pending.items()):
            pending[key] = [lot for lot in lots if ordinal[day] - ordinal[lot[0].day] < 5]
            if not pending[key]:
                del pending[key]
        if today:
            for new in (morning, today['close']):
                for key, lots in new.items():
                    pending[key].extend(lots)
    if pending:
        raise ContractError('Carry calendar ended with positions younger than five trading days')
    return dict(total, recovered_dates=recovered, recovered_sql=dict(recovered_totals), processed_dates=processed)


def fraction_counts(values):
    return dict(missing=int((~np.isfinite(values)).sum()), zero=int((values == 0).sum()),
                up_to_quarter=int(((values > 0) & (values <= .25)).sum()),
                up_to_half=int(((values > .25) & (values <= .5)).sum()),
                up_to_three_quarters=int(((values > .5) & (values <= .75)).sum()),
                over_three_quarters=int(((values > .75) & (values < 1)).sum()),
                full=int((values == 1).sum()))


def evaluate_day(day):
    block = day.block
    old = {'long': block.raw_return, 'short': block.short_return}
    values = {mode: {side: array.copy() for side, array in old.items()}
              for mode in ('planned', 'filled', 'drop_exit_missing_biased')}
    sides, trades = {}, []
    for side, leg in day.legs.items():
        adjusted = fill_adjusted_returns(leg.entry, leg.exit, leg.carry_price, side=side)
        idx = leg.indices[leg.old_priced]
        values['planned'][side][idx] = adjusted.planned_return[leg.old_priced]
        values['filled'][side][idx] = adjusted.filled_return[leg.old_priced]
        values['drop_exit_missing_biased'][side][idx] = np.where(
            adjusted.needs_carry[leg.old_priced], np.nan, adjusted.planned_return[leg.old_priced])
        unresolved = adjusted.unresolved & leg.old_priced
        carry = adjusted.needs_carry & leg.old_priced
        sides[side] = dict(leg=leg, unresolved=unresolved, carry=carry)
        trades.append(pd.DataFrame(dict(date=day.day, code=block.stock_codes[leg.indices], side=side,
            f_in=adjusted.f_in, f_out=adjusted.f_out, carry_price=leg.carry_price, carry_time=leg.carry_time,
            carry_delay=leg.carry_delay, original_exit_limit=np.where(carry, leg.original_limit, np.nan),
            planned_return=np.where(leg.old_priced, adjusted.planned_return,
                                    np.where(adjusted.f_in == 0, 0., np.nan)),
            filled_return=np.where(leg.old_priced, adjusted.filled_return, np.nan),
            needs_carry=carry, unresolved=unresolved, incomplete_source=leg.incomplete)))

    def exposure(side, q):
        info = sides[side]
        leg = info['leg']
        tail = 'top' if side == 'long' else 'bottom'
        member = select_quantile_group(day.scores, quantile=q, tail=tail).members[leg.indices]
        fi, fo = leg.entry.fraction[member], leg.exit.fraction[member]
        return dict(selected=int(member.sum()), entry_known=int(np.isfinite(fi).sum()),
            entry_missing=int((fi < 1).sum()), exit_known=int(np.isfinite(fo).sum()),
            exit_missing=int((fo < 1).sum()), requires_carry=int((member & info['carry']).sum()),
            unresolved=int((member & info['unresolved']).sum()),
            incomplete_source=int((member & leg.incomplete).sum()),
            f_in=fraction_counts(fi), f_out=fraction_counts(fo))

    rows = {}
    for q in QUANTILES:
        l = exposure('long', q)
        a_long, a_short = exposure('long', q / 2), exposure('short', q / 2)
        portfolios = {}
        for mode, returns in values.items():
            portfolios[mode] = portfolio_day(day.scores, returns['long'], block.no_long, block.no_short,
                q=q, short_return=returns['short'], mid_return=block.mid_return, a_allocation='d23')
        for strategy, parts in (('L', {'long': l}), ('A', {'long': a_long, 'short': a_short})):
            result = {mode: portfolio[strategy] for mode, portfolio in portfolios.items()}
            if any(part['unresolved'] for part in parts.values()):
                result.update(planned=np.nan, filled=np.nan)
            rows[strategy, q] = dict(**result, original=day.original[strategy, q], exposure=parts)
    return rows, trades


def summarize_group(days):
    evaluated, trades = zip(*(evaluate_day(day) for day in days), strict=True)
    output = pd.concat([frame for pair in trades for frame in pair], ignore_index=True)
    lanes = []
    for strategy, q in LANES:
        rows = [r[strategy, q] for r in evaluated]
        scores = {mode: metrics(accumulator([r[mode] for r in rows]))
                  for mode in ('original', 'planned', 'filled', 'drop_exit_missing_biased')}
        paired = metrics(accumulator([r['planned'] - r['original'] for r in rows]))
        exposure = {}
        for side in rows[0]['exposure']:
            first = rows[0]['exposure'][side]
            exposure[side] = {k: sum(r['exposure'][side][k] for r in rows)
                              for k in first if k not in ('f_in', 'f_out')}
            for key in ('f_in', 'f_out'):
                exposure[side][key] = {b: sum(r['exposure'][side][key][b] for r in rows)
                                       for b in first[key]}
        lanes.append(dict(strategy=strategy, q=q, **scores, paired=paired, exposure=exposure))
    market = {side: {k: sum(d.market[side][k] for d in days) for k in days[0].market[side]} for side in SIDES}
    filled = output.loc[output.carry_delay.ge(0)]
    differences = filled.carry_price - filled.original_exit_limit
    unresolved = output.loc[output.unresolved, ['date', 'code', 'side', 'f_in', 'f_out', 'incomplete_source']]
    carry = dict(required=int(output.needs_carry.sum()), resolved=len(filled),
        delay_days={str(k): int(v) for k, v in filled.carry_delay.value_counts().sort_index().items()},
        price_difference_yuan={side: dict(count=int(x.count()),
             mean=None if x.empty else float(x.mean()), min=None if x.empty else float(x.min()),
             max=None if x.empty else float(x.max()))
             for side in SIDES for x in [differences.loc[filled.side.eq(side)].dropna()]},
        unresolved=unresolved.to_dict(orient='records'))
    return dict(lanes=lanes, market=market, carry=carry), output.drop(columns='original_exit_limit')


def publish(path, target, objects):
    with path.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    publication = ObjectPublication.for_path(target)
    if objects.absent(target.relative_to(Path.home() / 'hdd-store').as_posix()):
        publication.upload(path, target)
    if publication.readback_sha256(target) != digest:
        raise ContractError(f'Published result differs: {target}')
    return dict(path=str(target), bytes=path.stat().st_size, sha256=digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', required=True, type=Path)
    stages = parser.add_mutually_exclusive_group()
    stages.add_argument('--inventory-only', action='store_true')
    stages.add_argument('--pilot-days', type=int, default=0)
    args = parser.parse_args()
    if args.pilot_days < 0:
        parser.error('--pilot-days must be nonnegative')
    account = Path.home().name
    if (account not in MARKETS or Path.cwd() != ROOT
            or subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip() != args.revision
            or subprocess.check_output(['git', 'branch', '--show-current'], text=True).strip() != 'main'
            or subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all'], text=True)):
        raise ContractError('Run requires the clean, published account checkout')
    scope = w5.queue.scope_path()
    cpu_quota, period = map(int, (scope / 'cpu.max').read_text().split())
    if cpu_quota > 8 * period or int((scope / 'memory.swap.max').read_text()):
        raise ContractError('D2e requires a guarded scope with at most eight cores and swap disabled')
    control = args.control.resolve()
    if control.parent != Path('/tmp') or not control.name.startswith(f'{account}-d2e-fill-'):
        raise ContractError('Use an account-scoped D2e control directory under /tmp')
    started = active_monotonic()
    resources = scope_sample()
    control.mkdir(mode=0o700, exist_ok=True)
    objects = client(account)
    account_info = objects.account()
    used = account_info['size']
    limit = account_info['details']['quota']['quota']
    personal = quota()['available_bytes']
    hot = shutil.disk_usage(control).free
    if used + OUTPUT_LIMIT + (1 << 30) > limit or personal < 1 << 30 or hot < 1 << 30:
        raise ContractError('D2e storage headroom is insufficient')
    admission = dict(account_bytes=used, account_limit=limit, ext4_free=personal,
                     hot_free=hot, output_limit=OUTPUT_LIMIT)
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    inputs = Inputs(account, control)
    results = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for horizon in ('morning', 'close'):
            for stage in STAGES:
                predictions = inputs.predictions(horizon, stage, pool)
                groups = predictions.groupby('date', sort=False, observed=True)
                days = list(pool.map(lambda g: day_input(inputs, horizon, g), groups))
                verify_original(inputs, horizon, stage, days)
                results[horizon, stage] = days
                print(json.dumps(dict(event='original_verified', horizon=horizon, stage=stage, days=len(days),
                    carry_lots=sum(1 for day in days for _ in lots_for_day(day)))), flush=True)
    del predictions, groups
    inventory = {f'{horizon}/{stage}': sum(1 for day in days for _ in lots_for_day(day))
                 for (horizon, stage), days in results.items()}
    if args.inventory_only:
        first_sessions = set()
        calendar = add_trading_tail(inputs.dates)
        next_day = dict(zip(calendar, calendar[1:]))
        for days in results.values():
            for day in days:
                first_date = day.day if day.horizon == 'morning' else next_day[day.day]
                for (code, _), _lot in lots_for_day(day):
                    first_sessions.add((first_date, day.horizon, code))
        starts = Counter(horizon for _, horizon, _ in first_sessions)
        print(json.dumps(dict(event='inventory', account=account, original_cells=48, carry_lots=inventory,
                              first_stock_sessions=dict(starts),
                              elapsed=active_monotonic() - started, resources=scope_sample())), flush=True)
        return
    carry_start = active_monotonic()
    carried = resolve_carry(inputs, [d for days in results.values() for d in days], control,
                            args.revision, pilot_days=args.pilot_days)
    if args.pilot_days:
        print(json.dumps(dict(event='pilot', account=account, carry=carried, admission=admission,
                              carry_seconds=active_monotonic() - carry_start, resources=scope_sample())),
              flush=True)
        return
    root = Path.home() / 'hdd-store/outputs/sirui' / control.name
    groups, published = {}, 0
    for (horizon, stage), days in results.items():
        summary, frame = summarize_group(days)
        path = control / f'{horizon}-{stage}.parquet'
        pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), path, compression='zstd')
        published += path.stat().st_size
        if published + (8 << 20) > OUTPUT_LIMIT:
            raise ContractError('D2e result exceeds its storage envelope')
        summary['artifact'] = publish(path, root / path.name, objects)
        groups[f'{horizon}/{stage}'] = summary
    summary = dict(schema='baseline-d2e-fill-correction-v1', revision=args.revision, account=account,
        inputs=inputs.identity, original_cells=48, inventory=inventory, admission=admission,
        carry_sql=carried, groups=groups, phase_seconds=active_monotonic() - started,
        resources_before=resources, resources_after=scope_sample(), payload_bytes=published,
        configured_cores=cpu_quota / period, memory_max_bytes=int((scope / 'memory.max').read_text()))
    path = control / 'summary.json'
    durable_json(path, summary)
    print(json.dumps(dict(event='complete', **publish(path, root / path.name, objects))), flush=True)


if __name__ == '__main__':
    main()
