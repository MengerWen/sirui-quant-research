"""Capture six legacy-window sessions, and replay N04-p1 against signed B0 and L1."""
from argparse import ArgumentParser
from collections import Counter
from contextlib import ExitStack

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, process_time

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from algobench.artifact_io import ObjectPublication
from algobench.durable_control import durable_json
from algobench.ml.baseline_base_position import market_value

from baseline_base_sources import build_price_days, read_price_sources, schedule_inputs
from baseline_fill_inputs import FillInputs, query
from baseline_fill_replay import WINDOW_CLOCKS
from intraday_execution_scenarios import COLUMNS, SLICE, Target
from intraday_execution_scenarios import normalize, replay as fixed_replay
from intraday_n04_ledger import Ledger, Order, TOLERANCE, base_target, closing_positions, execute
from replay_baseline_d2e_fills import ROOT, publish, scope_sample
from run_baseline_base_position import digest, verified_payload
from run_intraday_execution_pilot import DAYS, DELAY, PARTICIPATION
from run_baseline_fill_rules import verify_context

SCENARIOS = ('opposite_twap', 'interval_vwap')
SCHEMA = 'n04-p1-legacy-ledger-v1'
R03 = 'wangly-r03-20261118-01a1ed95/manifest.json'
R03_SHA = 'efda7b4e790b74951bbbbb1e8ed11bcba64ba2eeeb20c7dfbacdf1e55ddc3886'
R02 = 'wangly-intraday-r02-20261118-01a1ed94/summary/result.json'
R02_SHA = 'cf0b62411d4179251454689894c94d9741f58514c4f8b2d25ba753d982878047'
OUTPUT_LIMIT = 256 << 20

STRING_FIELDS = {
    'account', 'date', 'code', 'event', 'price_evidence', 'round', 'reason', 'unfilled_reason',
}
INT_FIELDS = {
    'sequence', 'clock_ns', 'order_id', 'shares', 'order_remaining_after', 'cancelled_shares',
    'planned_shares', 'admitted_shares', 'candidates', 'bucket_volume', 'tape_limit',
    'volume_left_before', 'depth_left_before', 'displayed', 'released_available',
    'cash_shares_before', 'old_reserved_before', 'start_ns', 'end_ns', 'side', 'planned',
    'admitted', 'unfilled', 'cash_shortfall', 'cash_clip_max', 'old_shortfall',
    'admitted_unfilled', 'observed', 'counterparty', 'market_cap_seen',
}
EVENT_COLUMNS = '''
    account date code sequence clock_ns event order_id price_evidence round candidates round_budget
    cash_after reserved_after fee_held_after available_after old_after locked_after sell_held_after
    cash_delta reserve_delta fee_hold_delta sell_hold_delta delta_old delta_locked factor_ratio
    order_cash_after order_fee_hold_after order_remaining_after planned_shares admitted_shares planned_budget
    cancelled_shares shares price amount fee bucket_volume tape_limit volume_left_before depth_left_before
    displayed released_available cash_shares_before old_reserved_before
'''.split()
ORDER_COLUMNS = '''
    account date code order_id reason start_ns end_ns side score reference planned planned_yuan budget
    admitted shares amount fee unfilled cash_shortfall cash_clip_max old_shortfall admitted_unfilled
    unfilled_reason observed counterparty market_cap_seen
'''.split()


def schema(fields):
    return pa.schema((f, pa.string() if f in STRING_FIELDS else pa.int64() if f in INT_FIELDS else pa.float64())
                     for f in fields)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def signed_json(path, expected):
    document, checksum = ObjectPublication.for_path(path).read_json(path, with_sha256=True)
    require(checksum == expected, f'Manifest mismatch: {path}')
    return document


def signed_frame(record, control, columns=None):
    path = Path(record['path'])
    with TemporaryDirectory(prefix='n04-source-', dir=control) as directory:
        local = Path(directory) / path.name
        actual = ObjectPublication.for_path(path).stage_verified(
            path, local, expected_sha256=record['sha256'], maximum_bytes=record['bytes'])
        require(actual == record['bytes'], f'Source payload size differs: {path}')
        return pq.read_table(local, columns=columns).to_pandas()


def inputs(control):
    dates, members, snapshots, plan, _ = schedule_inputs()
    following = {d: dates[dates.index(d) + 1] for d in DAYS}
    dates = dates[:dates.index(following[DAYS[-1]]) + 1]
    plan = [step for step in plan if step['execution_date'] <= dates[-1]]
    codes = sorted({c[:6] for stocks in members.values() for c in stocks})
    index = {c: i for i, c in enumerate(codes)}
    base = Path.home() / 'hdd-store/outputs/sirui'
    signed = signed_json(base / R03, R03_SHA)
    r02 = verified_payload(signed_json(base / R02, R02_SHA))
    records = [record for record in signed['artifacts']
               if Path(record['path']).name in {f'stock-days-{d[:7]}.parquet' for d in DAYS}]
    require(len(records) == len(DAYS), 'Expected three R03 partitions')
    fields = ['date', 'code', 'horizon', 'sorting', 'score', 'selected_q5', 'stage']
    frozen = pd.concat([signed_frame(record, control, fields) for record in records], ignore_index=True)
    frozen = frozen.loc[frozen.date.isin(DAYS) & frozen.sorting.eq('separate') & frozen.selected_q5]
    require(not frozen.duplicated(['date', 'code', 'horizon']).any()
            and frozen.stage.eq('oof').all() and np.isfinite(frozen.score).all(), 'Unexpected frozen candidates')
    selections = {(d, horizon): [(index[r.code], float(r.score)) for r in frame.sort_values('code').itertuples()]
                  for (d, horizon), frame in frozen.groupby(['date', 'horizon'])}
    require(set(selections) == {(d, h) for d in DAYS for h in ('morning', 'close')}, 'Missing B0 selections')
    dates_at = sorted(set(dates) | {row['snapshot_date'] for row in plan})
    prices, price_records = read_price_sources(FillInputs('wangly', control), dates_at, codes)
    marks = {d: frame.set_index('code').prev_close.reindex(codes).to_numpy(float)
             for d, frame in prices.loc[prices.date.isin(set(DAYS) | set(following.values()))].groupby('date')}
    stages = {d: 'oof' if d <= DAYS[-1] else 'next_session_only' for d in dates}
    days = build_price_days(prices, codes, dates, members, snapshots, plan, stages)
    return codes, days, selections, marks, following, r02, records + price_records


def capture(control, codes, selections, following):
    for entry, exit_day in following.items():
        union = sorted({codes[i] for horizon in ('morning', 'close') for i, _ in selections[entry, horizon]})
        for day, windows in ((entry, WINDOW_CLOCKS.values()), (exit_day, [WINDOW_CLOCKS['entry']])):
            output = control / f'quotes-{day}.parquet'
            receipt = output.with_suffix('.json')
            bounds = [(left - SLICE, right) for left, right in windows]
            identity = dict(day=day, codes=union, bounds=[list(pair) for pair in bounds], columns=list(COLUMNS))
            if receipt.exists():
                done = json.loads(receipt.read_bytes())
                require(done['identity'] == identity and digest(output) == done['sha256'],
                        f'Capture checkpoint changed: {day}')
                yield output, done
                continue
            costs = Counter()
            started = monotonic()
            cpu = process_time()
            frames = []
            for code, frame in query(day, union, bounds, costs, columns=COLUMNS, sparse=True):
                if not frame.empty:
                    frames.append(normalize(day, code, frame).assign(date=day))
            require(bool(frames), f'No snapshots for any requested stock on {day}')
            frame = pd.concat(frames, ignore_index=True)
            pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), output, compression='zstd')
            done = dict(identity=identity, sha256=digest(output), rows=len(frame), bytes=output.stat().st_size,
                        stocks=len(frames), sql=dict(costs), wall_seconds=monotonic() - started,
                        cpu_seconds=process_time() - cpu)
            durable_json(receipt, done)
            print(json.dumps({'capture': day, **{k: v for k, v in done.items() if k != 'identity'}}), flush=True)
            yield output, done


def fixed_crosscheck(day, market, codes, r02, control):
    """Re-play signed South-market reference orders with the very same captured snapshots."""
    record = next(item for item in r02['days'] if item['day'] == day)
    parents = signed_frame(next(r for r in record['artifacts'] if r['path'].endswith('-orders.parquet')), control)
    sample = parents.loc[parents.size_yuan.eq(500_000) & parents.horizon.eq('morning')]
    by_code = {codes[i]: frame for i, frame in market.items()}
    comparisons = []
    for code in sorted(sample.code.unique()):
        group = sample.loc[sample.code.eq(code)]
        orders = [Target(row.order_id, row.side, row.start_ns, row.end_ns, row.target_shares,
                         row.sizing_price, int(500_000 / row.sizing_price))
                  for row in group.loc[group.scenario.eq(SCENARIOS[0])].itertuples()]
        if code not in by_code:
            continue
        actual, _ = fixed_replay(by_code[code], orders, participation=PARTICIPATION, delay=DELAY)
        expected = {(row.order_id, row.scenario): row for row in group.itertuples()}
        for row in actual:
            old = expected[row['order_id'], row['scenario']]
            comparisons.append((row['filled_shares'] - old.filled_shares,
                                row['fill_amount'] - old.fill_amount))
    require(bool(comparisons), f'No comparable signed R02 parents for {day}')
    return dict(day=day, source=record['artifacts'][0], orders=len(comparisons),
                exact=sum(a == 0 and abs(b) < .0001 for a, b in comparisons),
                max_abs_share_gap=max(abs(a) for a, _ in comparisons),
                max_abs_amount_gap=max(abs(b) for _, b in comparisons))


def valid_references(prior, day):
    opening = day.opening / day.factors
    return np.where(np.isfinite(prior) & (prior > 0), prior, opening)


def strategy_day(book, day, market, candidates, references, prior_intents, scenario):
    paired = {}
    overnight = []
    if prior_intents is not None:
        exits = [Order(i, reason, -1, quantity, references[i] if references[i] > 0 else origin_reference)
                 for i, reason, quantity, origin_reference in prior_intents if quantity and not i in day.retired]
        execute(book, exits, market, WINDOW_CLOCKS['entry'], scenario, PARTICIPATION, DELAY)
        for order in exits:
            carry = book.active_carry if order.reason == 'active_exit' else book.passive_carry
            carry[order.index] -= order.shares
    if candidates is None:
        return paired, overnight
    morning, close = candidates
    require(all(is_positive(references[i]) for i, _ in (*morning, *close)), f'Invalid reference: {day.date}')
    orders = book.buy_orders(morning, references, 'morning_buy', WINDOW_CLOCKS['entry'][0])
    execute(book, orders, market, WINDOW_CLOCKS['entry'], scenario, PARTICIPATION, DELAY)
    buy_by_index = {order.index: order for order in orders}
    exits = [Order(o.index, 'morning_restore', -1, o.shares, o.reference, score=o.score) for o in orders]
    execute(book, exits, market, WINDOW_CLOCKS['morning'], scenario, PARTICIPATION, DELAY)
    for order in exits:
        buy = buy_by_index[order.index]
        paired[order.index] = (order.shares, order.shares * buy.reference)
        residual = buy.shares - order.shares
        book.passive_carry[order.index] += residual
        if residual:
            overnight.append((order.index, 'passive_exit', residual, buy.reference))
    before_close = book.buy_orders(close, references, 'active_overnight_buy', WINDOW_CLOCKS['close'][0])
    execute(book, before_close, market, WINDOW_CLOCKS['close'], scenario, PARTICIPATION, DELAY)
    for order in before_close:
        book.active_carry[order.index] += order.shares
        if order.shares:
            overnight.append((order.index, 'active_exit', order.shares, order.reference))
    return paired, overnight


def is_positive(value):
    return 0 < value < np.inf


def run_ledger(control, codes, days, selections, marks, following, stock_pcts, captures, r02):
    index = {code: i for i, code in enumerate(codes)}
    passive = {p: Ledger(codes, f'{p:g}-passive', p / 100, passive=True) for p in stock_pcts}
    accounts = [*passive.values(), *(Ledger(codes, f'{p:g}-{scenario}', p / 100)
                                    for p in stock_pcts for scenario in SCENARIOS)]
    base_goals = {p: None for p in stock_pcts}
    exit_intents = {}
    summary_rows, reference_audit = [], []
    requested = set(DAYS) | set(following.values())
    paths = {kind: control / f'{kind}.parquet' for kind in ('events', 'orders', 'positions', 'daily', 'market')}
    with ExitStack() as files:
        events = files.enter_context(pq.ParquetWriter(paths['events'], schema(EVENT_COLUMNS), compression='zstd'))
        orders = files.enter_context(pq.ParquetWriter(paths['orders'], schema(ORDER_COLUMNS), compression='zstd'))
        positions = market_file = None
        for day in days:
            market = {}
            if day.date in requested:
                source = pq.read_table(captures[day.date], filters=[('date', '=', day.date)])
                if market_file is None:
                    market_file = files.enter_context(pq.ParquetWriter(paths['market'], source.schema, compression='zstd'))
                market_file.write_table(source)
                market = {index[c]: frame.sort_values('clock') for c, frame in source.to_pandas().groupby('code')}
                if day.date in DAYS:
                    reference_audit.append(fixed_crosscheck(day.date, market, codes, r02, control))
            for book in accounts:
                book.start(day)
            targets = {}
            for pct, book in passive.items():
                targets[pct] = base_target(book, day, base_goals[pct])
                base_goals[pct] = targets[pct] / day.factors
            position_tables, event_rows, order_rows = [], [], []
            for book in accounts:
                pct = round(book.stock_pct * 100, 9)
                book.rebalance(day, targets[pct])
                stage = 'no_strategy_evidence'
                paired = {}
                if book.passive:
                    stage = 'passive'
                elif day.date in requested:
                    stage = 'signal_and_execution' if day.date in DAYS else 'exit_only'
                    candidates = (selections[day.date, 'morning'], selections[day.date, 'close']) if day.date in DAYS else None
                    intent = exit_intents.pop((day.date, book.name), None)
                    if intent is not None:
                        prior_factor, lots = intent
                        intent = [(i, reason, int(np.floor(q * day.factors[i] / prior_factor[i] + 1e-8)),
                                   ref * prior_factor[i] / day.factors[i]) for i, reason, q, ref in lots]
                    scenario = book.name.split('-', 1)[1]
                    paired, overnight = strategy_day(book, day, market, candidates,
                                                     valid_references(marks[day.date], day), intent, scenario)
                    if overnight:
                        exit_intents[following[day.date], book.name] = day.factors.copy(), overnight
                require(abs(book.reserved) < TOLERANCE and abs(book.fees_held) < TOLERANCE
                        and np.max(np.abs(book.old_held)) < TOLERANCE and book.cash > -TOLERANCE,
                        f'End-of-day balances: {book.name}/{day.date}')
                require(np.all(book.active_carry + book.passive_carry <= book.old + book.locked + TOLERANCE),
                        f'Carry exceeds holdings: {book.name}/{day.date}')
                close_value = market_value((book.old + book.locked) / book.factor, day.closing)
                strategy = [o for o in book.orders if o.reason != 'base']
                summary_rows.append(dict(account=book.name, date=day.date, stage=stage, cash_pct=100 - pct,
                                         strategy_fills=sum(o.shares > 0 for o in strategy),
                                         strategy_orders=len(strategy), open_nav=book.open_mark, cash=book.cash,
                                         holding_value=close_value, nav=book.cash + close_value, fee_to_date=book.fees,
                                         active_carry_shares=float(book.active_carry.sum()),
                                         passive_carry_shares=float(book.passive_carry.sum()),
                                         sellable_shares=float(book.old.sum()), locked_shares=float(book.locked.sum()),
                                         round_trip_shares=sum(q for q, _ in paired.values()),
                                         round_trip_yuan=sum(a for _, a in paired.values())))
                position_tables.append(pa.table(closing_positions(book, day, paired)))
                event_rows.extend(book.events)
                order_rows.extend(book.order_rows())
            if event_rows:
                events.write_table(pa.Table.from_pylist(event_rows, schema=schema(EVENT_COLUMNS)))
            if order_rows:
                orders.write_table(pa.Table.from_pylist(order_rows, schema=schema(ORDER_COLUMNS)))
            table = pa.concat_tables(position_tables)
            if positions is None:
                positions = files.enter_context(pq.ParquetWriter(paths['positions'], table.schema, compression='zstd'))
            positions.write_table(table)
    pq.write_table(pa.Table.from_pylist(summary_rows), paths['daily'], compression='zstd')
    return paths, reference_audit



def replay_retained(control, source, expected_sha):
    """Rebuild the journal from the published snapshot projection without SQL."""
    manifest = signed_json(source, expected_sha)
    require(manifest['schema'] == SCHEMA, f'Unexpected replay schema: {source}')
    record = manifest['artifacts']['market']
    path = Path(record['path'])
    require(path == source.parent / 'market.parquet', 'Replay market path differs')
    local = control / 'source-market.parquet'
    if not local.exists():
        ObjectPublication.for_path(path).stage_verified(
            path, local, expected_sha256=record['sha256'], maximum_bytes=record['bytes'])
    require(digest(local) == record['sha256'], 'Replay market payload differs')
    codes, days, selections, marks, following, r02, sources = inputs(control)
    require(sources == manifest['source_records'] and following == manifest['exit_days'],
            'Replay reference inputs differ')
    capture_days = {d: local for d in (*following, *following.values())}
    paths, reference_audit = run_ledger(control, codes, days, selections, marks, following,
                                        manifest['stock_pct'], capture_days, r02)
    rebuilt = {key: digest(path) for key, path in paths.items()}
    for key, value in rebuilt.items():
        require(value == manifest['artifacts'][key]['sha256'], f'Replay differs byte-for-byte: {key}')
    require(reference_audit == manifest['reference_audit'], 'Replay reference audit differs')
    print(json.dumps(dict(replay_manifest=str(source), replay_manifest_sha256=expected_sha,
                          matched_sha256=rebuilt, sql_queries=0, scope=scope_sample())), flush=True)

def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--control', type=Path, required=True)
    parser.add_argument('--replay-from', type=Path)
    parser.add_argument('--manifest-sha256')
    parser.add_argument('--stock-pct', nargs='+', type=float, default=[50., 95.])
    args = parser.parse_args()
    require(len(set(args.stock_pct)) == len(args.stock_pct) and all(0 <= p <= 100 for p in args.stock_pct),
            'Invalid or repeated stock percent')
    require(Path.home().name == 'wangly' and Path.cwd() == ROOT
            and subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip() == args.revision,
            'Run from the verified wangly checkout')
    require(args.control.is_dir() and not args.control.is_symlink(), 'Control root must already be admitted')
    _, control, output, objects, admission = verify_context(args, run_name='n04-p1', output_limit=OUTPUT_LIMIT)
    pa.set_cpu_count(2)
    pa.set_io_thread_count(1)
    if args.replay_from is not None:
        require(args.manifest_sha256 and args.replay_from != output / 'manifest.json',
                'Replay requires the manifest SHA and a separate control root')
        replay_retained(control, args.replay_from, args.manifest_sha256)
        return
    final = output / 'manifest.json'
    publication = ObjectPublication.for_path(final)
    old = publication.read_json(final, optional=True)
    if old is not None:
        require(old['revision'] == args.revision and old['stock_pct'] == args.stock_pct, 'Run identity differs')
        for record in old['artifacts'].values():
            require(publication.readback_sha256(record['path']) == record['sha256'], 'Published payload differs')
        print(json.dumps({'complete': str(final), 'reused': True}))
        return
    start = monotonic()
    cpu = process_time()
    codes, days, selections, marks, following, r02, sources = inputs(args.control)
    captures = list(capture(args.control, codes, selections, following))
    paths, reference_audit = run_ledger(args.control, codes, days, selections, marks, following,
                                        args.stock_pct, {done['identity']['day']: path for path, done in captures}, r02)
    from verify_intraday_n04_ledger import verify
    audit = verify(paths)
    output_bytes = sum(path.stat().st_size for path in paths.values())
    require(output_bytes <= OUTPUT_LIMIT, f'Output exceeds admitted envelope: {output_bytes}')
    artifacts = {key: publish(path, output / path.name, objects) for key, path in paths.items()}
    manifest = dict(schema=SCHEMA, revision=args.revision, stock_pct=args.stock_pct, argv=sys.argv,
                    interpreter=sys.executable, versions={'pandas': pd.__version__, 'numpy': np.__version__,
                                                           'pyarrow': pa.__version__},
                    r03_sha256=R03_SHA, r02_sha256=R02_SHA, scenarios=SCENARIOS,
                    participation=PARTICIPATION, delay_ns=DELAY, source_records=sources, days=len(days),
                    first_day=days[0].date, last_day=days[-1].date, signal_days=list(DAYS), exit_days=following,
                    capture=[done for _, done in captures], reference_audit=reference_audit, audit=audit,
                    bytes=output_bytes, admission=admission, artifacts=artifacts, wall_seconds=monotonic() - start,
                    cpu_seconds=process_time() - cpu, scope=scope_sample())
    local = args.control / final.name
    durable_json(local, manifest)
    receipt = publish(local, final, objects)
    print(json.dumps({'complete': receipt, 'audit': audit, 'reference_audit': reference_audit,
                      'scope': manifest['scope'], 'wall_seconds': manifest['wall_seconds'],
                      'cpu_seconds': manifest['cpu_seconds']}), flush=True)


if __name__ == '__main__':
    main()
