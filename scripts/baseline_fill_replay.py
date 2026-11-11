"""Recover trading windows and replay delayed exits once per stock, side and horizon."""
from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
import json

import numpy as np
import pandas as pd

from algobench.durable_control import durable_json
from algobench.ml.baseline_fill_rules import (
    CLOSE_AM, CLOSE_PM, DECISION, MINUTE, OPEN_AM, OPEN_PM, SECOND, ExitSlice, Position, QuoteSide,
)
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_evaluation import portfolio_day
from algobench.ml.szse344_quotes import normalize_quotes
from baseline_fill_inputs import query, recover_windows
from replay_baseline_d2e_fills import SIDES, STAGES, is_trading_day, verify_original
from recompute_szse344_absolute_returns import block_from_labels


WINDOW_CLOCKS = {'entry': (DECISION, DECISION + MINUTE), 'morning': (CLOSE_AM - 30 * MINUTE, CLOSE_AM),
                 'close': (CLOSE_PM - 30 * MINUTE, CLOSE_PM)}
SESSIONS = ((OPEN_AM, CLOSE_AM), (OPEN_PM, CLOSE_PM))
MODES = ('main', 'scheduled')


@dataclass
class StockDay:
    day: str
    horizon: str
    stage: str
    block: object
    scores: np.ndarray
    state: pd.DataFrame
    fills: dict
    reasons: np.ndarray
    original: dict


def frame_for(day, horizon, stage, predictions, labels, fills, state):
    block = block_from_labels(labels, predictions[['date', 'code']], day, horizon)
    codes = block.stock_codes
    labels = labels.set_index('code').loc[codes]
    scores = predictions.ensemble.to_numpy()
    original = {}
    from replay_baseline_d2e_fills import QUANTILES
    for q in QUANTILES:
        result = portfolio_day(scores, block.raw_return, block.no_long, block.no_short, q=q,
                               short_return=block.short_return, mid_return=block.mid_return,
                               a_allocation='d23')
        original.update({(strategy, q): result[strategy] for strategy in ('L', 'A')})
    aligned = {key: part.reindex(codes) for key, part in fills.items() if key[0] in ('entry', horizon)}
    return StockDay(day, horizon, stage, block, scores, state.reindex(codes), aligned,
                    labels.exclusion_reason.fillna('').astype(str).to_numpy(), original)


def book_sides(day, code, raw, end):
    quotes = normalize_quotes(raw, day=day, codes=[code])
    times = quotes.source_event_time.to_numpy(dtype='datetime64[ns]').astype(np.int64)
    times -= pd.Timestamp(day).value
    latest = quotes.loc[quotes.last_price.gt(0), ['source_event_time', 'last_price']]
    mark = (int(latest.iloc[-1].source_event_time.value), float(latest.iloc[-1].last_price)) if len(latest) else None
    return {side: QuoteSide(times, quotes[f'{side}_price_1'], quotes[f'{side}_qty_1'], end)
            for side in ('bid', 'ask')}, mark


def correct_unknown_windows(day, fills, active, stats):
    """Use observed duration for unpriced, uncovered or interrupted signed windows."""
    for window, (start, end) in WINDOW_CLOCKS.items():
        codes = set()
        for side in ('bid', 'ask'):
            frame = fills[window, side]
            unknown = frame.fraction.isna() | (frame.fraction.gt(0) & ~frame.price.gt(0))
            codes.update(frame.index[unknown & active & frame.in_label_universe])
        for code, raw in query(day, codes, [(start - 3 * SECOND, end)], stats, sparse=True):
            series, _ = book_sides(day, code, raw, end)
            for side, quotes in series.items():
                duration, price = quotes.measure(start, end)
                fills[window, side].loc[code, ['fraction', 'price']] = (
                    duration / (end - start), price if duration else np.nan)
        for side in ('bid', 'ask'):
            frame = fills[window, side]
            unknown = frame.fraction.isna() | (frame.fraction.gt(0) & ~frame.price.gt(0))
            frame.loc[unknown, 'fraction'] = 0.


def prepare(inputs, states, dates, control, *, pilot=False):
    """Read each signed day once across the two horizons."""
    daily, stage_of = {}, {}
    predictions = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for stage, kind in STAGES.items():
            cov = inputs.registry['coverage'][kind]
            stage_of.update({d: stage for d in dates if cov['start'] <= d <= cov['end']})
            for horizon in ('morning', 'close'):
                scores = inputs.predictions(horizon, stage, pool)
                predictions[horizon, stage] = {day: part for day, part in scores.groupby('date', sort=False, observed=True)
                                              if day in stage_of and stage_of[day] == stage}

        def load(day):
            windows = inputs.windows(day)
            ref = inputs.reference(day)
            state = states[day]
            labels = {horizon: inputs.label(day, horizon) for horizon in ('morning', 'close')}
            recovered = recover_windows(windows, ref, state.index)
            for (window, side), frame in recovered.items():
                label = labels['morning' if window == 'entry' else window]
                frame['in_label_universe'] = frame.index.isin(label.code)
            return day, windows, ref, state, labels, recovered

        stats = Counter()
        for offset in range(0, len(dates), 8):
            for day, windows, ref, state, labels, fills in pool.map(load, dates[offset:offset + 8]):
                active = ~state.halted & ~state.reference_missing
                correct_unknown_windows(day, fills, active, stats)
                stage = stage_of[day]
                daily[day] = {h: frame_for(day, h, stage, predictions[h, stage][day],
                                            labels[h], fills, state) for h in ('morning', 'close')}
            if offset % 64 == 0 or offset + 8 >= len(dates):
                print(json.dumps(dict(event='prepared_days', days=len(daily), **stats)), flush=True)
    if not pilot:
        for horizon in ('morning', 'close'):
            for stage in STAGES:
                verify_original(inputs, horizon, stage, [daily[d][horizon] for d in dates if stage_of[d] == stage])
    return daily, dict(stats)


def make_positions(daily):
    positions, scheduled = {}, defaultdict(list)
    for day, entries in daily.items():
        midnight = int(pd.Timestamp(day).value)
        for horizon, data in entries.items():
            end = WINDOW_CLOCKS[horizon][1]
            for side, (entry_side, exit_side) in SIDES.items():
                entry = data.fills['entry', entry_side]
                exit_ = data.fills[horizon, exit_side]
                needed = entry.fraction.gt(0) & exit_.fraction.lt(1)
                for index in np.flatnonzero(needed.to_numpy()):
                    code = data.block.stock_codes[index]
                    opening, closing = entry.iloc[index], exit_.iloc[index]
                    key = (day, horizon, side, int(index))
                    positions[key] = {mode: Position(side, opening.fraction, opening.price) for mode in MODES}
                    for lot in positions[key].values():
                        lot.fill(ExitSlice(midnight + end, closing.fraction, closing.price))
                    scheduled[day].append((code, key))
    return positions, scheduled


def calendar_until(days, data_through, *, signed_days=()):
    end = date.fromisoformat(data_through)
    current = date.fromisoformat(days[0])
    if end < date.fromisoformat(days[-1]):
        raise ContractError('Terminal snapshot date precedes the evaluation calendar')
    signed = set(signed_days)
    signed_end = max(signed, default='')
    while current <= end:
        day = current.isoformat()
        is_session = day in signed if day <= signed_end else is_trading_day(current)
        if is_session:
            yield day
        current += timedelta(days=1)


def verified_data_end(account, evaluation_end, requested, *, signed_days=()):
    codes = (['000001', '000002', '300059', '300750'] if account == 'wangly'
             else ['600000', '600036', '600519', '601318'])
    stats = Counter()
    candidates = list(calendar_until([evaluation_end], requested, signed_days=signed_days))
    for day in reversed(candidates):
        found = 0
        for code, raw in query(day, codes, [(CLOSE_PM - MINUTE, CLOSE_PM)], stats, sparse=True):
            quotes = normalize_quotes(raw, day=day, codes=[code])
            if quotes.last_price.gt(0).any():
                found += 1
        if found >= 2:
            print(json.dumps(dict(event='snapshot_endpoint', date=day, anchors=found, **stats)), flush=True)
            return day, dict(stats)
    raise ContractError('The snapshot source does not cover the end of evaluation')


def delayed_session(day, session, demands, stats):
    start, end = session
    midpoint = CLOSE_AM - 30 * MINUTE if start == OPEN_AM else CLOSE_PM - 30 * MINUTE
    early_end = start + 5 * MINUTE
    responses = {}
    incomplete = {}

    def encode(tranches):
        return [[s.stamp, s.fraction, s.price] for s in tranches]

    main_codes = [code for code, groups in demands.items() if any(mode == 'main' for mode, _ in groups)]
    scheduled_codes = [code for code, groups in demands.items() if any(mode == 'scheduled' for mode, _ in groups)]
    for code, raw in query(day, main_codes, [(start, early_end)], stats, sparse=True):
        early, mark = book_sides(day, code, raw, early_end)
        fills = {}
        for mode, side in demands[code]:
            if mode != 'main':
                continue
            first = encode(early[SIDES[side][1]].minute_slices(start))
            if first and first[-1][1] == 1:
                fills[mode + '/' + side] = first
            else:
                incomplete.setdefault(code, []).append(side)
        responses[code] = dict(fills=fills, mark=mark)
    for code, raw in query(day, list(incomplete), [(start, end)], stats, sparse=True):
        series, mark = book_sides(day, code, raw, end)
        for side in incomplete[code]:
            responses[code]['fills']['main/' + side] = encode(series[SIDES[side][1]].minute_slices(start))
        if mark is not None:
            responses[code]['mark'] = mark
    for code, raw in query(day, scheduled_codes, [(midpoint - 3 * SECOND, end)], stats, sparse=True):
        series, mark = book_sides(day, code, raw, end)
        response = responses.setdefault(code, dict(fills={}, mark=None))
        for mode, side in demands[code]:
            if mode == 'scheduled':
                response['fills'][mode + '/' + side] = encode(series[SIDES[side][1]].scheduled_slice(midpoint))
        if mark is not None:
            response['mark'] = mark
    return responses


def replay_carry(inputs, daily, positions, scheduled, dates, end, control):
    pending, marks, delist_dates = defaultdict(list), {}, {}
    control = control / ('carry-signed-windows-' + end)
    control.mkdir(exist_ok=True)
    totals = Counter()
    for day in calendar_until(dates, end, signed_days=inputs.dates):
        before = int(pd.Timestamp(day).value)
        stats = Counter()
        active = inputs.reference(day)
        for code, raw in active.de_listed_date.dropna().items():
            if str(raw)[:10] >= dates[0] and str(raw)[:10] <= end:
                old = delist_dates.setdefault(code, str(raw)[:10])
                if old != str(raw)[:10]:
                    raise ContractError(f'Signed delisting date changed: {code}')
        for code in list(pending):
            delisted = delist_dates.get(code)
            if delisted and day >= delisted:
                for key in pending.pop(code):
                    for lot in positions[key].values():
                        lot.finish(stamp=before, delisted=True)
        for session in SESSIONS:
            if session[0] == OPEN_PM:
                for code, key in scheduled[day]:
                    if key[1] == 'morning':
                        pending[code].append(key)
            demands = {}
            horizon = 'morning' if session[0] == OPEN_AM else 'close'
            signed = daily.get(day, {}).get(horizon)
            for code, keys in pending.items():
                if code in active.index and active.at[code, 'volume'] == 0:
                    continue
                asks = {(mode, key[2]) for key in keys for mode, lot in positions[key].items()
                        if lot.remaining}
                if signed is not None:
                    for side in SIDES:
                        pair = ('scheduled', side)
                        frame = signed.fills[horizon, SIDES[side][1]]
                        if pair not in asks or code not in frame.index:
                            continue
                        fraction, price = frame.loc[code, ['fraction', 'price']]
                        if fraction > 0:
                            for key in keys:
                                if key[2] == side:
                                    positions[key]['scheduled'].fill(ExitSlice(before + session[1], fraction, price))
                        asks.remove(pair)
                if asks:
                    demands[code] = asks
            for code, keys in list(pending.items()):
                pending[code] = [key for key in keys if any(p.remaining for p in positions[key].values())]
                if not pending[code]:
                    del pending[code]
            if not demands:
                continue
            receipt = control / f'{day}-{session[0]}.json'
            identity = dict(inputs=inputs.identity, day=day, session=list(session), data_through=end,
                            demands={code: sorted('/'.join(pair) for pair in groups)
                                     for code, groups in sorted(demands.items())})
            if receipt.exists():
                saved = json.loads(receipt.read_text())
                original = saved['identity']
                if ({k: v for k, v in original.items() if k != 'demands'} !=
                        {k: v for k, v in identity.items() if k != 'demands'}):
                    raise ContractError(f'Carry checkpoint identity differs: {day}/{session[0]}')
                responses, work = saved['responses'], saved['sql']
                if original['demands'] != identity['demands']:
                    missing = {code: groups for code, groups in demands.items()
                               if original['demands'].get(code) != identity['demands'][code]}
                    added = Counter()
                    changed = delayed_session(day, session, missing, added)
                    responses = {code: value for code, value in responses.items() if code in demands}
                    responses.update(changed)
                    work = Counter(work)
                    work.update(added)
                    durable_json(receipt, dict(identity=identity, responses=responses, sql=work))
            else:
                work = Counter()
                responses = delayed_session(day, session, demands, work)
                durable_json(receipt, dict(identity=identity, responses=responses, sql=work))
            stats.update(work)
            for code, response in responses.items():
                if response['mark'] is not None:
                    marks[code] = response['mark']
                for key in pending[code]:
                    for mode, lot in positions[key].items():
                        for stamp, fraction, price in response['fills'].get(mode + '/' + key[2], ()):
                            lot.fill(ExitSlice(before + stamp, fraction, price))
                pending[code] = [key for key in pending[code] if any(p.remaining for p in positions[key].values())]
                if not pending[code]:
                    del pending[code]
        for code, key in scheduled[day]:
            if key[1] == 'close':
                pending[code].append(key)
        totals.update(stats)
        if stats or pending:
            print(json.dumps(dict(event='carry_date', date=day, pending_codes=len(pending), **stats)), flush=True)
    return pending, marks, delist_dates, dict(totals)


def mark_remaining(positions, pending, marks, dates, end, *, signed_days):
    """Read only remaining stock keys backwards until a latest price is observed."""
    stats = Counter()
    need = set(pending)
    for day in reversed(list(calendar_until(dates, end, signed_days=signed_days))):
        if not need:
            break
        for code, raw in query(day, need, [(9 * 60 * MINUTE, 16 * 60 * MINUTE)], stats, sparse=True):
            if raw.empty:
                continue
            frame = normalize_quotes(raw, day=day, codes=[code])
            last = frame.loc[frame.last_price.gt(0)].tail(1)
            if not last.empty:
                row = last.iloc[0]
                marks[code] = int(row.source_event_time.value), float(row.last_price)
                need.remove(code)
    if need:
        raise ContractError(f'No terminal latest price found for {sorted(need)}')
    for code, keys in pending.items():
        for key in keys:
            for lot in positions[key].values():
                lot.finish(stamp=marks[code][0], last_price=marks[code][1])
    return dict(stats)
