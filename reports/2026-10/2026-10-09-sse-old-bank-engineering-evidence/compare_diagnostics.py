
import hashlib,json,gzip,pathlib,datetime
import numpy as np,pandas as pd
from zoneinfo import ZoneInfo
base=pathlib.Path('/home/wenjie/hdd-store/outputs/sirui/sse-old-bank-engineering-20261009')
production=pathlib.Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02/panel_win0930_0935/shards/date=2026-06-30.parquet')
prod=pd.read_parquet(production).set_index('code')
columns=prod.select_dtypes(include=np.number).columns.tolist()
assert len(columns)==2220
records=[];receipt=dict(time=datetime.datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(),execution_revision='7d958bd722c83db37d6bf95147c8fb8636f9432d',production=str(production),production_sha256=hashlib.sha256(production.read_bytes()).hexdigest(),production_numeric_columns=len(columns),stocks=[])
for code in ('000001','300750'):
 root=base/f'{code}-2026-06-30'
 result=json.loads((root/'result.json').read_text())
 progress=json.loads((root/'progress.json').read_text())
 assert result['passed'] and progress['phase']=='complete'
 shard=root/'panel_win0930_0935/shards/date=2026-06-30.parquet'
 actual=pd.read_parquet(shard).set_index('code')
 assert actual.index.tolist()==[code]
 compared=actual.select_dtypes(include=np.number).columns.tolist()
 assert len(compared)==288 and set(compared).issubset(columns)
 receipt['compared_columns']=len(compared)
 receipt['omitted_source_audit_columns']=len(columns)-len(compared)
 assert all(c.startswith('diag__') for c in set(columns)-set(compared))
 a=prod.loc[code,compared].to_numpy(dtype=float);b=actual.loc[code,compared].to_numpy(dtype=float)
 equal=(a==b)|(np.isnan(a)&np.isnan(b))
 for col,av,bv,eq in zip(compared,a,b,equal):
  records.append(dict(code=code,column=col,exact_equal=bool(eq),nan_mismatch=bool(np.isnan(av)!=np.isnan(bv)),absolute_difference=float(abs(av-bv)) if np.isfinite(av) and np.isfinite(bv) else None))
 manifest=json.loads(gzip.decompress((root/'panel_win0930_0935/shards/date=2026-06-30.telemetry.json.gz').read_bytes()))
 queries=[json.loads(x) for x in (root/'performance/query_telemetry.jsonl').read_text().splitlines()]
 assert manifest['l2_table_parallelism']==1 and manifest['l2_query_count']==sum(x['query_count'] for x in queries)
 stock=dict(code=code,exact_columns=int(equal.sum()),mismatched_columns=[compared[i] for i in np.flatnonzero(~equal)],max_absolute_difference=max((x['absolute_difference'] or 0 for x in records if x['code']==code),default=0),run_root=str(root),business_revision=result['business_revision'],result_passed=result['passed'],progress=progress,run_sha256=hashlib.sha256(shard.read_bytes()).hexdigest(),queries=queries,query_count=manifest['l2_query_count'],table_rows=manifest['table_rows'],quote_validation=manifest['quote_tick_daily_validation'],runner_wall_seconds=result['wall_seconds'])
 receipt['stocks'].append(stock)
pd.DataFrame(records).to_csv(base/'szse-exact-comparison.csv',index=False)
receipt['passed']=all(not x['mismatched_columns'] for x in receipt['stocks'])
(base/'diagnostic-verification.json').write_text(json.dumps(receipt,indent=2,allow_nan=False)+'\n')
print(json.dumps(dict(passed=receipt['passed'],stocks=[{k:x[k] for k in ('code','exact_columns','mismatched_columns','max_absolute_difference','query_count','runner_wall_seconds')} for x in receipt['stocks']]),indent=2),flush=True)
assert receipt['passed']
