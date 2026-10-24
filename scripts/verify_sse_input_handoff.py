"""从认证缓存验收真实沪市多日输入，不定参、不运行正式因子。"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import traceback

import run_sse_adapter_acceptance as a
from audit_sse_native_certification_inputs import DATES, A_PREFIXES
from certify_sse_native_replay_r2 import stage_day, remove_day, SPEC
from sse_certification_r2_independent import ReferenceBook, canonical_raw, stamp
from algobench.sse_original_order_rules import RuleContext, Observation, feasible_set
from algobench.visible_order_predicates import Truth, decide, marketable, types_in, price_comparison

pd, np = a.pd, a.np
ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-input-handoff-20261024')
HOT = Path('/tmp/wenjie-sse-input-handoff-20261024')
REPO = Path(__file__).resolve().parents[1]
TABLES, GROUPS, CLOCKS, PHASES = {}, {}, {}, {}
DAY = None
INDEPENDENT = set()
KNOWN = {'688615', '600421', '600599', '600696'}
BOOK_FIELDS = ('best_bid_tick_pre', 'best_ask_tick_pre', 'best_bid_qty_pre',
    'best_ask_qty_pre', 'bid_depth_total_pre', 'ask_depth_total_pre',
    'spread_ticks_pre', 'pre_state_complete_pre')
SOURCE_FILES = ('scripts/verify_sse_input_handoff.py',
    'scripts/sse_certification_r2_independent.py',
    '因子/algobench/src/algobench/sse_public_adapter.py',
    '因子/algobench/src/algobench/sse_visible_input.py',
    '因子/algobench/src/algobench/sse_reconstruction.py',
    '因子/algobench/src/algobench/sse_channel_sequence.py',
    '因子/algobench/src/algobench/sse_phase.py',
    '因子/algobench/src/algobench/sse_original_order_rules.py',
    '因子/algobench/src/algobench/visible_order_predicates.py')


def revision():
    return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip()


def save(path, value):
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()
    if len(raw) > 8*1024**2:
        raise ValueError('input handoff receipt exceeds 8 MiB')
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix+'.tmp')
    temporary.write_bytes(raw)
    temporary.replace(path)
    if path.read_bytes() != raw:
        raise IOError('input handoff receipt readback differs')


def accepted_day(path, execution):
    identity = json.loads(path.with_suffix('.identity.json').read_text())
    if a.sha(path) != identity['sha256']:
        raise ValueError('retained day receipt content differs')
    result = json.loads(path.read_text())
    if result.get('execution') != execution:
        raise ValueError('retained day identity differs; preserve its execution record')
    return result if result['status_counts'].get('error', 0) == 0 else None


def select_codes(counts, per_board=48):
    counts = counts.sort_index()
    selected, independent = set(), set()
    for star in (False, True):
        group = counts.loc[counts.index.str.startswith('688') == star]
        group = group.sort_values(kind='stable')
        if group.empty:
            continue
        positions = np.unique(np.linspace(0, len(group)-1, min(per_board, len(group)), dtype=int))
        chosen = list(group.index[positions])
        selected.update(chosen)
        selected.update(group.index[-3:])
        probe = np.unique(np.linspace(0, len(chosen)-1, min(4, len(chosen)), dtype=int))
        independent.update(chosen[i] for i in probe)
    selected.update(KNOWN & set(counts.index))
    return sorted(selected, key=lambda code: (-int(counts[code]), code)), independent


def scalar(value):
    return None if value is None or pd.isna(value) else value.item() if isinstance(value, np.generic) else value


def independent_check(raw, value, clock):
    """独立账本给出事实及盘口答案，公共适配器不充当自己的参照。"""
    events, duplicates = canonical_raw([f.to_dict('records') for f in raw], stamp(DAY+' 09:35:00'))
    book = ReferenceBook(evidence_start=stamp(DAY+' 09:30:00'), top_n=5)
    def lookup(frame):
        keys = list(zip(frame.seq, frame.event_leg, frame.action_order_id))
        positions = dict(zip(keys, range(len(keys))))
        if len(positions) != len(keys):
            raise ValueError('public action identity is not unique')
        return positions, frame[list(BOOK_FIELDS)].to_numpy(object)
    pre = lookup(value.event_prestate)
    post = lookup(value.event_prestate.attrs['szse_post_state_frame'].frame)
    source_lookup = {event.seq:event for event in events}
    sequence = dict(zip((e.seq for e in events), clock.map_sequence(np.array([e.seq for e in events], np.int64))))
    comparisons = Counter()
    differences = []

    def compare(table, key, expected, label):
        positions, values = table
        position = positions.get(key)
        if position is None:
            differences.append(dict(kind=label+'_missing', key=[int(key[0]), key[1], int(key[2])]))
            return
        for column, name in enumerate(BOOK_FIELDS):
            comparisons[label] += 1
            if scalar(values[position,column]) != scalar(expected[name]) and len(differences) < 8:
                differences.append(dict(kind=label, key=[int(key[0]), key[1], int(key[2])],
                    field=name, expected=scalar(expected[name]), actual=scalar(values[position,column])))

    def state():
        bid, bq, ask, aq = book.bbo()
        complete = bid is not None and ask is not None and bq+aq > 0
        return dict(zip(BOOK_FIELDS, (bid, ask, bq, aq, book.total['B'], book.total['S'],
            ask-bid if complete else None, complete)))

    for position, event in enumerate(events):
        within = event.ts >= book.start
        fact_before = book.facts.get(event.oid)
        residual = event.kind == 'order' and fact_before is not None and fact_before.initial_qty > 0
        expected_pre = state()
        active = event.active_id
        birth = active is not None and active not in book.facts
        if within:
            legs = [('order', event.oid)] if event.kind == 'order' else [('cancel', event.oid)] if event.kind == 'cancel' else [('trade_bid', event.bid), ('trade_ask', event.ask)]
            if not residual:
                for leg, oid in legs:
                    compare(pre, (int(sequence[event.seq]), leg, oid), expected_pre, 'prestate')
            if birth:
                key = (int(sequence[event.seq])-1, 'order', active)
                compare(pre, key, expected_pre, 'logical_birth_prestate')
                compare(post, key, expected_pre, 'logical_birth_poststate')
        book.apply(event)
        if within:
            following = events[position+1] if position+1 < len(events) else None
            pending_residual = (event.kind == 'trade' and following is not None and
                following.kind == 'order' and following.oid == active and following.ts == event.ts)
            if residual:
                end = book.facts[event.oid].last_initial_seq
                trade = source_lookup[end]
                for leg, oid in (('trade_bid',trade.bid), ('trade_ask',trade.ask)):
                    compare(post, (int(sequence[end]),leg,oid), state(), 'merged_residual_poststate')
            elif not pending_residual:
                for leg, oid in legs:
                    compare(post, (int(sequence[event.seq]), leg, oid), state(), 'poststate')
    expected = {oid:f for oid,f in book.facts.items() if book.start <= f.first_ts < stamp(DAY+' 09:35:00') and f.visible > 0}
    life = value.lifecycle.set_index('order_id')
    if set(life.index) != set(expected):
        differences.append(dict(kind='window_order_identity', differing=len(set(life.index)^set(expected))))
    for oid, fact in expected.items():
        if oid not in life.index:
            continue
        actual = life.loc[oid]
        for name, answer in dict(submit_qty=fact.visible, traded_qty=fact.traded,
            cancelled_qty=fact.cancelled, live_qty=fact.remaining).items():
            comparisons['lifecycle'] += 1
            if int(actual[name]) != answer and len(differences) < 8:
                differences.append(dict(kind='lifecycle', field=name, order_id=int(oid), expected=answer, actual=int(actual[name])))
    if book.rules:
        raise ValueError('independent source rules violated: '+str(dict(book.rules)))
    if differences:
        raise ValueError('independent public input differs: '+json.dumps(differences[:8]))
    return dict(status='passed', compared=dict(comparisons), source_messages=len(events),
        repeated_receipts=duplicates, window_orders=len(expected), differences=0)


def rule_information(replay, value, limit=32):
    """只检查公开初始执行及原类型/原价条件；不变更已登记单值定义。"""
    pure = value.lifecycle.loc[~value.lifecycle.visible_has_add].sort_values('order_id')
    selected = pure.iloc[np.unique(np.linspace(0, len(pure)-1, min(limit, len(pure)), dtype=int))] if len(pure) else pure
    pre = value.event_prestate.loc[value.event_prestate.event_leg.eq('order')].set_index('action_order_id')
    counts, limitations = Counter(), Counter()
    for oid in selected.order_id:
        order = replay.orders[int(oid)]
        row = pre.loc[oid]
        opposite = row.best_ask_tick_pre if order.side == 'B' else row.best_bid_tick_pre
        own = row.best_bid_tick_pre if order.side == 'B' else row.best_ask_tick_pre
        def tick(number):
            return None if pd.isna(number) or number <= 0 else int(number)//100 if int(number)%100 == 0 else None
        prices = tuple(tick(t[3]) for t in order.initial_trades)
        if tick(opposite) is None or any(p is None for p in prices):
            counts['context_unavailable'] += 1
            continue
        context = RuleContext(DAY, 'XSHG', 'star' if replay.code.startswith('688') else 'main', True,
            opposite_best=tick(opposite), own_best=tick(own))
        observation = Observation(order.side, int(row.visible_initial_quantity), prices,
            last_level_exhausted=order.execution_exhausted_level,
            episode_complete=order.episode_closed_seq is not None)
        try:
            feasible = feasible_set(observation, context)
        except ValueError:
            counts['context_unresolved'] += 1
            continue
        limitations.update(feasible.limitations)
        counts['checked'] += 1
        extreme = max(prices) if order.side == 'B' else min(prices)
        predicates = dict(actual_marketability=marketable(order.side, tick(opposite)),
            original_limit_type=types_in('L'),
            original_limit_equals_execution=types_in('L') & price_comparison('eq', extreme))
        for name, predicate in predicates.items():
            answer = decide(predicate, feasible)
            counts[name+'_'+answer.name] += 1
        active = predicates['actual_marketability']
        if decide(active, feasible) == Truth.FALSE:
            raise ValueError('rule proof contradicts observed initial execution')
        if int(row.visible_initial_quantity) <= 0:
            raise ValueError('public initial execution qualification lost')
        if feasible.proof_price is not None:
            counts['exact_original_limit'] += 1
            if feasible.proof_price != extreme:
                counts['exact_limit_differs_from_proxy'] += 1
    return dict(counts=dict(counts), context_limitations=dict(limitations),
        promotion_to_original_attributes=False, fitted_hidden_attributes=False,
        scope='per_stock_at_most_32_pure_orders_public_context_superset',
        current_behavior='initial_execution_already_expresses_actual_marketability')


def stock_worker(code):
    wall, cpu = time.perf_counter(), time.process_time()
    row = dict(code=code, date=DAY, board='star' if code.startswith('688') else 'main')
    try:
        if PHASES[code].excluded:
            raise a.SSEDayExcluded('停牌（阶段码）')
        raw = [TABLES[name].iloc[GROUPS[name].get(code, [])].copy() for name in ('order', 'trade', 'cancel')]
        for frame in raw:
            for name in ('data_time', 'received_time'):
                if name in frame:
                    frame[name] = pd.to_datetime(frame[name], format='mixed')
        events = a.build_event_stream(*raw)
        events = events.loc[events.ts.lt(DAY+' 09:35:00')].copy()
        keys = [name for name in events if name != 'received_ts']
        events = events.drop_duplicates(keys).sort_values(['channel_no', 'seq'], kind='stable').reset_index(drop=True)
        events['event_pos'] = np.arange(len(events), dtype=np.int64)
        if events.channel_no.nunique() != 1:
            raise ValueError('stock requires one certified native channel')
        replay = a.reconstruct_eligible(events, window_spec=SPEC, status=PHASES[code])
        value, diagnostics = a.build_public_input(events, window_spec=SPEC,
            channel_index=CLOCKS[int(events.channel_no.iloc[0])], reconstruction=replay, phase=PHASES[code])
        # px/act 共用完全相同的输入表；这里只检查选项切换，不调用评分。
        from dataclasses import replace
        act = replace(value, options=replace(value.options, response_variant='act'))
        assert act.events is value.events and act.lifecycle is value.lifecycle and act.event_prestate is value.event_prestate
        row.update(status='passed', source_messages=len(events), input_handoff=diagnostics['input_handoff'],
            adapter_phases=diagnostics['phases'], rules=rule_information(replay, value))
        if code in INDEPENDENT:
            row['independent'] = independent_check(raw, value, CLOCKS[int(events.channel_no.iloc[0])])
    except a.SSEDayExcluded as error:
        row.update(status='excluded', reason=error.reason)
    except Exception as error:
        row.update(status='error', error=str(error), traceback=traceback.format_exc(limit=6))
    row.update(wall_seconds=time.perf_counter()-wall, cpu_seconds=time.process_time()-cpu)
    return row


def run(args):
    global DAY, TABLES, GROUPS, CLOCKS, PHASES, INDEPENDENT
    from certify_sse_native_replay_r3 import read_projection
    if os.getuid() != 1005:
        raise ValueError('input handoff acceptance is restricted to wenjie')
    if revision() != args.expected_revision:
        raise ValueError('execution revision differs from published target')
    args.root.mkdir(parents=True, exist_ok=True)
    args.hot.mkdir(parents=True, exist_ok=True)
    audit_path = REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'
    a.checked_path(audit_path, '1504ea32f14444066c7c06ad3af1079c5877fb19b24fd0b3fc95af0cc982ee6a')
    audit = json.loads(audit_path.read_text())
    audit['pages'] = [p for p in audit['pages'] if p['table'] in ('order', 'trade', 'cancel')]
    source_hashes = {name:a.sha(REPO/name) for name in SOURCE_FILES}
    execution = dict(revision=revision(), source_hashes=source_hashes, input_audit_sha256=a.sha(audit_path),
        per_board=args.per_board, dates=args.dates, factor_computations=0, calibrations=0, doris_queries=0)
    save(args.root/'execution.json', execution)
    days = []
    for DAY in args.dates:
        result_path = args.root/(DAY+'.json')
        if result_path.exists():
            old = accepted_day(result_path, execution)
            if old is not None:
                days.append(old)
                continue
        before, started = a.scope_sample(), time.perf_counter()
        paths = stage_day(DAY, audit, args.hot)
        try:
            TABLES, GROUPS = {}, {}
            for name in ('order', 'trade', 'cancel'):
                frame = pd.concat([pd.read_parquet(p) for p in paths[name]], ignore_index=True)
                frame['code'] = frame.code.map(lambda x:(x.decode() if isinstance(x,bytes) else str(x)).split('.')[0])
                TABLES[name] = frame
                GROUPS[name] = frame.groupby('code', sort=False).indices
            phases, errors = read_projection(Path('/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-r3-20261022'), 'q1', DAY)
            if errors:
                raise ValueError('certified phase source failed: '+str(errors))
            # 分表证券集合不同，按公开总事件数外连接求和。
            counts = pd.concat([f.groupby('code', sort=False).size() for f in TABLES.values()], axis=1).fillna(0).sum(axis=1).astype('int64')
            counts = counts.loc[counts.index.str.startswith(A_PREFIXES)].sort_index()
            selected, INDEPENDENT = select_codes(counts, args.per_board)
            PHASES = a.phase_statuses(phases, selected)
            if any(not value.present for value in PHASES.values()):
                raise ValueError('selected stock lacks certified phase status')
            a.DAY = DAY
            CLOCKS, clock_timing = a.channel_indices(TABLES,
                input_sha256=a.digest([dict(path=p['path'],sha256=p['sha256']) for p in audit['pages'] if p['date']==DAY]))
            preparation_seconds = time.perf_counter()-started
            rows, timing = a.pool_run(stock_worker, selected, budget=86400)
            after = a.scope_sample()
            result = dict(date=DAY, execution=execution, selection='48_activity_quantiles_per_board_plus_heavy_and_known' if args.per_board==48 else 'bounded_pilot',
                selected_stocks=len(selected), selected_boards=dict(Counter('star' if c.startswith('688') else 'main' for c in selected)),
                source_rows=sum(len(f) for f in TABLES.values()),
                source_bytes=sum(p['bytes'] for p in audit['pages'] if p['date']==DAY),
                phase_source_sha256=a.sha(Path('/home/wenjie/hdd-store/outputs/sirui/sse-native-certification-r3-20261022/q1/catalog.json')),
                clock_timing=clock_timing, preparation_seconds=preparation_seconds, computation=timing,
                independent_selected=sorted(INDEPENDENT), status_counts=dict(Counter(r['status'] for r in rows)), records=sorted(rows,key=lambda r:r['code']),
                wall_seconds=time.perf_counter()-started, cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],
                memory_peak_bytes=after['memory_peak_bytes'])
            save(result_path, result)
            save(result_path.with_suffix('.identity.json'),dict(sha256=a.sha(result_path)))
            days.append(result)
            print(json.dumps(dict(date=DAY,status_counts=result['status_counts'],wall_seconds=result['wall_seconds']),ensure_ascii=False),flush=True)
        finally:
            TABLES, GROUPS, CLOCKS, PHASES = {}, {}, {}, {}
            a.CLOCK_TABLES = {}
            a.reclaim_worker_memory()
            remove_day(args.hot/DAY, paths, args.root)
        if result['status_counts'].get('error', 0):
            raise ValueError('input handoff acceptance has unresolved errors: '+DAY)
    totals = Counter()
    for day in days:
        totals.update(day['status_counts'])
    summary = dict(execution=execution, days=[{k:v for k,v in day.items() if k!='records'} for day in days],
        status_counts=dict(totals), independent_stock_days=sum('independent' in r for d in days for r in d['records']),
        input_only=True, next_stage='SSE_independent_calibration_and_formal_factor_computation')
    save(args.root/'summary.json', summary)
    if not any(args.hot.iterdir()):
        args.hot.rmdir()
    save(args.root/'hot-cleanup.json', dict(path=str(args.hot), absent=not args.hot.exists()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision', required=True)
    parser.add_argument('--root', type=Path, default=ROOT)
    parser.add_argument('--hot', type=Path, default=HOT)
    parser.add_argument('--dates', nargs='+', choices=DATES, default=list(DATES))
    parser.add_argument('--per-board', type=int, choices=range(1,49), default=48)
    run(parser.parse_args())
