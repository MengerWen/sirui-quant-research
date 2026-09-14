"""Read bounded historical result manifests. No server mutation."""
import concurrent.futures
import datetime
import hashlib
import json
import pathlib
import boto3
from botocore.config import Config

cfg=json.loads((pathlib.Path.home()/'.mc/config.json').read_text())['aliases']['quota']
c=boto3.client('s3',endpoint_url=cfg['url'],aws_access_key_id=cfg['accessKey'],
    aws_secret_access_key=cfg['secretKey'],config=Config(connect_timeout=5,read_timeout=30,
    retries={'max_attempts':1},max_pool_connections=2))

def read(key):
    try:
        response=c.get_object(Bucket='wenjie',Key=key,Range='bytes=0-1000000')
        data=response['Body'].read()
        try:payload=json.loads(data)
        except (ValueError,UnicodeError):payload=data.decode('utf-8',errors='replace')
        return dict(key=key,bytes=len(data),sha256=hashlib.sha256(data).hexdigest(),
            etag=response['ETag'],payload=payload,observed_at=datetime.datetime.now().astimezone().isoformat())
    except Exception as err:return dict(key=key,error=type(err).__name__)

with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
    for result in pool.map(read,TARGET_KEYS):
        print(json.dumps(result,ensure_ascii=True),flush=True)
