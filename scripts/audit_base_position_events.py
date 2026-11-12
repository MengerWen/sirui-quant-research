"""从签收成分响应归约建仓候选与成分变动事件，不请求新的行情。"""
from __future__ import annotations

import hashlib
import json
import lzma
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPONENTS = ROOT / 'reports/2026-11/2026-11-11-baseline-base-position-p0/components-probe.json.xz'
PROBE = ROOT / 'reports/2026-11/2026-11-12-baseline-base-position-p0/rq-daily-probe.json'
INITIALIZATION = ROOT / 'reports/2026-11/2026-11-12-baseline-base-position-events/rq-initialization-probe.json'


def load_sources():
    raw = COMPONENTS.read_bytes()
    if hashlib.sha256(raw).hexdigest() != '8e7ac20e74ae7da1dc687f1b19baba682cdb80f9b9c7f0162ae7b0f72a6439c9':
        raise ValueError('component_source_identity')
    rows = json.loads(lzma.decompress(raw))['rows']
    probe = json.loads(PROBE.read_text(encoding='utf-8'))
    return rows, probe


def events(rows):
    result, previous, previous_day = [], None, None
    for row in rows:
        current = {c for c in row['members'] if c.endswith(('.XSHE', '.XSHG'))}
        if previous is not None and current != previous and row['date'] >= '2024-07-01':
            result.append(dict(effective_date=row['date'], event_type='membership_change',
                previous_trading_date=previous_day,
                requested_official_file='932000weightnextday' + previous_day.replace('-', '') + '.zip',
                requested_file_status='specification_based_request_not_observed_file',
                source_create_time=row['source_create_time'],
                added=sorted(current - previous), removed=sorted(previous - current),
                members_before=len(previous), members_after=len(current),
                weights_status='not_verified', publication_status='not_verified',
                required='effective target holdings for the new mainland membership'))
        previous = current
        previous_day = row['date']
    return result


def scope_comparison(rows, probe):
    members = {r['date']: set(r['members']) for r in rows}
    record, = [r for r in probe['records'] if r.get('date') == '2026-06-15']
    actual = (members['2026-06-15'] - set(record['missing'])) | set(record['extra'])
    hs = {c for c in actual if c.endswith(('.XSHE', '.XSHG'))}
    old, new = members['2026-06-12'], members['2026-06-15']
    return dict(date='2026-06-15', raw_extra_count=len(record['extra']),
        missing_mainland=sorted(new-hs), removed_mainland_still_weighted=sorted(hs-new),
        excluded_bjse=sorted(c for c in actual if c.endswith('.BJSE')),
        weight_mainland_equals_may29=hs == members['2026-05-29'],
        weight_mainland_equals_june12=hs == old,
        missing_equals_all_added=set(record['missing']) == new-old,
        mainland_extra_equals_all_removed=hs-new == old-new)


def main():
    rows, probe = load_sources()
    init = json.loads(INITIALIZATION.read_text(encoding='utf-8'))
    candidate, = [r for r in init['records']
                  if r.get('date') == '2024-06-28' and r.get('status') == 'completed']
    if (not candidate['finite'] or not candidate['positive'] or candidate['duplicates']
            or candidate['missing'] or candidate['extra']):
        raise ValueError('initialization_snapshot_not_matched')
    member_map = {r['date']: set(r['members']) for r in rows}
    result = dict(schema='base-position-event-source-audit-v1',
        initialization=dict(evaluation_start='2024-07-01', candidate_reference_date='2024-06-28',
            membership_matches_evaluation_start=member_map['2024-06-28'] == member_map['2024-07-01'],
            snapshot_status='rq_month_end_membership_and_numeric_checks_passed',
            snapshot_rows=candidate['rows'], snapshot_weight_sum=candidate['weight_sum'],
            snapshot_sha256=candidate['payload_sha256'], publication_status='not_provided_by_interface',
            requested_official_file='932000weightnextday20240628.zip',
            requested_file_status='specification_based_request_not_observed_file',
            price_reference_requirement='same timestamp as weight snapshot'),
        membership_events=events(rows), scope_comparison=scope_comparison(rows, probe),
        internal_share_or_factor_events=dict(status='not_enumerated',
            required='official share and weight-factor event feed, including events without membership changes'),
        rq_calls_before_this_round=dict(data=6, initialization=4, limit=50),
        rq_calls_after_this_round=dict(data=8, initialization=5, total=13, limit=50))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
