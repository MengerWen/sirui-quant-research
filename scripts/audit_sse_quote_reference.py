"""Measure bounded single-day SSE L2 quote grid and compare PIT membership."""
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import subprocess
import sys
import time
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
import pandas as pd
from algobench.paths import ensure_reuse_paths
from algobench.sse_clock_runtime import TABLES,sse_code_domain
from algobench.sse_clock_audit import quote_grid_counts
from algobench.anchors.sse_reference import load_reference,sha256
from algobench.sse_quote_tick import build_validation


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--date',required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--reference-root',type=Path,required=True)
    p.add_argument('--pilot',action='store_true');p.add_argument('--existing-raw',type=Path)
    p.add_argument('--validate-only',action='store_true')
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    if a.validate_only:
        measurement=json.loads((a.output/'measurement.json').read_text())
    else:
        start=time.perf_counter();receipts=[];quotes=[];observed=set();files=[]
        if a.existing_raw:
            for table in TABLES:
                path=a.existing_raw/f'{table}.parquet'
                columns=['code']+(['price'] if table!='cancel' else [])
                f=pd.read_parquet(path,columns=columns);observed.update(f.code.astype(str).unique())
                if table!='cancel':
                    quotes.extend(dict(code=str(code),table=table,**quote_grid_counts(g,source_unit='yuan')) for code,g in f.groupby('code'))
                files.append(dict(path=str(path),bytes=path.stat().st_size,sha256=sha256(path)))
        else:
            ensure_reuse_paths()
            from snapshot.query_plan import QueryPlan,iter_raw_day_by_code
            codes=sse_code_domain()[:80] if a.pilot else sse_code_domain()
            plan=QueryPlan.for_research(a.date,codes,tables=TABLES,columns_by_table={
                t:('code','data_time')+(('price',) if t!='cancel' else ()) for t in TABLES},
                data_time_upper_bound=f'{a.date} 09:35:00')
            parts={t:[] for t in TABLES}
            for stock in iter_raw_day_by_code(plan,arrow_threads=4,telemetry_sink=lambda r:receipts.append(asdict(r))):
                for table in TABLES:
                    f=getattr(stock,table)
                    if f.empty:continue
                    f=f.loc[pd.to_datetime(f.data_time).lt(f'{a.date} 09:35:00')]
                    observed.update(f.code.astype(str).unique());parts[table].append(f)
                    if table!='cancel':quotes.append(dict(code=stock.code,table=table,**quote_grid_counts(f,source_unit='yuan')))
            for table,frames in parts.items():
                path=a.output/f'{table}.parquet'
                pd.concat(frames,ignore_index=True).to_parquet(path,index=False)
                files.append(dict(path=str(path),bytes=path.stat().st_size,sha256=sha256(path)))
        universe=load_reference(a.reference_root,[a.date],require_accepted=False)
        if a.pilot:universe=universe.loc[universe.code.isin(sse_code_domain()[:80])]
        (a.output/'query-receipts.json').write_text(json.dumps(receipts,indent=2)+'\n')
        members=set(universe.code.astype(str));missing=universe.loc[~universe.code.isin(observed)]
        discrepancies=[]
        for row in missing.itertuples(index=False):
            reason='suspended_zero_daily_volume' if row.is_suspended else 'no_early_window_l2_despite_daily_trades'
            discrepancies.append(dict(code=row.code,name=None if pd.isna(row.name) else row.name,reason=reason,
                volume=str(row.volume),source_status=row.status,de_listed_date=row.de_listed_date))
        measurement=dict(date=a.date,pilot=a.pilot,window='00:00:00<=data_time<09:35:00',
            revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
            query_count=sum(r['query_count'] for r in receipts),bytes_read=sum(r['bytes_read'] for r in receipts),
            read_rows=sum(r['read_rows'] for r in receipts),telemetry=receipts,input_files=files,
            positive_quotes=sum(q['positive_prices'] for q in quotes),
            quote_alignment_failure_count=sum(q['alignment_failure_count'] for q in quotes),
            observed_stock_count=len(observed),reference_stock_count=len(members),
            l2_without_member=sorted(observed-members),members_without_l2=discrepancies,
            total_seconds=time.perf_counter()-start)
        (a.output/'measurement.json').write_text(json.dumps(measurement,indent=2,ensure_ascii=False)+'\n')
        pd.DataFrame(quotes).to_csv(a.output/'quotes.csv',index=False)
    if not a.pilot:
        document=build_validation(a.reference_root,a.date,l2_measurement=measurement)
        (a.output/'quote-reference.json').write_text(json.dumps(document,ensure_ascii=False,indent=2)+'\n')
        print(json.dumps(dict(date=a.date,status=document['quote_tick_daily_validation']['status'],failures=document['quote_tick_daily_validation']['failures'])),flush=True)
    print(json.dumps({k:v for k,v in measurement.items() if k not in ('telemetry','input_files','members_without_l2')}),flush=True)


if __name__=='__main__':main()
