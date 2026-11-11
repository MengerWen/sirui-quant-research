"""Frozen-cohort diagnostics, daily scores and comparisons for the fill replay."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from algobench.artifact_io import ObjectPublication
from algobench.ml.baseline_fill_rules import DECISION, LegState
from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_evaluation import daily_rankic, select_quantile_group
from algobench.ml.szse344_evaluation import accumulator, metrics
from baseline_fill_replay import MODES
from measure_szse344_quotes import distribution
from replay_baseline_d2e_fills import LANES, SIDES


PRIOR_SHA = {'wangly': '83857d5ba87b46ab027c3502667594824802ab8f845c54dc27214dbfdd749e46',
             'wenjie': '4688adbddbb68010662980495d9b47b99a3204f1cdbcbe5b02bb8d2607a0a502'}
BUY_FEE = .9e-4
SELL_FEE = 5.9e-4


@dataclass
class Executions:
    result: np.ndarray
    entry: np.ndarray
    exit_: np.ndarray
    net: np.ndarray
    lots: dict


def ratio(side, opening, closing):
    return (closing / opening if side == 'long' else opening / closing) - 1


def executions(data, side, lots):
    e, x = SIDES[side]
    entry, exit_ = data.fills['entry', e], data.fills[data.horizon, x]
    fi, fo = entry.fraction.to_numpy(float), exit_.fraction.to_numpy(float)
    opening, closing = entry.price.to_numpy(float), exit_.price.to_numpy(float)
    values, net = np.zeros(len(fi)), np.zeros(len(fi))
    valid = (fi > 0) & (fo > 0)
    values[valid] = fi[valid] * fo[valid] * ratio(side, opening[valid], closing[valid])
    net[:] = values - fi * (BUY_FEE if side == 'long' else SELL_FEE)
    exit_notional = fi[valid] * fo[valid] * closing[valid] / opening[valid]
    net[valid] -= exit_notional * (SELL_FEE if side == 'long' else BUY_FEE)
    for i, lot in lots.items():
        values[i] = lot.planned_return()
        buy, sell = lot.turnover()
        net[i] = values[i] - BUY_FEE * buy - SELL_FEE * sell
    return Executions(values, fi, fo, net, lots)


def eligible(state):
    return (~state.halted.fillna(False).to_numpy(bool) &
            state.has_bid.fillna(False).to_numpy(bool) & state.has_ask.fillna(False).to_numpy(bool) &
            ~state.reference_missing.fillna(True).to_numpy(bool) &
            ~state.risk_warning.fillna(False).to_numpy(bool) &
            ~state.delisting_period.fillna(False).to_numpy(bool))


def leg_specs(strategy, q):
    return [('long', q)] if strategy == 'L' else [('long', q / 2), ('short', q / 2)]


def signal(scores, result, mask):
    use = mask & np.isfinite(result)
    x, y = scores[use], result[use]
    if len(x) < 2 or np.ptp(x) <= 1e-12 or np.ptp(y) == 0:
        return [None, None, len(x), int(mask.sum())]
    return [float(np.corrcoef(x, y)[0, 1]), float(daily_rankic(x, y)[0]), len(x), int(mask.sum())]


def mean(values, selected):
    return float(values[selected].mean()) if len(selected) else 0.


def static_filter_counts(state):
    predicates = {'a': state.halted.fillna(False),
        'b': ~(state.has_bid.fillna(False) & state.has_ask.fillna(False)),
        'c': state.reference_missing.fillna(True),
        'e': state.risk_warning.fillna(False) | state.delisting_period.fillna(False)}
    return dict(stock_days=len(state), **{k: int(v.sum()) for k, v in predicates.items()},
                risk_warning=int(state.risk_warning.fillna(False).sum()),
                delisting_period=int(state.delisting_period.fillna(False).sum()),
                risk_unknown=int(state.risk_warning.isna().sum()),
                delisting_unknown=int(state.delisting_period.isna().sum()),
                no_snapshot=int(state.source_event_time.isna().sum()),
                any_static_exclusion=int((~eligible(state)).sum()))


def cohort(day, side, quantile):
    scores = day.scores
    tail = 'top' if side == 'long' else 'bottom'
    selected = select_quantile_group(scores, quantile=quantile, tail=tail).members
    old = day.block.raw_return if side == 'long' else day.block.short_return
    blocked = day.block.no_long if side == 'long' else day.block.no_short
    return selected, old, blocked


def morning_state(day):
    state = day.state
    bid = state.has_bid.fillna(False).to_numpy(bool)
    ask = state.has_ask.fillna(False).to_numpy(bool)
    return np.select([state.source_event_time.isna(), ~bid & ~ask, ~bid, ~ask],
                     ['no_snapshot', 'neither', 'no_bid', 'no_ask'], default='both')


def rank_profile(day):
    missing = morning_state(day) != 'both'
    result = dict(scored=len(day.scores), missing=int(missing.sum()))
    for tail in ('top', 'bottom'):
        for q in (.01, .05, .20):
            selected = select_quantile_group(day.scores, quantile=q, tail=tail).members
            key = f'{tail}/{q:g}'
            result[key] = int(selected.sum())
            result[key + '/missing'] = int((missing & selected).sum())
    return result


def read_previous(inputs):
    root = Path.home() / f'hdd-store/outputs/sirui/{inputs.account}-d2e-fill-20261110-01a1c40e'
    path = root / 'summary.json'
    summary, digest = ObjectPublication.for_path(path).read_json(path, with_sha256=True)
    if digest != PRIOR_SHA[inputs.account]:
        raise ContractError('Previous fill report identity differs')
    for key, group in summary['groups'].items():
        fields = ['date', 'code', 'side', 'f_in', 'f_out', 'carry_price', 'planned_return', 'unresolved']
        frame = inputs.read(group['artifact'], columns=fields)
        yield key, {(day, side): part.set_index('code', verify_integrity=True)
                    for (day, side), part in frame.groupby(['date', 'side'], sort=False)}


def old_decomposition(data, side, selected, old, blocked, previous):
    indices = np.flatnonzero(selected & ~blocked & np.isfinite(old))
    if not len(indices):
        return np.zeros(3), False
    e, x = SIDES[side]
    entry, exit_ = data.fills['entry', e], data.fills[data.horizon, x]
    previous = previous.reindex(data.block.stock_codes[indices])
    if previous.unresolved.isna().any():
        raise ContractError('Previous selected cohort is incomplete')
    if previous.unresolved.any():
        return None, True
    fi, fo = previous.f_in.to_numpy(), previous.f_out.to_numpy()
    old = old[indices]
    opening = entry.signed_price.to_numpy()[indices]
    closing = exit_.signed_price.to_numpy()[indices]
    first = (fi - 1) * old
    window = np.zeros(len(indices))
    carry = np.zeros(len(indices))
    wx = (fi > 0) & (fo > 0)
    cx = (fi > 0) & (fo < 1)
    window[wx] = fi[wx] * fo[wx] * (ratio(side, opening[wx], closing[wx]) - old[wx])
    delayed = previous.carry_price.to_numpy()
    carry[cx] = fi[cx] * (1 - fo[cx]) * (ratio(side, opening[cx], delayed[cx]) - old[cx])
    combined = old + first + window + carry
    if not np.allclose(combined, previous.planned_return, rtol=1e-9, atol=5e-12):
        raise ContractError(f'Previous return decomposition differs: {data.day}/{data.horizon}/{side}')
    return np.array([first.mean(), window.mean(), carry.mean()]), False


def original_audit(data, side, quantile, execution, previous, *, with_decomposition):
    selected, old, blocked = cohort(data, side, quantile)
    carried = selected & (execution.entry > 0) & (execution.exit_ < 1)
    no_exit = selected & (execution.exit_ == 0)
    state = morning_state(data)
    by_status = defaultdict(list)
    for name in np.unique(state[carried]):
        mask = carried & (state == name)
        by_status[str(name)] = [old[mask], execution.result[mask]]
    classes = Counter()
    _, x = SIDES[side]
    source = data.fills[data.horizon, x]
    reasons = np.select([data.state.halted.fillna(False).to_numpy(bool), source.signed_fraction.eq(0),
                         source.signed_fraction.isna() & source.minute_traded_rows.gt(0),
                         source.signed_fraction.isna()],
                        ['full_day_halt', 'no_counterparty_whole_window',
                         'snapshot_gap_with_minute_trade', 'snapshot_gap_no_minute_trade'],
                        default='no_valid_price_or_stale_quote')
    classes.update(reasons[no_exit])
    effect = None
    if with_decomposition:
        effect, _ = old_decomposition(data, side, selected, old, blocked, previous)
    comparable = carried & np.isfinite(old)
    prev = previous.reindex(data.block.stock_codes)
    comparable &= prev.planned_return.notna().to_numpy() & prev.f_out.lt(1).to_numpy()
    return int(selected.sum()), by_status, classes, effect, execution.result[comparable] - prev.planned_return.to_numpy()[comparable]


def history_results(records):
    result = []
    for (stage, horizon, strategy, q), group in records.groupby(['stage', 'horizon', 'strategy', 'q'], sort=False):
        row = dict(stage=stage, horizon=horizon, strategy=strategy, q=q, calendar_days=len(group))
        for name in ('original', *MODES):
            row[name] = metrics(accumulator(group[name]))
        row['main_minus_original'] = metrics(accumulator(group.main - group.original))
        row['main_minus_scheduled'] = metrics(accumulator(group.main - group.scheduled))
        for name in ('original', *MODES):
            row[name + '_missing_dates'] = group.loc[group[name].isna(), 'date'].tolist()
        result.append(row)
    return result


def evaluate(daily, positions, previous_groups, *, membership=None, calendar):
    lookup = defaultdict(dict)
    for (day, horizon, side, i), by_mode in positions.items():
        for mode, lot in by_mode.items():
            lookup[day, horizon, side, mode][i] = lot
    stats, ranks, audits = defaultdict(Counter), defaultdict(Counter), defaultdict(list)
    states, daily_rows, leg_rows, page_rows = defaultdict(LegState), [], [], []
    terminal, close_delays = [], Counter()
    selected_lots = Counter()
    calendar = pd.DatetimeIndex(calendar)
    for day, groups in daily.items():
        midnight = int(pd.Timestamp(day).value)
        for horizon, data in groups.items():
            codes = data.block.stock_codes
            scores, ready = data.scores, eligible(data.state)
            if horizon == 'morning':
                stats[data.stage].update(static_filter_counts(data.state))
            ranks[data.stage, horizon].update(rank_profile(data))
            used = {mode: {side: executions(data, side, lookup[day, horizon, side, mode])
                           for side in SIDES} for mode in MODES}
            main = used['main']['long']
            pool = {'all': np.ones(len(codes), bool)}
            if membership is not None:
                pool.update({name: np.isin(codes, members) for name, members in membership[day].items()
                             if members is not None})
            for strategy, q in LANES:
                modes = {}
                diagnostic_keys = []
                for mode, sides in used.items():
                    values = []
                    for side, quantile in leg_specs(strategy, q):
                        key = (data.stage, horizon, strategy, q, side)
                        prior = previous_groups[horizon + '/' + data.stage][day, side]
                        if mode == 'main':
                            audits[key].append(original_audit(data, side, quantile, sides[side], prior,
                                                             with_decomposition=True))
                            diagnostic_keys.append(key)
                        value = portfolio_leg(data, sides[side], ready, states[mode, 'all', horizon, strategy, q, side],
                            quantile, side, midnight, selected_lots=selected_lots if mode == 'main' else None,
                            calendar=calendar)
                        values.append(value['gross'])
                        leg_rows.append(dict(date=day, stage=data.stage, horizon=horizon, strategy=strategy,
                                             q=q, side=side, mode=mode, **value))
                    modes[mode] = float(np.mean(values))
                if (not np.isfinite(data.original[strategy, q]) or
                        any(audits[key][-1][3] is None for key in diagnostic_keys)):
                    for key in diagnostic_keys:
                        selected, by_status, classes, _, diff = audits[key][-1]
                        audits[key][-1] = selected, by_status, classes, None, diff
                daily_rows.append(dict(date=day, stage=data.stage, horizon=horizon, strategy=strategy,
                    q=q, original=data.original[strategy, q], **modes))
            if membership is not None:
                page_rows.append(page_day(data, used['main'], ready, pool, states, midnight))
            for side, execution in used['main'].items():
                for i, lot in execution.lots.items():
                    count = selected_lots[day, horizon, side, i]
                    if not count:
                        continue
                    if lot.terminal:
                        terminal.append(dict(date=day, horizon=horizon, side=side, code=codes[i],
                            status=lot.terminal, mark_time=str(pd.Timestamp(lot.terminal_stamp)),
                            price=lot.terminal_price or None, entry_fraction=lot.entry_fraction,
                            remaining=lot.remaining, selected_return=lot.planned_return(),
                            configurations=count))
                    else:
                        released = pd.Timestamp(lot.released).normalize()
                        delay = int(calendar.searchsorted(released) - calendar.searchsorted(day))
                        close_delays[data.stage, horizon, side, delay] += 1
    return (pd.DataFrame(daily_rows), pd.DataFrame(leg_rows), page_rows, stats, ranks,
            audits, terminal, close_delays)


def portfolio_leg(data, execution, ready, state, q, side, midnight, *, intersection=None,
                  selected_lots=None, calendar=None):
    selected, occupied, blocked = state.selection(data.scores, data.block.stock_codes, ready,
        midnight + DECISION, q, side=side, intersection=intersection)
    state.register(selected, data.block.stock_codes, execution.lots, midnight + DECISION)
    carried = [int(i) for i in selected if i in execution.lots]
    carry = [execution.lots[i] for i in carried]
    if selected_lots is not None:
        selected_lots.update((data.day, data.horizon, side, i) for i in carried)
    result = dict(gross=mean(execution.result, selected), net=mean(execution.net, selected),
                selected=len(selected), fills=int((execution.entry[selected] > 0).sum()),
                carry=len(carry), occupied=occupied, blocked_old=blocked,
                same_day_carry=sum(lot.released < midnight + 86_400_000_000_000 for lot in carry))
    if calendar is not None:
        start = calendar.searchsorted(data.day)
        delays = [calendar.searchsorted(pd.Timestamp(lot.released).normalize()) - start
                  for lot in carry if not lot.terminal]
        result.update(delay_0=delays.count(0), delay_1=delays.count(1),
            delay_2_5=sum(2 <= d <= 5 for d in delays), delay_6_plus=sum(d >= 6 for d in delays),
            terminal_lots=sum(bool(lot.terminal) for lot in carry))
    return result


def page_day(data, sides, ready, pool, states, midnight):
    baskets = {}
    for name, member in pool.items():
        base = ready & member
        reference = data.block.mid_return
        eligible_reference = base
        if name != 'all':
            position_time = midnight + DECISION
            reference_state = states['reference', name, data.horizon]
            eligible_reference = base & reference_state.available(data.block.stock_codes, position_time)
            reference_state.register(np.flatnonzero(eligible_reference), data.block.stock_codes,
                                     sides['long'].lots, position_time)
        valid = eligible_reference & np.isfinite(reference)
        item = dict(signal=signal(data.scores, sides['long'].result, base),
                    pool_mid=float(reference[valid].mean()) if valid.any() else None)
        for method in ('within', 'intersect') if name != 'all' else ('within',):
            options = {}
            for strategy, q in LANES:
                legs = []
                for side, fraction in leg_specs(strategy, q):
                    key = ('page', name, method, data.horizon, strategy, q, side)
                    legs.append(portfolio_leg(data, sides[side], base if method == 'within' else ready,
                        states[key], fraction, side, midnight, intersection=member if method == 'intersect' else None))
                options[f'{strategy}{round(100*q)}'] = [
                    float(np.mean([v['gross'] for v in legs])), sum(v['selected'] for v in legs),
                    sum(v['fills'] for v in legs), float(np.mean([v['net'] for v in legs])),
                    sum(v['carry'] for v in legs), float(np.mean([v['occupied'] for v in legs])),
                ]
            item[method] = options
        baskets[name] = item
    return dict(date=data.day, stage=data.stage, horizon=data.horizon, baskets=baskets)


def summarize_audits(audits):
    rows = []
    for (stage, horizon, strategy, q, side), days in audits.items():
        counts = Counter()
        grouped = defaultdict(lambda: [[], []])
        effect, comparable = [], []
        for selected, status, classes, decomposition, diff in days:
            counts.update(classes)
            for key, pair in status.items():
                for i, values in enumerate(pair):
                    grouped[key][i].append(values)
            if decomposition is not None:
                effect.append(decomposition)
            comparable.append(diff)
        stats = {key: dict(lots=sum(map(len, a)), original=distribution(np.concatenate(a)*1e4),
                           main=distribution(np.concatenate(b)*1e4)) for key, (a, b) in grouped.items()}
        decomposition = None
        if effect:
            means = (np.asarray(effect).mean(axis=0) * 1e4).tolist()
            decomposition = dict(days=len(effect), **dict(zip(('entry', 'window', 'carry'), means)))
        rows.append(dict(stage=stage, horizon=horizon, strategy=strategy, q=q, side=side,
            original_selected=sum(d[0] for d in days), morning_states=stats, no_exit_reasons=dict(counts),
            previous_decomposition=decomposition,
            comparable_single_snapshot_delta_bp=distribution(np.concatenate(comparable)*1e4)))
    return rows
