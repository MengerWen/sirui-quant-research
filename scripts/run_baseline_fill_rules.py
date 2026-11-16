"""Replay the registered baselines with the F1–F9 execution rules."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

import _bootstrap
import pandas as pd
import pyarrow as pa

from algobench.durable_control import durable_json
from algobench.ml.contracts import ContractError
from baseline_fill_inputs import FillInputs, bool_values, open_book_stage
from replay_baseline_d2e_fills import (
    MARKETS, ROOT, active_monotonic, client, publish, quota, scope_sample, w5,
)


OUTPUT_LIMIT = 512 << 20
HOT_LIMIT = 1 << 30


def verify_context(args, *, run_name='d2e-fill-f1f9', output_limit=OUTPUT_LIMIT):
    account = Path.home().name
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    branch = subprocess.check_output(['git', 'branch', '--show-current'], text=True).strip()
    dirty = subprocess.check_output(['git', 'status', '--porcelain=v1', '--untracked-files=all'], text=True)
    if account not in MARKETS or Path.cwd() != ROOT or revision != args.revision or branch != 'main' or dirty:
        raise ContractError('Use the clean, published account checkout')
    scope = w5.queue.scope_path()
    cpu, period = map(int, (scope / 'cpu.max').read_text().split())
    memory = int((scope / 'memory.max').read_text())
    if cpu > 16 * period or memory != 100 << 30 or int((scope / 'memory.swap.max').read_text()):
        raise ContractError('Use a guarded scope within the account resource limits')
    control = args.control.resolve()
    if control.parent != Path('/tmp') or not control.name.startswith(f'{account}-{run_name}-'):
        raise ContractError('Use an account-specific control path under /tmp')
    output = Path.home() / 'hdd-store/outputs/sirui' / control.name
    objects = client(account)
    info = objects.account()
    ext4 = quota()['available_bytes']
    hot = shutil.disk_usage('/tmp').free
    if (info['size'] + output_limit + (1 << 30) > info['details']['quota']['quota']
            or ext4 < (1 << 30) + (8 << 20) or hot < HOT_LIMIT):
        raise ContractError('Insufficient S3, personal system disk or hot storage headroom')
    return account, control, output, objects, dict(cores=cpu / period, memory=memory,
        account_bytes=info['size'], account_limit=info['details']['quota']['quota'],
        ext4_free=ext4, hot_free=hot)


def require_frozen_gate(control):
    guard = control / 'verify.guard'
    log = control / 'verify.log'
    if not guard.is_file() or not log.is_file():
        raise ContractError('Original registration verification is required')
    messages = [json.loads(line) for line in log.read_text().splitlines() if line.startswith('{')]
    gate = [row for row in messages if row.get('event') == 'inventory' and row.get('original_cells') == 48]
    if len(gate) != 1 or len([row for row in messages if row.get('event') == 'original_verified']) != 6:
        raise ContractError('The original registration verification did not complete')
    return gate[0]


def read_open_state(inputs, dates, control, *, pilot):
    local = control / 'market-open-book'
    states = {}
    for month in sorted({d[:7] for d in dates}):
        if pilot:
            for day in dates:
                if day.startswith(month):
                    frame = pd.read_parquet(local / f'{day}.parquet')
                    states[day] = frame.set_index('code', verify_integrity=True)
            continue
        receipt = json.loads((local / f'{month}.json').read_text())
        shard = local / f'{month}.parquet'
        if receipt['identity'] != inputs.identity:
            raise ContractError(f'Open-state identity mismatch: {month}')
        with shard.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != receipt['artifact']['sha256']:
                raise ContractError(f'Open-state digest differs: {month}')
        frame = pd.read_parquet(shard)
        for key, part in frame.groupby('date', sort=False):
            states[key] = part.set_index('code', verify_integrity=True)
    if sorted(states) != dates:
        raise ContractError('Open-state date coverage differs from the frozen evaluation')
    return states


def reconcile_reference_states(inputs, states):
    """Keep observed decision books and reconcile the reference fields to signed L1."""
    rows = []
    for day, state in states.items():
        reference = inputs.reference(day)
        missing = state.reference_missing & reference.volume.reindex(state.index).notna()
        if not missing.any():
            continue
        codes = state.index[missing]
        if inputs.account != 'wangly' or set(codes) != {'302132'}:
            raise ContractError(f'Open state has unexplained reference coverage: {day}')
        changes = reference.loc[codes]
        state.loc[codes, 'reference_missing'] = False
        state.loc[codes, 'risk_warning'] = bool_values(changes.is_st)
        state.loc[codes, 'delisted_date'] = pd.to_datetime(changes.de_listed_date, errors='coerce')
        state.loc[codes, 'close'] = changes.close
        state.loc[codes, 'prev_close'] = changes.prev_close
        rows.append(state.loc[codes].reset_index())
    return pd.concat(rows, ignore_index=True) if rows else pd.DataFrame()


def run_replay(args, inputs, dates, control, output, objects, admission, gate):
    from baseline_fill_evaluation import (
        evaluate, history_results, read_previous, static_filter_counts, summarize_audits,
    )
    from baseline_fill_membership import load_membership
    from baseline_fill_replay import (calendar_until, make_positions, mark_remaining, prepare,
                                     replay_carry, verified_data_end)
    from measure_szse344_quotes import distribution

    started = active_monotonic()
    endpoint_sql = {}
    if not args.pilot:
        args.data_through, endpoint_sql = verified_data_end(inputs.account, dates[-1], args.data_through,
                                                            signed_days=inputs.dates)
    states = read_open_state(inputs, dates, control, pilot=args.pilot)
    corrected_states = reconcile_reference_states(inputs, states)
    daily, window_sql = prepare(inputs, states, dates, control, pilot=args.pilot)
    positions, scheduled = make_positions(daily)
    print(json.dumps(dict(event='carry_inventory', stock_horizon_side=len(positions))), flush=True)
    carry_root = control
    if args.pilot:
        carry_root = control / 'carry-pilot'
        carry_root.mkdir(exist_ok=True)
    pending, marks, delists, carry_sql = replay_carry(inputs, daily, positions, scheduled, dates,
                                                      args.data_through, carry_root)
    mark_sql = mark_remaining(positions, pending, marks, dates, args.data_through, signed_days=inputs.dates)
    members = load_membership(inputs, args.membership, dates) if args.membership else None
    prev = dict(read_previous(inputs))
    calendar = list(calendar_until(dates, args.data_through, signed_days=inputs.dates))
    result = evaluate(daily, positions, prev, membership=members, calendar=calendar)
    portfolios, legs, pages, stats, ranks, audits, terminal, delays = result
    metrics = history_results(portfolios)
    if not args.pilot and any(row[mode]['days'] != row['calendar_days']
                              for row in metrics for mode in ('main', 'scheduled')):
        raise ContractError('Corrected score must retain every evaluation date')
    exposures = []
    from collections import Counter, defaultdict
    market_filters = defaultdict(Counter)
    for day in dates:
        market_filters[daily[day]['morning'].stage].update(static_filter_counts(states[day]))
    by_leg = ['stage', 'horizon', 'strategy', 'q', 'side', 'mode']
    for key, part in legs.groupby(by_leg, sort=False):
        exposures.append(dict(zip(by_leg, key), selected=int(part.selected.sum()),
            carry=int(part.carry.sum()), same_day_carry=int(part.same_day_carry.sum()),
            blocked_old=int(part.blocked_old.sum()), occupied=distribution(part.occupied),
            delays={name: int(part[name].sum()) for name in
                    ('delay_0', 'delay_1', 'delay_2_5', 'delay_6_plus', 'terminal_lots')}))
    summary = dict(schema='baseline-fill-rules-v1', account=inputs.account, revision=args.revision,
        inputs=inputs.identity, original_gate=gate, admission=admission, dates=dates,
        data_through=args.data_through, endpoint_sql=endpoint_sql, window_sql=window_sql,
        carry_sql=carry_sql, mark_sql=mark_sql,
        delisting_dates_known=len(delists), stock_horizon_side_carry=len(positions),
        static_filters={stage: dict(row) for stage, row in stats.items()},
        market_filters={stage: dict(row) for stage, row in market_filters.items()},
        rank_profile=[dict(stage=s, horizon=h, **r) for (s, h), r in ranks.items()],
        original_audit=summarize_audits(audits), metrics=metrics, exposures=exposures,
        terminal=terminal, delays=[dict(stage=t, horizon=h, side=s, days=d, lots=n)
                                  for (t, h, s, d), n in delays.items()])
    if args.pilot:
        print(json.dumps(dict(event='replay_pilot_complete', account=inputs.account, window_sql=window_sql,
            carry_sql=carry_sql, mark_sql=mark_sql, terminal=len(terminal), days=len(dates),
            lots=len(positions), elapsed=active_monotonic()-started, scope=scope_sample())), flush=True)
        return
    artifacts = {}
    fills = carry_result_rows(daily, positions)
    frames = [('daily', portfolios), ('daily-legs', legs), ('carry-results', fills)]
    if len(corrected_states):
        frames.append(('open-state-correction', corrected_states))
    for name, frame in frames:
        path = control / f'{name}.parquet'
        frame.to_parquet(path, index=False, compression='zstd')
        artifacts[name] = publish(path, output / path.name, objects)
    if pages:
        path = control / 'dashboard-daily.json.gz'
        with gzip.open(path, 'wt', encoding='utf-8', compresslevel=3) as stream:
            json.dump(pages, stream, separators=(',', ':'), allow_nan=False)
        artifacts['dashboard'] = publish(path, output / path.name, objects)
    summary.update(artifacts=artifacts, elapsed=active_monotonic()-started, scope=scope_sample())
    path = control / 'summary.json'
    durable_json(path, summary)
    print(json.dumps(dict(event='complete', **publish(path, output / path.name, objects))), flush=True)


def carry_result_rows(daily, positions):
    rows = []
    for (day, horizon, side, i), outcomes in positions.items():
        code = daily[day][horizon].block.stock_codes[i]
        for mode, lot in outcomes.items():
            rows.append(dict(date=day, horizon=horizon, side=side, code=code, mode=mode,
                entry_fraction=lot.entry_fraction, entry_price=lot.entry_price,
                realized_fraction=1-lot.remaining, return_=lot.planned_return(),
                terminal=lot.terminal, terminal_stamp=lot.terminal_stamp, terminal_price=lot.terminal_price,
                exit_stamp=[s.stamp for s in lot.sales], exit_fraction=[s.fraction for s in lot.sales],
                exit_price=[s.price for s in lot.sales]))
    return pd.DataFrame(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', type=Path, required=True)
    parser.add_argument('--pilot', action='store_true')
    parser.add_argument('--stage', choices=['open', 'replay'], default='open')
    parser.add_argument('--data-through')
    parser.add_argument('--membership', type=Path)
    args = parser.parse_args()
    account, control, output, objects, admission = verify_context(args)
    gate = require_frozen_gate(control)
    pa.set_cpu_count(4)
    pa.set_io_thread_count(1)
    started = active_monotonic()
    inputs = FillInputs(account, control)
    coverages = inputs.registry['coverage']
    days = [d for d in inputs.dates if coverages['oof']['start'] <= d <= coverages['test_unseen']['end']]
    if args.stage == 'replay':
        if args.data_through is None:
            parser.error('--data-through is required for replay')
        if args.pilot:
            days = days[:3]
        run_replay(args, inputs, days, control, output, objects, admission, gate)
        return
    if args.pilot:
        days = ['2024-07-01', '2025-11-03', '2026-10-30']
    totals = open_book_stage(inputs, days, control, output, objects, publish, pilot=args.pilot)
    summary = dict(account=account, revision=args.revision, inputs=inputs.identity, original=gate,
        admission=admission, scope=scope_sample(), elapsed=active_monotonic()-started, totals=totals)
    report = control / 'open-book-summary.json'
    durable_json(report, summary)
    print(json.dumps(dict(event='open_book_complete', **summary)), flush=True)


if __name__ == '__main__':
    main()
