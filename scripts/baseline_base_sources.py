"""Signed input assembly for the CSI 2000 base-position replay."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import lzma
from pathlib import Path

import numpy as np
import pandas as pd

from algobench.artifact_io import ObjectPublication
from algobench.ml.contracts import ContractError
from audit_base_position_events import events, load_sources
from audit_csi2000_pit import EVIDENCE, schedule, signed_response
from baseline_base_evaluation import ExecutionDay, HORIZONS, PriceDay
from baseline_fill_evaluation import eligible
from baseline_fill_inputs import recover_windows
from baseline_fill_replay import WINDOW_CLOCKS, correct_unknown_windows
from replay_baseline_d2e_fills import ROOT, SIDES, STAGES


START, END = '2024-07-01', '2026-10-30'
SUFFIX = {'wangly': '.XSHE', 'wenjie': '.XSHG'}
P0 = ROOT / 'reports/2026-11/2026-11-12-baseline-base-position-p0'
OLD_RUNS = ROOT / 'reports/2026-11/2026-11-11-baseline-fill-rules-rerun.json'
FACTOR_SOURCE = P0 / 'rq-factor-events.json.xz'
MARKET_PRICE_COLUMNS = ['date', 'code', 'open', 'close', 'prev_close', 'volume', 'de_listed_date']


def schedule_inputs():
    receipt = json.loads((EVIDENCE / 'probe.json').read_bytes())
    calendar = signed_response(receipt, 'trading-calendar')
    rows, _ = load_sources()
    members = {r['date']: {k for k in r['members'] if k.endswith(tuple(SUFFIX.values()))} for r in rows}
    snapshots = {}
    for row in signed_response(receipt, 'monthly-snapshots'):
        day = row['date'][:10]
        weights = {r['order_book_id']: r['weight'] for r in row['data'] if r['order_book_id'] in members[day]}
        if weights.keys() != members[day] or day in snapshots:
            raise ContractError(f'Invalid signed weight coverage: {day}')
        snapshots[day] = weights
    daily, planned, pending = schedule(calendar, members, snapshots,
                                       {r['effective_date'] for r in events(rows)}, START, END)
    if len(daily) != 566 or len(planned) != 21:
        raise ContractError('Expected 566 sessions and 21 planned opens')
    return [row['date'] for row in daily], members, snapshots, planned, pending


def previous_replay(inputs, readback_hash):
    account = inputs.account
    name = f'{account}-d2e-fill-f1f9-20261111-01a1c956'
    receipt = Path('/tmp') / name / 'readback.json'
    raw = receipt.read_bytes()
    if sha256(raw).hexdigest() != readback_hash:
        raise ContractError(f'F1–F9 receipt hash differs: {account}')
    signed = json.loads(raw)
    root = Path.home() / 'hdd-store/outputs/sirui' / name
    expected = json.loads(OLD_RUNS.read_bytes())['markets'][account]
    if signed['root'] != str(root) or signed['account'] != account:
        raise ContractError(f'F1–F9 receipt account or root differs: {account}')
    summary, digest = ObjectPublication.for_path(root).read_json(root / 'summary.json', with_sha256=True)
    if (digest != signed['summary']['sha256'] or summary['inputs'] != inputs.identity
            or summary['artifacts'] != expected['artifacts'] or signed['open']['inputs'] != inputs.identity):
        raise ContractError(f'F1–F9 source identity differs: {account}')
    open_book = {Path(r['path']).stem: r for r in signed['retained']
                 if Path(r['path']).parent == root / 'open-book'}
    return open_book, summary['artifacts'], digest


def select_predictions(inputs, dates, members):
    suffix = SUFFIX[inputs.account]
    wanted = {day: {c[:6] for c in members[day] if c.endswith(suffix)} for day in dates}
    scored = {}
    segments = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for label, stage in STAGES.items():
            for horizon in HORIZONS:
                frame = inputs.predictions(horizon, label, pool)
                for day, group in frame.groupby('date', sort=False, observed=True):
                    if day in wanted:
                        chosen = group.loc[group.code.isin(wanted[day]), ['code', 'ensemble']]
                        scored[day, horizon] = chosen.set_index('code', verify_integrity=True).ensemble
                        segments[day] = stage
    return scored, segments


def window_rows(inputs, day, state, predictions, carry, stats):
    candidates = sorted(set().union(*(s.index for s in predictions.values())))
    state = state.reindex(candidates)
    allowed = state.index[eligible(state)]
    if allowed.empty:
        return []
    fills = recover_windows(inputs.windows(day), inputs.reference(day), allowed)
    signed_codes = {key: set(rows.index) for key, rows in carry.items()}
    for (window, book_side), frame in fills.items():
        keys = list(predictions.values()) if window == 'entry' else [predictions[window]]
        frame['in_label_universe'] = frame.index.isin(set().union(*(x.index for x in keys)))
        # The existing carry object already signs the actual entry and all exits.
        if window == 'entry':
            direction, = (name for name, sides in SIDES.items() if sides[0] == book_side)
            needs_entry = set().union(*(set(score.index) - signed_codes.get((h, direction), set())
                                        for h, score in predictions.items()))
            eligible_signed = set(frame.index) - needs_entry
        else:
            direction, = (name for name, sides in SIDES.items() if sides[1] == book_side)
            eligible_signed = signed_codes.get((window, direction), set())
        frame.loc[frame.index.isin(eligible_signed), 'in_label_universe'] = False
    correct_unknown_windows(day, fills, pd.Series(True, index=allowed), stats)
    chunks = []
    for horizon, predicted in predictions.items():
        codes = allowed.intersection(predicted.index)
        frame = predicted.reindex(codes).rename('score').to_frame()
        for side, (entry, exit_) in SIDES.items():
            for field, selector in (('entry', ('entry', entry)), ('exit', (horizon, exit_))):
                columns = fills[selector].loc[codes, ['fraction', 'price']]
                frame = frame.join(columns.add_prefix(f'{side}_{field}_'))
            part = carry.get((horizon, side))
            if part is not None:
                overlap = codes.intersection(part.index)
                frame.loc[overlap, f'{side}_entry_fraction'] = part.entry_fraction.reindex(overlap)
                frame.loc[overlap, f'{side}_entry_price'] = part.entry_price.reindex(overlap)
            without_carry = ~codes.isin(part.index) if part is not None else np.ones(len(codes), bool)
            missing = without_carry & frame[f'{side}_entry_fraction'].gt(0) & frame[f'{side}_exit_fraction'].lt(1)
            if missing.any():
                raise ContractError(f'Open exit needs carry recovery: {day}/{horizon}/{side}, {int(missing.sum())} codes')
        chunks.append(frame.reset_index().assign(date=day, horizon=horizon))
    return chunks


def replay_month(inputs, dates, open_record, corrections, carry, scores):
    inputs_for_month = inputs.read(open_record)
    if not corrections.empty:
        master = inputs_for_month.set_index(['date', 'code'], verify_integrity=True)
        part = corrections.loc[corrections.date.isin(dates)].set_index(['date', 'code'], verify_integrity=True)
        master.loc[part.index, part.columns] = part
        inputs_for_month = master.reset_index()
    state = {day: part.set_index('code', verify_integrity=True)
             for day, part in inputs_for_month.groupby('date', sort=False)}
    grouped_carry = {(day, horizon, side): parts.set_index('code', verify_integrity=True)
                     for (day, horizon, side), parts in carry.loc[carry.date.isin(dates)].groupby(
                         ['date', 'horizon', 'side'], sort=False)}
    chunks = []
    stats = Counter()
    for day in dates:
        by_horizon = {h: scores[day, h] for h in HORIZONS}
        parts = {(h, side): grouped_carry[day, h, side] for h in HORIZONS for side in SIDES
                 if (day, h, side) in grouped_carry}
        chunks.extend(window_rows(inputs, day, state[day], by_horizon, parts, stats))
    if not chunks:
        raise ContractError('Prepared month contains no scored, executable signals')
    return pd.concat(chunks, ignore_index=True), dict(stats)


def read_price_sources(inputs, dates, codes):
    if inputs.account != 'wangly':
        raise ContractError('The signed cross-market L1 manifest belongs to wangly')
    wanted = set(dates)
    records = [inputs.reference_records[month] for month in sorted({day[:7] for day in dates})]

    def read(record):
        frame = inputs.read(record, columns=MARKET_PRICE_COLUMNS)
        frame['date'] = frame.date.astype(str).str[:10]
        frame['code'] = frame.code.astype(str).str.zfill(6)
        frame = frame.loc[frame.date.isin(wanted) & frame.code.isin(codes)].copy()
        return frame

    with ThreadPoolExecutor(max_workers=4) as pool:
        prices = pd.concat(pool.map(read, records), ignore_index=True)
    if prices.duplicated(['date', 'code']).any():
        raise ContractError('Duplicate cross-market reference rows')
    return prices, records


def build_price_days(prices, codes, dates, members, snapshots, plan, stages):
    codes = pd.Index(codes)
    code_index = {c: i for i, c in enumerate(codes)}
    compressed = FACTOR_SOURCE.read_bytes()
    manifest = json.loads((P0 / 'manifest.json').read_bytes())
    record, = (r for r in manifest['files'] if r['path'] == FACTOR_SOURCE.name)
    if sha256(compressed).hexdigest() != record['sha256']:
        raise ContractError('Company action factor hash differs')
    actions = json.loads(lzma.decompress(compressed))
    if actions['cutoff'] != END or set(actions['codes']) != set().union(*members.values()):
        raise ContractError('Company action factor coverage differs')
    current = np.ones(len(codes))
    actions_on_day = {}
    price_days = sorted(set(prices.date))
    first_price_day = price_days[0]
    for event in sorted(actions['events'], key=lambda x: x['ex_date']):
        day, code = event['ex_date'][:10], event['order_book_id'][:6]
        i = code_index[code]
        factor = float(event['ex_cum_factor'])
        if day < first_price_day:
            current[i] = factor
            continue
        position = bisect_left(price_days, day)
        if position < len(price_days):
            actions_on_day.setdefault(price_days[position], []).append((i, factor))
    exits = pd.to_datetime(prices.de_listed_date, errors='coerce')
    retire_dates = prices.assign(de_listed_date=exits).dropna(
        subset=['de_listed_date']).groupby('code').de_listed_date.min()
    last = np.full(len(codes), np.nan)
    close_at = {}
    opens = {r['execution_date']: r['snapshot_date'] for r in plan}
    prior_snapshots = set(opens.values())
    days = []
    for day, group in prices.groupby('date', sort=True):
        for i, factor in actions_on_day.get(day, ()):
            current[i] = factor
        grid = group.set_index('code', verify_integrity=True).reindex(codes)
        opening, closing, prior, volume = (pd.to_numeric(grid[c]).to_numpy(float)
                                           for c in ('open', 'close', 'prev_close', 'volume'))
        halted = volume == 0
        tradable = np.isfinite(opening) & (opening > 0) & (volume > 0)
        known_halt_mark = np.where(np.isfinite(prior) & (prior > 0), prior * current, last)
        mark_open = np.where(tradable, opening * current, np.where(halted, known_halt_mark, np.nan))
        mark_close = np.where(np.isfinite(closing) & (closing > 0), closing * current,
                              np.where(halted, known_halt_mark, np.nan))
        retired = np.flatnonzero(codes.isin(retire_dates.index[retire_dates.le(pd.Timestamp(day))]))
        tradable[retired] = False
        mark_open[retired] = mark_close[retired] = 0.
        last = np.where(np.isfinite(mark_close), mark_close, last)
        if day in prior_snapshots:
            close_at[day] = mark_close
        if day not in stages:
            continue
        source = opens.get(day)
        weights = None
        if source:
            if source >= day or source not in close_at:
                raise ContractError(f'Missing prior snapshot reference: {source}/{day}')
            weights = np.zeros(len(codes))
            for code, weight in snapshots[source].items():
                weights[code_index[code[:6]]] = weight
        days.append(PriceDay(day, int(pd.Timestamp(day).value), stages[day], mark_open, mark_close,
                             current.copy(), tradable,
                             codes.isin({code[:6] for code in members[day]}), retired,
                             weights, close_at.get(source)))
    if [day.date for day in days] != dates:
        raise ContractError('Price days and evaluation calendar differ')
    return days


def model_days(signals, carry, days, codes, *, inactive=()):
    index = pd.Index(codes)
    groups = {(d, h): group.set_index('code', verify_integrity=True)
              for (d, h), group in signals.groupby(['date', 'horizon'], sort=False)}
    by_entry = {}
    day_by_stamp = {day.stamp: day for day in days}
    selected_keys = set(zip(signals.date, signals.horizon, signals.code))
    if carry.duplicated(['date', 'horizon', 'code', 'side']).any():
        raise ContractError('Duplicate signed carry identity')
    for row in carry.itertuples(index=False):
        if (row.date, row.horizon, row.code) not in selected_keys:
            continue
        identity = row.date, row.horizon
        location = index.get_loc(row.code)
        if row.terminal == 'delisted' and days[0].stamp <= row.terminal_stamp <= days[-1].stamp:
            terminal = day_by_stamp.get(row.terminal_stamp)
            if terminal is None or location not in terminal.retired:
                raise ContractError(f'F5 terminal date mismatches the signed reference: {row.code}')
        by_entry.setdefault(identity, {})[location, row.side] = tuple(
            zip(row.exit_stamp, row.exit_fraction, row.exit_price, strict=True))
    empty = signals.iloc[:0].set_index('code')
    inactive = set(inactive) - set(signals.date)
    models = {}
    for horizon in HORIZONS:
        result = []
        for day in days:
            if day.date in inactive:
                rows = empty.reindex(index)
            else:
                rows = groups[day.date, horizon].reindex(index)
            def parts(field):
                series = {side: rows[f'{side}_{field}'] for side in SIDES}
                return {side: (s.fillna(0) if field.endswith('fraction') else s).to_numpy(float)
                        for side, s in series.items()}
            result.append(ExecutionDay(rows.score.to_numpy(float), rows.score.notna().to_numpy(),
                parts('entry_fraction'), parts('entry_price'), parts('exit_fraction'),
                parts('exit_price'), by_entry.get((day.date, horizon), {}),
                day.stamp + WINDOW_CLOCKS[horizon][1]))
        models[horizon] = result
    return models
