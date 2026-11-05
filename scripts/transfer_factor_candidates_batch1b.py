"""Verify local relay files and receive bounded 1b payloads into wenjie S3."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import time

REPO=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(REPO/'因子/algobench/src'),str(REPO/'lv2_snapshot_workspace/src')]
MAX_FILE_BYTES=256<<20
TARGET_ROOT=Path('/home/wenjie/hdd-store/scratch/sirui/factor-candidates/round18-a')


def hash_file(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(1<<20),b''):h.update(block)
    return h.hexdigest()


def read_exact(stream,size):
    parts=[];remaining=size
    while remaining:
        block=stream.read(min(1<<20,remaining))
        if not block:raise ValueError('transfer ended inside a declared file')
        parts.append(block);remaining-=len(block)
    return b''.join(parts)


def validate_inventory(inventory):
    files=inventory['files']
    if len({r['id'] for r in files})!=len(files):raise ValueError('transfer identities repeat')
    physical={}
    for row in files:
        target=Path(row['target'])
        if target.parent!=TARGET_ROOT or target.name in ('','..'):
            raise ValueError('transfer target outside the approved scratch root')
        if not 0<row['bytes']<=MAX_FILE_BYTES or len(row['sha256'])!=64:
            raise ValueError('transfer component size or SHA invalid')
        previous=physical.setdefault(str(target),(row['bytes'],row['sha256']))
        if previous!=(row['bytes'],row['sha256']):raise ValueError('two source identities disagree on a target')
    total=sum(n for n,_ in physical.values())+inventory['already_transferred_unique_bytes']
    if total>3<<30:raise ValueError('aggregate transfer payload exceeds three GiB')
    return files,total


def existing_verified(objects,row):
    key=Path(row['target']).relative_to('/home/wenjie/hdd-store').as_posix()
    try:identity=objects.head(key)
    except Exception as error:
        if getattr(error,'status',None)==404:return False
        raise
    if identity['bytes']!=row['bytes'] or objects.hash(identity)!=row['sha256']:
        raise ValueError('existing target differs; preserve it for inspection')
    return True


def receive_payload(objects,row,payload):
    if len(payload)!=row['bytes'] or hashlib.sha256(payload).hexdigest()!=row['sha256']:
        raise ValueError('relay payload checksum differs')
    key=Path(row['target']).relative_to('/home/wenjie/hdd-store').as_posix()
    headers={'Content-Type':'application/octet-stream','x-amz-meta-uid':str(os.getuid()),
             'x-amz-meta-gid':str(os.getgid()),'x-amz-meta-mode':str(stat.S_IFREG|0o600)}
    with objects.request('PUT','/wenjie/'+key,data=payload,headers=headers) as response:response.read()
    if not existing_verified(objects,row):raise ValueError('native target readback missing')


def receive(args):
    from cleanup_s3_retired_trials import client
    from algobench.artifact_io import ObjectPublication,publish_file
    from algobench.durable_control import durable_json
    if os.getuid()!=1005 or Path.home()!=Path('/home/wenjie'):
        raise ValueError('native transfer receiver requires wenjie')
    inventory=json.loads(args.inventory.read_text(encoding='utf-8'));files,total=validate_inventory(inventory)
    expected={r['id']:r for r in files};objects=client('wenjie')
    publication=ObjectPublication.for_path(args.progress)
    state=publication.read_json(args.progress,optional=True) or dict(files=[],complete=False)
    inventory_sha=hash_file(args.inventory)
    if state.get('inventory_sha256',inventory_sha)!=inventory_sha:raise ValueError('resume inventory differs')
    state.update(inventory_sha256=inventory_sha,unique_payload_bytes=total)
    completed={r['id']:r for r in state['files']}
    if not set(completed)<=set(expected):raise ValueError('receiver progress contains an unknown identity')
    args.hot.mkdir(parents=True,exist_ok=True)
    print(json.dumps(dict(event='receiver_ready',expected=len(expected),completed=len(completed))),flush=True)
    while True:
        line=sys.stdin.buffer.readline(8193)
        if not line:break
        if len(line)>8192 or not line.endswith(b'\n'):raise ValueError('bounded transfer header required')
        header=json.loads(line);identifier=header['id']
        if identifier not in expected:raise ValueError('transfer identity not registered')
        row=expected[identifier];reuse=existing_verified(objects,row)
        print(json.dumps(dict(event='file_ready',id=identifier,needs_data=not reuse)),flush=True)
        if not reuse:
            payload=read_exact(sys.stdin.buffer,row['bytes'])
            receive_payload(objects,row,payload);del payload
        record={k:v for k,v in row.items() if k!='local'}
        record['native_sha_verified']=True;completed[identifier]=record
        state.update(files=list(completed.values()),complete=set(completed)==set(expected),updated_epoch=time.time())
        local=args.hot/'transfer-progress.json';durable_json(local,state)
        publish_file(local,args.progress,object_publication=publication,prepare_parent=False)
        print(json.dumps(dict(event='file_accepted',id=identifier,sha256=row['sha256'],reused=reuse,
                              completed=len(completed))),flush=True)
    if not state['complete']:return 3
    final=dict(schema='factor-candidates-batch1b-transfer-v1',complete=True,native_sha_verified=True,
        request=inventory['request'],request_sha256=inventory['request_sha256'],projection=inventory['projection'],
        files=list(completed.values()),existing_files=inventory['existing_files'])
    local=args.hot/'transfer-manifest.json';durable_json(local,final)
    publish_file(local,args.complete_manifest,object_publication=publication,prepare_parent=False)
    print(json.dumps(dict(event='transfer_complete',files=len(completed),unique_payload_bytes=total,
                          manifest=str(args.complete_manifest),sha256=hash_file(local))),flush=True)
    return 0


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inventory',type=Path,required=True)
    parser.add_argument('--progress',type=Path,required=True)
    parser.add_argument('--hot',type=Path,required=True)
    parser.add_argument('--complete-manifest',type=Path,required=True)
    args=parser.parse_args()
    if args.complete_manifest.parent!=TARGET_ROOT or args.progress.parent!=TARGET_ROOT or args.hot.parent!=Path('/tmp') or not args.hot.name.startswith('wenjie-fc-round18-a-receive-'):
        raise ValueError('receiver control paths outside the task namespace')
    return receive(args)


if __name__=='__main__':raise SystemExit(main())
