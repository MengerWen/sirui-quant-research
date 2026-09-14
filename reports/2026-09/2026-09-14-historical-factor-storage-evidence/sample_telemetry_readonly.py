"""Measure one historical 495-column telemetry object and matching panel schema."""
import datetime,gzip,hashlib,io,json,pathlib
import boto3
from botocore.config import Config
cfg=json.loads((pathlib.Path.home()/'.mc/config.json').read_text())['aliases']['quota']
c=boto3.client('s3',endpoint_url=cfg['url'],aws_access_key_id=cfg['accessKey'],
    aws_secret_access_key=cfg['secretKey'],config=Config(connect_timeout=5,read_timeout=60,retries={'max_attempts':1}))
root='outputs/sirui/open5m_count_proxy_bank/open5m_full_history_20250102_20260630_20260808T205904CST_f80a443/output/panel_win0930_0935/'
key=root+'shards/date=2025-01-02.telemetry.json'
r=c.get_object(Bucket='wenjie',Key=key)
b=r['Body'].read();v=json.loads(b)
sizes={k:len(json.dumps(x,ensure_ascii=False,indent=2).encode()) for k,x in v.items()}
lists={k:dict(count=len(x),first_keys=list(x[0]) if x and isinstance(x[0],dict) else None) for k,x in v.items() if isinstance(x,list)}
print(json.dumps(dict(record='telemetry_sample',key=key,etag=r['ETag'],sha256=hashlib.sha256(b).hexdigest(),
    raw_bytes=len(b),gzip_level1_bytes=len(gzip.compress(b,compresslevel=1,mtime=0)),
    field_reserialized_bytes=dict(sorted(sizes.items(),key=lambda x:-x[1])),lists=lists,
    observed_at=datetime.datetime.now().astimezone().isoformat()),ensure_ascii=True),flush=True)
del b,v
try:
    import pyarrow.parquet as pq
    r=c.get_object(Bucket='wenjie',Key=root+'shards/date=2025-01-02.parquet')
    data=r['Body'].read();panel=pq.read_table(io.BytesIO(data))
    prefix=root+'factor_blocks/date=2025-01-02/'
    rows=c.list_objects_v2(Bucket='wenjie',Prefix=prefix)['Contents']
    tables=[]
    for item in rows:
        if item['Key'].endswith('.parquet'):
            tables.append(pq.read_table(io.BytesIO(c.get_object(Bucket='wenjie',Key=item['Key'])['Body'].read())))
    p=panel.to_pandas().sort_values(['date','code']).reset_index(drop=True)
    comparisons=[]
    for t in tables:
        f=t.to_pandas().sort_values(['date','code']).reset_index(drop=True)
        cols=[n for n in f if n not in ('date','code')]
        available=[n for n in cols if n in p]
        comparisons.append(dict(rows=len(f),factors=len(cols),shared=len(available),
            equal=p[available].equals(f[available]) if available else None))
    print(json.dumps(dict(record='panel_block_sample',panel_rows=panel.num_rows,panel_columns=panel.num_columns,
        block_count=len(tables),comparisons=comparisons),ensure_ascii=True),flush=True)
except Exception as err:print(json.dumps(dict(record='panel_block_sample',error=type(err).__name__,message=str(err)[:300])),flush=True)
