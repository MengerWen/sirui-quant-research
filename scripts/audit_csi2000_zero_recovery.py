"""核对固定窗口内零权重的首次转正与持续恢复，保留逐日状态。"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import lzma
import math

from audit_base_position_events import ROOT, events, load_sources, verified_weights
from probe_baseline_base_position import ZERO_RECOVERY_WINDOWS

EVIDENCE = ROOT / 'reports/2026-11/2026-11-13-csi2000-membership-weight-audit'
ORIGINAL = ROOT / 'reports/2026-11/2026-11-12-baseline-base-position-events'
REGULAR = {'2024-12-16', '2025-06-16', '2025-12-15', '2026-06-15'}


def response_rows(record):
    blob = (EVIDENCE / record['file']).read_bytes()
    raw = lzma.decompress(blob)
    assert hashlib.sha256(blob).hexdigest() == record['compressed_sha256']
    assert hashlib.sha256(raw).hexdigest() == record['payload_sha256']
    rows = json.loads(raw)['data']
    assert len(rows) == record['rows']
    return rows


def main():
    source, _ = load_sources()
    members = {r['date']: {c for c in r['members'] if c.endswith(('.XSHE', '.XSHG'))} for r in source}
    receipt = json.loads((EVIDENCE / 'probe-r01.json').read_text(encoding='utf8'))
    assert receipt['exit'] == 0
    assert receipt['previous_calls'] + receipt['initializations'] + receipt['attempts'] == 50
    records = [r for r in receipt['records'] if r['status'] == 'completed']
    assert len(records) == len(ZERO_RECOVERY_WINDOWS) == len({r['check'] for r in records})
    windows, daily = {}, []
    for record in records:
        rows = response_rows(record)
        grouped = {}
        for r in rows:
            day, code, value = r['date'][:10], r['order_book_id'], r['weight']
            assert value is None or (math.isfinite(value) and value >= 0)
            assert value is not None or code.endswith('.BJSE'), 'missing_mainland_weight'
            assert code not in grouped.setdefault(day, {})
            grouped[day][code] = value
        start, end = ZERO_RECOVERY_WINDOWS[record['check']]
        assert set(grouped) == {d for d in members if start <= d <= end}, 'calendar_coverage'
        windows[record['check']] = grouped
        for day, weights in sorted(grouped.items()):
            hs = {c: w for c, w in weights.items() if c.endswith(('.XSHE', '.XSHG'))}
            daily.append(dict(window=record['check'], date=day, rows=len(weights),
                missing=sorted(members[day] - hs.keys()), extra=sorted(hs.keys() - members[day]),
                zeros=sorted(c for c, w in hs.items() if w == 0),
                excluded_null_nonmainland=sum(v is None for v in weights.values()),
                weight_sum=math.fsum(v for v in weights.values() if v is not None)))

    originals = {}
    for p in ORIGINAL.glob('rq-event-probe-r*.json'):
        j = json.loads(p.read_text(encoding='utf8'))
        for r in j['records']:
            if r.get('status') == 'completed':
                originals[r['date']] = verified_weights(r, ORIGINAL)
    result = []
    for event in events(source):
        day = event['effective_date']
        original = originals.get(day, {})
        zero = sorted(c for c, w in original.items() if w == 0)
        if not zero:
            continue
        name, = [n for n, (a, b) in ZERO_RECOVERY_WINDOWS.items() if a <= day <= b]
        grouped = windows[name]
        assert set(original) == {c for c in grouped[day] if c.endswith(('.XSHE', '.XSHG'))}
        assert all(abs(w - grouped[day][c]) < 1e-14 for c, w in original.items()), 'historical_snapshot_changed'
        days = [d for d in sorted(grouped) if d >= day]
        per_stock = []
        for code in zero:
            values = [grouped[d].get(code) for d in days]
            first = next((i for i, v in enumerate(values) if v is not None and v > 0), None)
            stable = next((i for i in range(len(days)) if all(v is not None and v > 0 for v in values[i:])), None)
            per_stock.append(dict(code=code, first_positive=days[first] if first is not None else None,
                positive_through_window_end=days[stable] if stable is not None else None,
                reverted_to_zero=first is not None and any(v == 0 for v in values[first + 1:]),
                values=[dict(date=d, weight=v) for d, v in zip(days, values)]))
        summaries = [r for r in daily if r['window'] == name and r['date'] >= day]
        complete = next((r['date'] for r in summaries if not(r['missing'] or r['extra'] or r['zeros'])), None)
        result.append(dict(event_date=day, initial_zeros=len(zero), zero_new=len(set(zero) & set(event['added'])),
            month_last_trading_date=max(d for d in members if d[:7] == day[:7]),
            first_all_members_positive=complete,
            first_positive_distribution=dict(Counter(r['first_positive'] for r in per_stock)),
            stable_distribution=dict(Counter(r['positive_through_window_end'] for r in per_stock)),
            reverted_to_zero=[r['code'] for r in per_stock if r['reverted_to_zero']],
            observed_through=days[-1], stocks=per_stock))
    assert len(result) == 11 and sum(r['initial_zeros'] for r in result) == 174
    nonregular = [e for e in events(source) if e['effective_date'] not in REGULAR]
    assert len(nonregular) == 21
    pcf_receipt = json.loads((EVIDENCE / 'probe-r02.json').read_text(encoding='utf8'))
    assert pcf_receipt['exit'] == 0 and pcf_receipt['previous_calls'] == 50
    pcf_records = [r for r in pcf_receipt['records'] if r['status'] == 'completed']
    assert {r['check'] for r in pcf_records} == {'2025-04-14', '2025-04-15', '2025-04-16'}
    pcf_comparison = []
    april = next(e for e in events(source) if e['effective_date'] == '2025-04-14')
    for record in pcf_records:
        rows = response_rows(record)
        bycode = {r['stock_code']: r for r in rows}
        assert len(bycode) == len(rows)
        for code in april['added']:
            pcf_comparison.append(dict(date=record['check'], code=code,
                vendor_weight=windows['zero-2025-04-05'][record['check']][code],
                pcf_quantity=bycode[code]['stock_amount'],
                cash_substitute=bycode[code]['cash_substitute'],
                fixed_cash_substitute=bycode[code]['fixed_cash_substitute']))
    cumulative = pcf_receipt['previous_calls'] + pcf_receipt['initializations'] + pcf_receipt['attempts']
    output = dict(schema='csi2000-zero-recovery-v1', events=result, daily=daily,
        nonregular_events=nonregular, pcf_comparison=pcf_comparison,
        api_calls_cumulative=cumulative, api_call_limit=None,
        initial_zero_unique_stocks=len({r['code'] for e in result for r in e['stocks']}),
        recovery_definition='Positive through the end of each contiguous requested window; no assertion beyond that window.',
        historical_availability='Query date is not proof of first historical publication time.',
        rows=sum(r['rows'] for r in records), metrics=receipt['metrics'])
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
