"""只读全期沪市窗口与标签，发布 L3 审计；不读取原始快照。"""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import time

import sse340_sources as sources
from audit_sse340_reference import CONTROL
from run_sse340_labels import LABELS, APPROVAL, put_json
from algobench.ml.contracts import ContractError
from measure_szse344_quotes import distribution
from summarize_szse344_quotes import paired_moments, combine_moments


HORIZONS = ('m10', 'morning', 'close')
ALLOWED_EXCLUSIONS = {'halted', 'missing_quote', 'no_limit_price'}


def window_counts(day, windows, halted):
    if windows.duplicated(['code', 'window']).any() or not windows.date.eq(day).all():
        raise ContractError('全期窗口审计日期或键不唯一')
    selected = windows.loc[~windows.code.isin(halted)]
    rows, details = [], []
    for name, group in selected.groupby('window', sort=True):
        both = group.both_missing_seconds.gt(0)
        no_limit = group.no_limit_price.astype(bool)
        # 无有效双侧限制价时，任一侧缺失的时间取并集，不重复计双侧空白。
        no_limit_seconds = (group.no_bid_seconds + group.no_ask_seconds - group.both_missing_seconds).where(no_limit, 0.)
        rows.append(dict(date=day, window=name, active_stocks=len(group),
            both_missing_stocks=int(both.sum()), both_missing_seconds=float(group.both_missing_seconds.sum()),
            no_limit_price_stocks=int(no_limit.sum()), no_limit_price_seconds=float(no_limit_seconds.sum()),
            both_missing_no_limit_price_stocks=int((both & no_limit).sum()),
            both_missing_no_limit_price_seconds=float(group.both_missing_seconds.where(no_limit, 0.).sum())))
        details.extend(dict(date=day, code=r.code, window=name,
            both_missing_seconds=float(r.both_missing_seconds), no_limit_price=bool(r.no_limit_price),
            no_limit_price_seconds=float(no_limit_seconds.loc[index]))
            for index, r in group.loc[both | no_limit].iterrows())
    return rows, details


def read_day(record, price_by_day):
    day = record['date']; ref = record['receipt']
    receipt = sources.read_json(ref['path'], ref['sha256'])
    if receipt['artifacts'] != record['artifacts'] or receipt['raw_snapshot_persisted']:
        raise ContractError('全期审计收据依赖不同或保存了原始快照')
    for audit in receipt['label_audit']:
        if set(audit['exclusions']) - ALLOWED_EXCLUSIONS:
            raise ContractError('未审定排除原因：'+day)
    for case in receipt.get('review_cases', []):
        if (case['crossed_count'] or case['uncovered_seconds'] and not case['missing_quote']
                or not case['both_missing_seconds']):
            raise ContractError('未审定缺报价：'+day)
    windows = sources.read_frame(record['artifacts']['windows'])
    labels = {h: sources.read_frame(record['artifacts'][h]) for h in HORIZONS}
    codes = set(labels['m10'].code)
    if len(windows) != len(codes)*4 or set(windows.code) != codes:
        raise ContractError('窗口没有完整覆盖股票池：'+day)
    for horizon, frame in labels.items():
        if frame.code.duplicated().any() or set(frame.code) != codes or not frame.date.eq(day).all() or not frame.horizon.eq(horizon).all():
            raise ContractError('标签股票日身份不同：'+day+'/'+horizon)
    halted = set(labels['m10'].loc[labels['m10'].halted, 'code'])
    counts, details = window_counts(day, windows, halted)
    moments = receipt.get('comparison_moments')
    if moments is None:
        old = sources.read_frame(price_by_day[day]).set_index('code')
        moments = []
        for horizon, column in [('m10', 'ret_10m'), ('morning', 'ret_lunch'), ('close', 'ret_close')]:
            frame = labels[horizon]
            previous = old[column].reindex(frame.code)
            valid = frame.label_valid.to_numpy(bool) & previous.notna().to_numpy(bool)
            moments.append(dict(horizon=horizon, **paired_moments(frame.mid_return.to_numpy()[valid], previous.to_numpy()[valid])))
    returns = []
    for horizon, frame in labels.items():
        valid = frame.label_valid.to_numpy(bool)
        paired = valid & frame.mid_return.notna().to_numpy()
        returns.append(dict(horizon=horizon, n=int(valid.sum()), paired=int(paired.sum()),
            long_sum=float(frame.raw_return.to_numpy()[valid].sum()),
            paired_long_sum=float(frame.raw_return.to_numpy()[paired].sum()),
            mid_sum=float(frame.mid_return.to_numpy()[paired].sum())))
    metrics = receipt['telemetry']
    return dict(date=day, receipt=ref, counts=counts, details=details,
        daily_unique_both_missing_stocks=len({r['code'] for r in details if r['both_missing_seconds']}),
        daily_unique_no_limit_price_stocks=len({r['code'] for r in details if r['no_limit_price']}),
        label_audit=receipt['label_audit'], quote_impacts=receipt['quote_impacts'],
        comparisons=receipt['comparison'], moments=moments, returns=returns, capacity=receipt['capacity'],
        duplicates=receipt['duplicate_audit'], missing_start_cases=receipt['missing_start_cases'],
        traded_without_snapshot=receipt['traded_without_snapshot'],
        query_telemetry=dict(rows=sum(r['read_rows'] for r in metrics),
            bytes=sum(r['bytes_read'] for r in metrics), queries=sum(r['query_count'] for r in metrics),
            max_page_rows=max((r['max_completed_query_rows'] for r in metrics), default=0),
            max_page_bytes=max((r['max_completed_query_bytes'] for r in metrics), default=0)),
        snapshot_wall_seconds=receipt['snapshot_wall_seconds'], wall_seconds=receipt['wall_seconds'])


def summarize(days):
    counts, comparisons, price_bands, capacities = [], [], [], []
    for horizon in HORIZONS:
        audits = [r for day in days for r in day['label_audit'] if r['horizon'] == horizon]
        exclusions = defaultdict(int)
        for audit in audits:
            for key, value in audit['exclusions'].items():
                exclusions[key] += value
        counts.append(dict(horizon=horizon, stock_days=sum(r['stocks'] for r in audits),
            valid_stock_days=sum(r['valid'] for r in audits), exclusions=dict(exclusions),
            no_long=sum(r['no_long'] for r in audits), no_short=sum(r['no_short'] for r in audits),
            new_listing=sum(r['new_listing'] for r in audits), delisting=sum(r['delisting'] for r in audits)))
        moments = [r for day in days for r in day['moments'] if r['horizon'] == horizon]
        returns = [r for day in days for r in day['returns'] if r['horizon'] == horizon]
        n = sum(r['n'] for r in returns)
        comparisons.append(dict(horizon=horizon, **combine_moments(moments),
            valid_stock_days=n, counterparty_mean_bp=sum(r['long_sum'] for r in returns)/n*1e4,
            counterparty_minus_mid_bp=sum(r.get('paired_long_sum', r['long_sum'])-r['mid_sum'] for r in returns)
            /sum(r.get('paired', r['n']) for r in returns)*1e4))
        grouped = defaultdict(list)
        for day in days:
            for row in day['comparisons']:
                if row['horizon'] == horizon:
                    for band in row['by_price']:
                        grouped[band['price_band']].append(band['counterparty_minus_mid_bp'])
        for band, rows in grouped.items():
            number = sum(r['n'] for r in rows)
            price_bands.append(dict(horizon=horizon, price_band=band, stock_days=number,
                mean_bp=sum(r['n']*r.get('mean', 0.) for r in rows if r['n'])/number if number else None))
    capacity_groups = defaultdict(list)
    for day in days:
        for row in day['capacity']:
            capacity_groups[row['window'], row['size_band']].append(row)
    for (window, band), rows in sorted(capacity_groups.items()):
        capacities.append(dict(window=window, size_band=band, days=len(rows),
            stock_days=sum(r['stocks'] for r in rows),
            daily_median_distributions={key: distribution([r[key]['p50'] for r in rows if r[key]['n']])
                for key in ('market_cap', 'window_turnover', 'bid_qty_mean', 'ask_qty_mean', 'bid_notional_mean', 'ask_notional_mean')}))
    return dict(label_counts=counts, comparisons=comparisons, price_bands=price_bands,
        capacity_daily_median_distributions=capacities)


def validate_collection(collection, expected_dates):
    deferred = collection.get('deferred_days', [])
    expected = [d for d in expected_dates if d not in deferred]
    if (len(expected_dates) != 683 or len(set(expected_dates)) != 683
            or collection['dates'] != expected or [r['date'] for r in collection['days']] != expected
            or len(collection['development']) != 425 or collection['approval_revision'] != APPROVAL
            or collection['complete'] != (not deferred)
            or deferred and (collection.get('expected_dates') != expected_dates or not collection.get('deferred_reason'))):
        raise ContractError('标签签收覆盖或已声明缺口不符')
    return deferred


def main():
    started = time.monotonic()
    state = json.loads((CONTROL/'l3-state.json').read_text())
    ref = state.get('collection') or state['partial_collection']
    collection = sources.read_json(ref['path'], ref['sha256'])
    source = sources.Sources()
    deferred = validate_collection(collection, source.dates)
    with ThreadPoolExecutor(max_workers=8) as pool:
        days = list(pool.map(lambda record: read_day(record, {r['date']: r for r in source.prices['days']}), collection['days']))
    value = dict(schema='sse340-label-summary-v1', complete=collection['complete'], collection=ref,
        expected_days=683, signed_days=len(collection['days']), deferred_days=deferred,
        science_hash=collection['science_hash'], approval_revision=APPROVAL, **summarize(days),
        daily_labels=[r for day in days for r in day['label_audit']],
        daily_window_counts=[r for day in days for r in day['counts']],
        daily_unique_counts=[dict(date=day['date'], both_missing_stocks=day['daily_unique_both_missing_stocks'],
            no_limit_price_stocks=day['daily_unique_no_limit_price_stocks']) for day in days],
        missing_side_details=[r for day in days for r in day['details']],
        daily_duplicates=[dict(date=day['date'], **day['duplicates']) for day in days],
        missing_start_cases=[dict(date=day['date'], **r) for day in days for r in day['missing_start_cases']],
        traded_without_snapshot=[dict(date=day['date'], **r) for day in days for r in day['traded_without_snapshot']],
        daily_quote_impacts=[dict(date=day['date'], **r) for day in days for r in day['quote_impacts']],
        query_telemetry=[dict(date=day['date'], **day['query_telemetry']) for day in days],
        production_state=state, report_database_queries=0,
        verification='full native SHA readback of all daily receipts and four payloads per day',
        revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        utc=datetime.now(timezone.utc).isoformat(), wall_seconds=time.monotonic()-started)
    result = put_json('partial-summary.json' if deferred else 'summary.json', value)
    print(json.dumps(dict(summary=result, counts=value['label_counts'], comparisons=value['comparisons'],
        missing_side_windows=len(value['missing_side_details']), wall_seconds=value['wall_seconds'])), flush=True)


if __name__ == '__main__':
    main()
