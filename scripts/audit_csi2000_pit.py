"""按米筐前一交易日权重约定生成底仓调整时序，复用已签收数据。"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter
import hashlib
import json
import lzma
import math

from audit_base_position_events import ROOT, events, load_sources, verified_weights

EVIDENCE = ROOT / 'reports/2026-11/2026-11-13-csi2000-pit-audit'


def signed_response(receipt, check):
    record, = [r for r in receipt['records']
               if r.get('status') == 'completed' and r['check'] == check]
    blob = (EVIDENCE / record['file']).read_bytes()
    assert hashlib.sha256(blob).hexdigest() == record['compressed_sha256']
    raw = lzma.decompress(blob)
    assert hashlib.sha256(raw).hexdigest() == record['payload_sha256']
    return json.loads(raw)


def schedule(calendar, members, snapshots, event_dates, start, end):
    """交易日仅能选取前一交易日及更早快照；多次待调整事件合并执行。"""
    assert calendar == sorted(set(calendar))
    snapshot_dates = sorted(snapshots)
    active_date, active_members, pending = None, set(), []
    daily, rebalances = [], []
    for i, day in enumerate(calendar):
        if day < start or day > end:
            continue
        assert i > 0 and day in members
        previous = calendar[i - 1]
        candidates = bisect_right(snapshot_dates, previous)
        assert candidates, 'missing_initial_snapshot'
        source_date = snapshot_dates[candidates - 1]
        weights = snapshots[source_date]
        current = members[day]
        if day in event_dates:
            pending.append(day)
        complete = (set(weights) == current and
                    all(v is not None and math.isfinite(v) and v > 0 for v in weights.values()))
        action = 'hold'
        if active_date is None:
            assert complete, 'initial_snapshot_not_complete'
            action = 'initialize'
        elif active_members != current and complete:
            action = 'rebalance'
        if action != 'hold':
            active_date, active_members = source_date, set(weights)
            rebalances.append(dict(execution_date=day, snapshot_date=source_date,
                query_date=previous, action=action, members=len(active_members),
                covered_events=list(pending), weight_sum=math.fsum(weights.values())))
            pending.clear()
        assert active_date <= previous < day
        daily.append(dict(date=day, query_date=previous,
            latest_snapshot_date=source_date, target_snapshot_date=active_date,
            action=action, base_members=len(active_members),
            eligible_members=len(active_members & current),
            unheld_new_members=len(current - active_members),
            retained_removed_members=len(active_members - current)))
    return daily, rebalances, pending


def main():
    receipt = json.loads((EVIDENCE / 'probe.json').read_text(encoding='utf8'))
    assert receipt['exit'] == 0
    raw = signed_response(receipt, 'monthly-snapshots')
    calendar = signed_response(receipt, 'trading-calendar')
    source, _ = load_sources()
    members = {r['date']: {c for c in r['members'] if c.endswith(('.XSHE', '.XSHG'))}
               for r in source}
    assert set(members) == {d for d in calendar if d <= '2026-10-30'}
    snapshots, checks = {}, []
    for item in raw:
        day = item['date'][:10]
        assert day not in snapshots and day in calendar
        codes = [r['order_book_id'] for r in item['data']]
        assert len(codes) == len(set(codes))
        weights = {r['order_book_id']: r['weight'] for r in item['data']
                   if r['order_book_id'].endswith(('.XSHE', '.XSHG'))}
        assert set(weights) == members[day]
        assert all(v is not None and math.isfinite(v) and v > 0 for v in weights.values())
        snapshots[day] = weights
        checks.append(dict(snapshot_date=day, mainland_rows=len(weights),
            other_rows=len(codes) - len(weights), weight_sum=math.fsum(weights.values()),
            raw_metadata_keys=sorted(set(item) - {'data'})))
    assert len(snapshots) == 30
    assert sum(len(r['data']) for r in raw) == 60000

    original_dir = ROOT / 'reports/2026-11/2026-11-12-baseline-base-position-events'
    original = json.loads((original_dir / 'rq-initialization-probe.json').read_text(encoding='utf8'))
    seed_record, = [r for r in original['records']
                   if r.get('status') == 'completed' and r['date'] == '2024-06-28']
    seed = verified_weights(dict(seed_record, evidence_file=seed_record['file']), original_dir)
    assert seed == snapshots['2024-06-28'], 'initial_snapshot_changed'
    june_dir = ROOT / 'reports/2026-11/2026-11-12-csi2000-weight-recovery'
    june_receipt = json.loads((june_dir / 'probe-r01.json').read_text(encoding='utf8'))
    june_record, = [r for r in june_receipt['records']
                   if r.get('status') == 'completed' and r.get('check') == 'monthly']
    june_blob = (june_dir / 'rq-monthly.json.xz').read_bytes()
    assert hashlib.sha256(june_blob).hexdigest() == june_record['compressed_sha256']
    june_bytes = lzma.decompress(june_blob)
    assert hashlib.sha256(june_bytes).hexdigest() == june_record['payload_sha256']
    june = {r['order_book_id']: r['weight'] for r in json.loads(june_bytes)['data']
            if r['date'][:10] == '2026-06-30' and r['order_book_id'].endswith(('.XSHE', '.XSHG'))}
    assert june.keys() == snapshots['2026-06-30'].keys()
    assert all(abs(v - snapshots['2026-06-30'][c]) < 1e-14 for c, v in june.items())

    event_rows = events(source)
    event_dates = {r['effective_date'] for r in event_rows}
    daily, rebalances, pending = schedule(calendar, members, snapshots,
        event_dates, '2024-07-01', '2026-10-30')
    assert len(daily) == 566 and len(event_dates) == 25
    mapped = {d: r for r in rebalances for d in r['covered_events']}
    assert mapped.keys() | set(pending) == event_dates
    assert not mapped.keys() & set(pending)
    event_table = []
    for event in event_rows:
        day = event['effective_date']
        batch = mapped.get(day)
        if batch:
            status, execution, snapshot = 'scheduled_within_evaluation', batch['execution_date'], batch['snapshot_date']
            group = batch['covered_events']
        else:
            status = 'outside_evaluation'
            snapshot = max(d for d, w in snapshots.items()
                           if d <= '2026-10-30' and set(w) == members['2026-10-30'])
            assert snapshot >= day
            execution = calendar[bisect_right(calendar, snapshot)]
            group = pending
        event_table.append(dict(event_date=day, snapshot_date=snapshot,
            execution_date=execution, status=status, grouped_events=group))
    result = dict(status='candidate_schedule_publication_unverified',
        publication_log_verified=False,
        ready_for_formal_replay=False,
        source_contract='source-contract.json', candidate_weight_api='index_weights',
        initial=rebalances[0], snapshot_checks=sorted(checks, key=lambda r:r['snapshot_date']),
        total_events=len(event_table), event_status_counts=dict(Counter(r['status'] for r in event_table)),
        evaluated_days=len(daily), within_evaluation_rebalances=len(rebalances)-1,
        events=event_table, executions=rebalances, daily=daily,
        pending_at_evaluation_end=pending,
        cumulative_calls=receipt['previous_calls']+receipt['initializations']+receipt['attempts'])
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
