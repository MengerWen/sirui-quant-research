"""从签收成分响应归约建仓候选与成分变动事件，不请求新的行情。"""
from __future__ import annotations

import hashlib
import json
import lzma
import math
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPONENTS = ROOT / 'reports/2026-11/2026-11-11-baseline-base-position-p0/components-probe.json.xz'
PROBE = ROOT / 'reports/2026-11/2026-11-12-baseline-base-position-p0/rq-daily-probe.json'
INITIALIZATION = ROOT / 'reports/2026-11/2026-11-12-baseline-base-position-events/rq-initialization-probe.json'
EVIDENCE = INITIALIZATION.parent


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


def verified_weights(record, directory=EVIDENCE):
    """回读收据绑定的完整响应，不把摘要中的 positive 标志当作数值证据。"""
    path = directory / record['evidence_file']
    if path.parent != directory or path.suffix != '.xz':
        raise ValueError('weight_evidence_path')
    compressed = path.read_bytes()
    if hashlib.sha256(compressed).hexdigest() != record['compressed_sha256']:
        raise ValueError('weight_compressed_identity')
    raw = lzma.decompress(compressed)
    if hashlib.sha256(raw).hexdigest() != record['payload_sha256']:
        raise ValueError('weight_payload_identity')
    weights = json.loads(raw)
    if record['duplicates'] or len(weights) != record['rows']:
        raise ValueError('weight_row_identity')
    return {c: v for c, v in weights.items() if c.endswith(('.XSHE', '.XSHG'))}


def prior_month_inference(rows):
    """按供应商定义推断名单差异区间；这些日期没有新增 API 实测。"""
    members = {r['date']: set(r['members']) for r in rows}
    dates = sorted(members)
    result = []
    for index, day in enumerate(dates):
        if day < '2026-03-18':
            continue
        reference = max(d for d in dates if d < day[:7] + '-01')
        missing = sorted(members[day] - members[reference])
        extra = sorted(members[reference] - members[day])
        if not missing and not extra:
            continue
        key = (reference, missing, extra)
        if (result and result[-1]['end'] == dates[index-1]
                and key == (result[-1]['reference_date'], result[-1]['missing'], result[-1]['extra'])):
            result[-1]['end'] = day
            result[-1]['trading_days'] += 1
        else:
            result.append(dict(start=day, end=day, reference_date=reference,
                missing=missing, extra=extra, trading_days=1,
                evidence_type='documentation_inference_not_daily_measurement'))
    return result


def weight_coverage(rows, probe, event_rows):
    members = {r['date']: {c for c in r['members'] if c.endswith(('.XSHE', '.XSHG'))}
               for r in rows}
    observed, data_calls, init_calls = {}, 8, 5
    for path in sorted(EVIDENCE.glob('rq-event-probe-r*.json')):
        receipt = json.loads(path.read_text(encoding='utf-8'))
        init_calls += receipt['initialization_calls']
        started = [r for r in receipt['records'] if r.get('status') == 'request_started']
        if len(started) != receipt['data_calls']:
            raise ValueError('request_count_mismatch')
        data_calls += len(started)
        for record in receipt['records']:
            if record.get('status') != 'completed':
                continue
            day = record['date']
            if day in observed:
                raise ValueError('duplicate_event_response')
            weights = verified_weights(record)
            missing, extra = sorted(members[day] - weights.keys()), sorted(weights.keys() - members[day])
            zero = sorted(c for c, v in weights.items() if v == 0)
            negative = sorted(c for c, v in weights.items() if v < 0)
            finite = all(math.isfinite(v) for v in weights.values())
            if missing != record['missing'] or extra != record['extra'] or finite != record['mainland_finite']:
                raise ValueError('weight_receipt_mismatch')
            observed[day] = dict(response=record['evidence_file'], receipt=path.name,
                missing=missing, extra=extra, zero=zero, negative=negative,
                finite=finite, mainland_rows=len(weights), weight_sum=sum(weights.values()),
                data_status=('measured_membership_gap' if missing or extra else
                             'measured_numeric_issue' if zero or negative or not finite else
                             'measured_membership_and_numeric_pass'),
                source_semantics='supplier_self_calculated_not_yet_verified_as_official_target',
                publication_status='not_verified')
    old = scope_comparison(rows, probe)
    observed['2026-06-15'] = dict(receipt=str(PROBE.relative_to(ROOT)),
        missing=old['missing_mainland'], extra=old['removed_mainland_still_weighted'],
        data_status='measured_membership_gap',
        numeric_status='raw_positive_summary_only_mainland_values_not_retained',
        source_semantics='supplier_prior_month_self_calculation', publication_status='not_verified')
    classified = []
    for event in event_rows:
        day = event['effective_date']
        item = dict(effective_date=day, added=event['added'], removed=event['removed'],
                    members_after=event['members_after'])
        if day in observed:
            item.update(observed[day])
            if 'zero' in item:
                item['zero_new_members'] = sorted(set(item['zero']) & set(event['added']))
        else:
            item.update(data_status='untried_documented_prior_month_restriction',
                source_semantics='inferred_from_official_api_definition', publication_status='not_verified')
        classified.append(item)
    return dict(events=classified, counts=dict(Counter(r['data_status'] for r in classified)),
        publication_status='separate_from_data_checks_not_verified_for_all_events',
        inferred_stale_membership_intervals=prior_month_inference(rows),
        cumulative_calls=dict(data=data_calls, initialization=init_calls,
                              total=data_calls+init_calls, limit=50))


def main():
    rows, probe = load_sources()
    init = json.loads(INITIALIZATION.read_text(encoding='utf-8'))
    candidate, = [r for r in init['records']
                  if r.get('date') == '2024-06-28' and r.get('status') == 'completed']
    if (not candidate['finite'] or not candidate['positive'] or candidate['duplicates']
            or candidate['missing'] or candidate['extra']):
        raise ValueError('initialization_snapshot_not_matched')
    member_map = {r['date']: set(r['members']) for r in rows}
    event_rows = events(rows)
    coverage = weight_coverage(rows, probe, event_rows)
    result = dict(schema='base-position-event-source-audit-v2',
        initialization=dict(evaluation_start='2024-07-01', candidate_reference_date='2024-06-28',
            membership_matches_evaluation_start=member_map['2024-06-28'] == member_map['2024-07-01'],
            snapshot_status='rq_month_end_membership_and_numeric_checks_passed',
            snapshot_rows=candidate['rows'], snapshot_weight_sum=candidate['weight_sum'],
            snapshot_sha256=candidate['payload_sha256'], publication_status='not_provided_by_interface',
            requested_official_file='932000weightnextday20240628.zip',
            requested_file_status='specification_based_request_not_observed_file',
            price_reference_requirement='same timestamp as weight snapshot'),
        membership_events=event_rows, scope_comparison=scope_comparison(rows, probe),
        weight_coverage=coverage,
        internal_share_or_factor_events=dict(status='not_enumerated',
            required='complete official adjustment calendar including unchanged membership; target weights with reference prices or complete share reconstruction fields'),
        rq_calls_before_event_probes=dict(data=8, initialization=5, total=13, limit=50),
        rq_calls_after_event_probes=coverage['cumulative_calls'])
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
