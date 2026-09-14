"""Read the legacy factor output families and their scratch dependencies."""
import concurrent.futures
import datetime
import json
import os
import pathlib
import subprocess
import sys
import time

import boto3
from botocore.config import Config

home = pathlib.Path.home()
cfg = json.loads((home / '.mc/config.json').read_text())['aliases']['quota']
client = boto3.client('s3', endpoint_url=cfg['url'], aws_access_key_id=cfg['accessKey'],
    aws_secret_access_key=cfg['secretKey'], config=Config(connect_timeout=5,
        read_timeout=10, retries={'max_attempts': 0}, max_pool_connections=4))
BUCKET = home.name

def emit(record):
    print(json.dumps(record,ensure_ascii=True,separators=(',',':')),flush=True)

def selected(group):
    return group.startswith(('open3m','open5m','ml-','ml_','intraday_ml','algobench',
                            'l2-three-second-gate-audit','formal_kernel_calibration_open5m'))

def list_node(prefix, recursive=False):
    rows, children, token = [], [], None
    for _ in range(80):
        args = dict(Bucket=BUCKET,Prefix=prefix,MaxKeys=1000)
        if not recursive: args['Delimiter'] = '/'
        if token: args['ContinuationToken'] = token
        page = client.list_objects_v2(**args)
        rows.extend(page.get('Contents',[]))
        children.extend(p['Prefix'] for p in page.get('CommonPrefixes',[]))
        if not page.get('IsTruncated'): return rows,children
        token=page['NextContinuationToken']
    raise ValueError('prefix exceeded page budget')

started=time.monotonic()
repo=home/'src/sirui-quant-research'
links=[]
for root,dirs,files in os.walk(home/'hdd-store/outputs/sirui/formal-results',followlinks=False):
    for name in dirs+files:
        p=pathlib.Path(root)/name
        if p.is_symlink():links.append(dict(path=str(p),target=os.readlink(p)))
emit(dict(record='preflight',observed_at=datetime.datetime.now().astimezone().isoformat(),
    user=BUCKET,revision=subprocess.check_output(['git','-C',str(repo),'rev-parse','HEAD'],text=True).strip(),
    status=subprocess.check_output(['git','-C',str(repo),'status','--short'],text=True),formal_links=links))
roots=[]
for prefix in ('outputs/sirui/','scratch/sirui/'):
    _,children=list_node(prefix)
    names=[p for p in children if selected(p[len(prefix):].strip('/'))]
    emit(dict(record='scope',parent=prefix,included=names,excluded=[p for p in children if p not in names]))
    roots.extend(names)

pending=[(p,False,0) for p in roots]
errors=[]
count=total=nodes=0
last_progress=started
seen=set()
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
    futures={}
    while pending or futures:
        while pending and len(futures)<4:
            prefix,recursive,attempt=pending.pop()
            futures[pool.submit(list_node,prefix,recursive)]=(prefix,recursive,attempt)
        done,_=concurrent.futures.wait(futures,return_when=concurrent.futures.FIRST_COMPLETED)
        for future in done:
            prefix,recursive,attempt=futures.pop(future)
            try:rows,children=future.result()
            except Exception as err:
                if attempt<1:
                    pending.insert(0,(prefix,recursive,attempt+1))
                else:
                    error=dict(prefix=prefix,error_type=type(err).__name__)
                    errors.append(error);emit(dict(record='error',**error))
                continue
            nodes+=1
            for row in rows:
                if row['Key'] in seen:raise ValueError('overlapping inventory partitions')
                seen.add(row['Key']);count+=1;total+=row['Size']
                emit(dict(record='object',key=row['Key'],size=row['Size'],
                    etag=row.get('ETag'),modified=row['LastModified'].isoformat()))
            for child in children:pending.append((child,'/date=' in child,0))
        if time.monotonic()-last_progress>25:
            print(json.dumps(dict(progress_nodes=nodes,objects=count,pending=len(pending),errors=len(errors))),file=sys.stderr,flush=True)
            last_progress=time.monotonic()
emit(dict(record='completion',complete=not errors,errors=errors,roots=roots,objects=count,bytes=total,
    nodes=nodes,seconds=time.monotonic()-started,finished_at=datetime.datetime.now().astimezone().isoformat()))
