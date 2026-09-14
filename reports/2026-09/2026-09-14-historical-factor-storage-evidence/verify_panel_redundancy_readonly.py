"""Read representative legacy panels; compare stored factor values and diagnostics."""
import collections,datetime,hashlib,json,pathlib
import pandas as pd
import pyarrow.parquet as pq
base=pathlib.Path.home()/'hdd-store/outputs/sirui'
r5=next((base/'open5m_count_proxy_bank').glob('open5m_full*'))/'output/panel_win0930_0935'
for day in ('2025-01-02','2026-04-01','2026-06-30'):
    p=r5/f'shards/date={day}.parquet';pf=pq.ParquetFile(p)
    diag=[n for n in pf.schema_arrow.names if n.startswith('diag__')]
    table=pf.read(columns=diag)
    print(json.dumps(dict(record='495_diagnostic_sample',day=day,rows=pf.metadata.num_rows,
        columns=len(pf.schema_arrow.names),diagnostic_columns=len(diag),
        all_null_columns=sum(table[n].null_count==table.num_rows for n in diag)),ensure_ascii=True),flush=True)
    if day!='2025-01-02':continue
    panel=pf.read().to_pandas().sort_values(['date','code']).reset_index(drop=True)
    comparisons=[]
    for p in sorted((r5/f'factor_blocks/date={day}').rglob('*.parquet')):
        frame=pd.read_parquet(p).sort_values(['date','code']).reset_index(drop=True)
        cols=[n for n in frame if n not in ('date','code')]
        comparisons.append(dict(path=str(p),factors=len(cols),keys_equal=panel[['date','code']].equals(frame[['date','code']]),
            values_equal=panel[cols].equals(frame[cols])))
    print(json.dumps(dict(record='495_panel_block_equality',day=day,comparisons=comparisons),ensure_ascii=True),flush=True)
r3=next((base/'open3m-fixed-history').glob('*405cfc8c'))/'algobench/panel_win0930_0933/shards/date=2025-01-02.parquet'
frame=pd.read_parquet(r3);groups=collections.defaultdict(list)
for n in frame:
    if n in ('date','code','engine_schema_version','config_hash','registry_hash','scorer_registry_hash'):continue
    s=frame[n];digest=hashlib.sha256(pd.util.hash_pandas_object(s,index=False).values.tobytes()).hexdigest()
    groups[(str(s.dtype),digest)].append(n)
duplicates=[]
for names in groups.values():
    if len(names)<2:continue
    if not all(frame[names[0]].equals(frame[n]) for n in names[1:]):continue
    duplicates.append(names)
print(json.dumps(dict(record='165_duplicate_columns_sample',path=str(r3),rows=len(frame),columns=len(frame.columns),
    duplicate_groups=duplicates,excess_columns=sum(len(n)-1 for n in duplicates),
    observed_at=datetime.datetime.now().astimezone().isoformat()),ensure_ascii=True),flush=True)
