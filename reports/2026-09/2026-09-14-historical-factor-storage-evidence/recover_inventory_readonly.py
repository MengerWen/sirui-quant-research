"""List remaining historical prefixes with smaller pages and longer read timeout."""
import concurrent.futures
import datetime
import json
import pathlib
import time
import boto3
from botocore.config import Config
cfg=json.loads((pathlib.Path.home()/'.mc/config.json').read_text())['aliases']['quota']
c=boto3.client('s3',endpoint_url=cfg['url'],aws_access_key_id=cfg['accessKey'],
    aws_secret_access_key=cfg['secretKey'],config=Config(connect_timeout=5,read_timeout=60,
    retries={'max_attempts':1},max_pool_connections=4))
def emit(v):print(json.dumps(v,ensure_ascii=True),flush=True)
def scan(prefix):
    token=None
    rows=[];children=[]
    while True:
        args=dict(Bucket='wenjie',Prefix=prefix,Delimiter='/',MaxKeys=100)
        if token:args['ContinuationToken']=token
        p=c.list_objects_v2(**args)
        rows.extend(p.get('Contents',[]));children.extend(v['Prefix'] for v in p.get('CommonPrefixes',[]))
        if not p.get('IsTruncated'):return rows,children
        token=p['NextContinuationToken']
pending=list(PREFIXES);errors=[];count=total=0;started=time.monotonic()
emit(dict(record='recovery_scope',prefixes=PREFIXES,observed_at=datetime.datetime.now().astimezone().isoformat()))
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
    active={}
    while pending or active:
        while pending and len(active)<4:
            prefix=pending.pop();active[pool.submit(scan,prefix)]=prefix
        done,_=concurrent.futures.wait(active,return_when=concurrent.futures.FIRST_COMPLETED)
        for f in done:
            prefix=active.pop(f)
            try:rows,children=f.result()
            except Exception as err:
                errors.append(prefix);emit(dict(record='error',prefix=prefix,error_type=type(err).__name__));continue
            pending.extend(children)
            for r in rows:
                count+=1;total+=r['Size'];emit(dict(record='object',key=r['Key'],size=r['Size'],etag=r.get('ETag'),modified=r['LastModified'].isoformat()))
emit(dict(record='completion',complete=not errors,errors=errors,objects=count,bytes=total,
    seconds=time.monotonic()-started,finished_at=datetime.datetime.now().astimezone().isoformat()))
