"""归约已签收的米筐参考响应；结果仅用于数据诊断，不生成交易仓位。"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import lzma
import math
from pathlib import Path

from audit_base_position_events import ROOT, events, load_sources, verified_weights

EVIDENCE = ROOT / 'reports/2026-11/2026-11-12-csi2000-weight-recovery'
FACTORS = ROOT / 'reports/2026-11/2026-11-12-baseline-base-position-p0/rq-factor-events.json.xz'


def read_tables():
    receipt = json.loads((EVIDENCE / 'probe-r01.json').read_text(encoding='utf-8'))
    started = [r['check'] for r in receipt['records'] if r['status'] == 'request_started']
    if receipt['exit'] or set(started) != {'monthly', 'daily', 'pcf', 'shares', 'prices'} or len(started) != 5:
        raise ValueError('incomplete_recovery_probe')
    result = {}
    for record in receipt['records']:
        if record['status'] != 'completed':
            continue
        name = record['file']
        if name != 'rq-' + record['check'] + '.json.xz':
            raise ValueError('recovery_source_path')
        compressed = (EVIDENCE / name).read_bytes()
        raw = lzma.decompress(compressed)
        if (hashlib.sha256(compressed).hexdigest() != record['compressed_sha256']
                or hashlib.sha256(raw).hexdigest() != record['payload_sha256']):
            raise ValueError('recovery_source_identity')
        table = json.loads(raw)['data']
        if len(table) != record['rows'] or record['check'] in result:
            raise ValueError('recovery_row_identity')
        result[record['check']] = table
    if set(result) != set(started):
        raise ValueError('missing_completed_response')
    return result, receipt


def indexed(rows, fields):
    result = {}
    for row in rows:
        key = (row['date'][:10], row['order_book_id'])
        if key in result or any(row[f] is None or not math.isfinite(row[f]) or row[f] <= 0 for f in fields):
            raise ValueError('duplicate_or_nonpositive_reference')
        result[key] = row
    return result


def weight_coverage(rows, members, added):
    grouped = defaultdict(dict)
    for (day, code), row in indexed(rows, ['weight']).items():
        grouped[day][code] = row['weight']
    summary = []
    for day, weights in sorted(grouped.items()):
        hs = {c for c in weights if c.endswith(('.XSHG', '.XSHE'))}
        summary.append(dict(date=day, rows=len(weights), mainland_rows=len(hs),
            missing=len(members[day] - hs), extra_mainland=len(hs - members[day]),
            excluded_nonmainland=len(weights) - len(hs),
            added_positive=sum(weights.get(c, 0) > 0 for c in added),
            positive=True, weight_sum=math.fsum(weights.values()),
            value_sha256=hashlib.sha256(json.dumps(weights, sort_keys=True).encode()).hexdigest()))
    first = next(r['date'] for r in summary if r['date'] >= '2026-06-15'
                 and r['missing'] == r['extra_mainland'] == 0)
    return dict(dates=summary, first_complete_query_date=first,
                publication_time='not_provided', eligible_for_original_event=False), grouped


def normalize(values):
    total = math.fsum(values.values())
    return {k: v / total for k, v in values.items()}


def stepped_ratio(value):
    if not 0 < value <= 1:
        raise ValueError('free_float_ratio_out_of_bounds')
    if value <= .15:
        return math.ceil(value * 100 - 1e-10) / 100
    return next(b for b in (.2, .3, .4, .5, .6, .7, .8, 1.) if value <= b + 1e-12)


def formula_diagnostics(shares, prices, monthly):
    # 月末数据只检验候选公式是否重现供应商快照，不能据此选择历史交易仓位。
    day = '2026-06-30'
    observed = normalize({c: w for c, w in monthly[day].items() if c.endswith(('.XSHG', '.XSHE'))})
    results = []
    for method in ('raw_free', 'band_total', 'band_total_a'):
        values = {}
        for code in observed:
            row = shares[day, code]
            total = row['total_a' if method == 'band_total_a' else 'total']
            quantity = (row['free_circulation'] if method == 'raw_free'
                        else total * stepped_ratio(row['free_circulation'] / total))
            values[code] = quantity * prices[day, code]['close']
        estimate = normalize(values)
        errors = {c: estimate[c] - observed[c] for c in observed}
        results.append(dict(method=method, half_l1_weight_difference=math.fsum(map(abs, errors.values())) / 2,
            maximum_absolute_difference_bps=10000 * max(map(abs, errors.values())),
            codes_above_one_bp=sum(abs(v) > .0001 for v in errors.values()),
            largest_differences=[dict(code=c, observed=observed[c], estimate=estimate[c])
                for c in sorted(errors, key=lambda c: (-abs(errors[c]), c))[:5]]))
    return dict(date=day, mainland_normalized=True, diagnostic_only=True,
        official_share_definition_and_effective_schedule='unverified', results=results)


def main():
    member_rows, _ = load_sources()
    members = {r['date']: {c for c in r['members'] if c.endswith(('.XSHE', '.XSHG'))} for r in member_rows}
    added = members['2026-06-15'] - members['2026-06-12']
    removed = members['2026-06-12'] - members['2026-06-15']
    tables, receipt = read_tables()
    monthly, month_values = weight_coverage(tables['monthly'], members, added)
    daily, daily_values = weight_coverage(tables['daily'], members, added)
    if set(month_values) != set(daily_values):
        raise ValueError('query_calendar_mismatch')
    shares = indexed(tables['shares'], ['total', 'total_a', 'free_circulation'])
    prices = indexed(tables['prices'], ['close'])
    expected = {(d, c) for d in month_values for c in members['2026-06-15']}
    if set(shares) != expected or set(prices) != expected:
        raise ValueError('share_price_coverage')
    changes = []
    for end in ('2026-06-15', '2026-06-30', '2026-07-02'):
        for field in ('total', 'total_a', 'free_circulation'):
            changed = sorted(c for c in members['2026-06-15']
                             if shares['2026-06-12', c][field] != shares[end, c][field])
            changes.append(dict(start='2026-06-12', end=end, field=field,
                codes=len(changed), added_codes=len(set(changed) & added), examples=changed[:5]))
    pcf = {r['stock_code']: r for r in tables['pcf']}
    if len(pcf) != len(tables['pcf']):
        raise ValueError('duplicate_pcf_stock')
    factor_raw = FACTORS.read_bytes()
    if hashlib.sha256(factor_raw).hexdigest() != '7e6504eaada075becb48d85786eaba52b6accbf5ec808f7f87bdc36a16748452':
        raise ValueError('factor_source_identity')
    factor_rows = [r for r in json.loads(lzma.decompress(factor_raw))['events']
                   if '2026-06-15' <= r['ex_date'] <= '2026-06-30'
                   and r['order_book_id'] in members['2026-06-15']]
    factor_codes = {r['order_book_id'] for r in factor_rows}
    next_event = next(e for e in events(member_rows) if e['effective_date'] > '2026-06-15')
    next_receipt = json.loads((EVIDENCE / 'probe-r02.json').read_text(encoding='utf-8'))
    record, = [r for r in next_receipt['records'] if r.get('status') == 'completed']
    weights = verified_weights(record, EVIDENCE)
    if next_receipt['exit'] or record['date'] != next_event['effective_date']:
        raise ValueError('next_event_receipt')
    next_event.update(missing=sorted(members[record['date']] - weights.keys()),
                      extra_mainland=sorted(weights.keys() - members[record['date']]),
                      weights_status='measured_membership_gap',
                      publication_time='not_provided')
    calls = receipt['previous_calls'] + receipt['initializations'] + receipt['attempts']
    if calls != next_receipt['previous_calls']:
        raise ValueError('api_call_ledger')
    calls += next_receipt['initializations'] + next_receipt['attempts']
    if calls > 50:
        raise ValueError('api_call_budget')
    result = dict(schema='csi2000-weight-recovery-v1',
        original_event=dict(date='2026-06-15', members=len(members['2026-06-15']),
                            added=sorted(added), removed=sorted(removed)),
        monthly=monthly, daily=daily,
        pcf=dict(date='2026-06-15', etf='159531.XSHE', rows=len(pcf),
            current_members=len(set(pcf) & members['2026-06-15']),
            positive_quantity_rows=sum(r['stock_amount'] > 0 for r in pcf.values()),
            added_present=len(set(pcf) & added),
            added_positive=sum(pcf[c]['stock_amount'] > 0 for c in added & pcf.keys()),
            extra_records=[r for c, r in sorted(pcf.items()) if c not in members['2026-06-15']]),
        shares_and_prices=dict(rows_each=len(expected), missing=0, nonpositive=0,
            changes=changes, factor_events=len(factor_rows), factor_codes=len(factor_codes),
            factor_added_codes=len(factor_codes & added)),
        formula_diagnostics=formula_diagnostics(shares, prices, month_values),
        next_membership_event=next_event, cumulative_api_calls=calls, api_limit=50,
        recovery_status='no_demonstrated_original_date_point_in_time_reconstruction',
        later_snapshots_usage='diagnostics_only_not_original_date_inputs')
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
