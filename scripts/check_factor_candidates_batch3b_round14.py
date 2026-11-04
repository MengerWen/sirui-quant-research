"""Bounded round14 Shenzhen ETF checks through the shared research gateway."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from pathlib import Path
import subprocess
import time

import check_factor_candidates_batch3b as prior

DAY = '2026-07-03'
CODES = ('159915', '159919')
COLUMNS = ('code', 'data_time', 'received_time', 'price', 'qty', 'side', 'seq', 'channel_no')


def sample_spec(table, code):
    from snapshot.query_plan import QueryPlan
    if table not in ('order', 'trade') or code not in CODES:
        raise ValueError('unapproved round14 ETF sample')
    plan = QueryPlan.for_research(DAY, [code], tables=(table,), columns_by_table={table: COLUMNS})
    return plan.code_range_spec(table, [code])


def sample_summary(frame, table):
    import pandas as pd
    stamps = pd.to_datetime(frame.data_time, format='ISO8601', errors='raise')
    if stamps.isna().any() or not stamps.dt.strftime('%Y-%m-%d').eq(DAY).all():
        raise ValueError('ETF event clock lies outside the requested date')
    result = dict(rows=len(frame), fields=list(frame),
        non_null={c: int(frame[c].notna().sum()) for c in frame},
        side_values={str(k): int(n) for k, n in frame.side.value_counts(dropna=False).items()},
        first_event=str(stamps.min()), last_event=str(stamps.max()), raw_rows_persisted=False)
    if table == 'trade':
        opening = frame.loc[stamps.ge(DAY+' 09:30:00') & stamps.lt(DAY+' 09:35:00')]
        result['opening_trade_direction'] = prior.trade_summary(opening, DAY)
    return result


def pressure_selection(results):
    if len(results) != 4 or any(r['status'] != 'sampled' for r in results):
        return dict(status='blocked_query_evidence', codes=None)
    found = any(r['summary']['rows'] for r in results)
    codes = list(prior.ETF_CODES) if found else [c for c in prior.ETF_CODES if c != '159915']
    own_trade = next(r for r in results if r['table'] == 'trade' and r['code'] == '159915')
    return dict(status='ten_products' if found else 'nine_sse_products', codes=codes,
        shenzhen_etf_found=found, source_159915_trade_rows=own_trade['summary']['rows'],
        note='Any order-table evidence establishes location only; pressure still consumes trade.side, never order direction.')


def read_sample(table, code, metrics, popen_factory):
    from snapshot.io import load_table_code_range
    return load_table_code_range(sample_spec(table, code), arrow_threads=1,
        metrics=metrics, query_timeout_seconds=90, popen_factory=popen_factory)


def run(args):
    import pandas as pd
    import pyarrow as pa
    from snapshot.account_sql import account_sql_limit
    from snapshot.io import StreamMetrics, DorisQueryError
    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    peers = prior.admit('wangly', args.revision)
    ledger = prior.CallLedger(args.output, dict(account='wangly', revision=args.revision,
        peers=peers, shared_sql_limit=account_sql_limit()), {'sz_etf_doris': 4})
    wall, cpu = time.perf_counter(), time.process_time()
    current = {}

    def counted(*a, **kw):
        prior.admit('wangly', args.revision)
        ledger.reserve('sz_etf_doris', current.copy())
        return subprocess.Popen(*a, **kw)

    try:
        for code in CODES:
            for table in ('order', 'trade'):
                current.clear()
                current.update(date=DAY, code=code, table=table)
                metrics = StreamMetrics()
                try:
                    parts = read_sample(table, code, metrics, counted)
                    frame = pd.concat(parts.values(), ignore_index=True) if parts else pd.DataFrame(columns=COLUMNS)
                    result = dict(current, status='sampled', summary=sample_summary(frame, table))
                    del frame, parts
                except DorisQueryError as exc:
                    result = dict(current, status='query_failed', error_type=type(exc).__name__)
                result['telemetry'] = asdict(metrics)
                ledger.value['results'].append(result)
                ledger.save()
        ledger.value['pressure_selection'] = pressure_selection(ledger.value['results'])
        ledger.value['status'] = 'completed_samples_only'
    finally:
        ledger.value.update(completed_at=prior.moment().isoformat(),
            wall_seconds=time.perf_counter()-wall, cpu_seconds=time.process_time()-cpu,
            raw_rows_persisted=False)
        ledger.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--output', type=Path, required=True)
    run(parser.parse_args())


if __name__ == '__main__':
    main()
