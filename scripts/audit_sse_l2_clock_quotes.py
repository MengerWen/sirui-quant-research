"""Read one causal SSE L2 window once for quote alignment and event distances."""
import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'因子/algobench/src'))
import pandas as pd
from algobench.paths import ensure_reuse_paths
from algobench.sse_clock_runtime import FIELDS, TABLES, sse_code_domain
from algobench.sse_clock_audit import audit_event_distances, quote_grid_counts


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--date', required=True)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--reference', type=Path, required=True)
    p.add_argument('--pilot', action='store_true')
    p.add_argument('--existing-raw', type=Path)
    a = p.parse_args()
    a.output.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    telemetry, quotes = [], []
    raw_paths = []
    if a.existing_raw:
        raw_paths = [a.existing_raw/f'{t}.parquet' for t in TABLES]
        for table, path in zip(TABLES, raw_paths):
            if table != 'cancel':
                for code, f in pd.read_parquet(path, columns=['code','price']).groupby('code'):
                    quotes.append(dict(code=code, table=table, **quote_grid_counts(f, source_unit='yuan')))
    else:
        ensure_reuse_paths()
        from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
        codes = sse_code_domain()[:80] if a.pilot else sse_code_domain()
        plan = QueryPlan.for_research(a.date, codes, tables=TABLES,
            columns_by_table={t:FIELDS+(('price',) if t != 'cancel' else ()) for t in TABLES},
            data_time_upper_bound=f'{a.date} 09:35:00')
        parts = {t:[] for t in TABLES}
        for stock in iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=lambda r:telemetry.append(asdict(r))):
            for table in TABLES:
                f = getattr(stock, table)
                if len(f):
                    f = f.loc[pd.to_datetime(f.data_time).lt(f'{a.date} 09:35:00')]
                    parts[table].append(f)
                    if table != 'cancel':
                        quotes.append(dict(code=stock.code, table=table, **quote_grid_counts(f, source_unit='yuan')))
        for table, frames in parts.items():
            path = a.output/f'{table}.parquet'
            pd.concat(frames, ignore_index=True).to_parquet(path, index=False)
            raw_paths.append(path)
    pd.DataFrame(quotes).to_csv(a.output/'quotes.csv', index=False)
    read_seconds = time.perf_counter()-started
    result = dict(date=a.date, revision=subprocess.check_output(['git','rev-parse','HEAD'], cwd=ROOT, text=True).strip(),
        pilot=a.pilot, source_price_unit='yuan', normalized_price_scale=10000, raw_units_per_tick=100,
        existing_raw=str(a.existing_raw) if a.existing_raw else None,
        telemetry=telemetry, input_files=[dict(path=str(p), bytes=p.stat().st_size,
            sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in raw_paths],
        query_count=sum(r['query_count'] for r in telemetry), bytes_read=sum(r['bytes_read'] for r in telemetry),
        read_rows=sum(r['read_rows'] for r in telemetry), retained_rows=sum(r['retained_rows'] for r in telemetry),
        read_and_persist_seconds=read_seconds, quote_alignment_failure_count=sum(q['alignment_failure_count'] for q in quotes),
        observed_stock_count=len(set(q['code'] for q in quotes)))
    if not a.pilot:
        raw = pd.concat([pd.read_parquet(p, columns=list(FIELDS)) for p in raw_paths], ignore_index=True)
        reference = pd.read_parquet(a.reference)
        audit = audit_event_distances(raw, reference, day=a.date)
        (a.output/'event-distance-audit.json').write_text(json.dumps(audit, indent=2, allow_nan=False)+'\n')
    result['total_seconds'] = time.perf_counter()-started
    (a.output/'measurement.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k not in ('telemetry','input_files')}), flush=True)


if __name__ == '__main__':
    main()
