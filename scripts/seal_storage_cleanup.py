"""核对本次全部新增、删除和保留证据，封存账户净变化。"""
from concurrent.futures import ThreadPoolExecutor
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import zipfile

from cleanup_inactive_storage_hot import TASK
from retire_large_s3_artifacts import BoundedReads,client,put,raw_json
from algobench.durable_control import durable_json
from algobench.formal_large_artifact_retention import PRODUCTION_CERTIFICATE


def sha(raw):return hashlib.sha256(raw).hexdigest()


def account_additions(objects,account,ledger):
    entries={}
    for line in ledger.read_bytes().splitlines():
        row=json.loads(line)
        if row['account']!=account:raise ValueError('addition ledger has another account')
        if row['key'] in entries and entries[row['key']]!=row:raise ValueError('addition identity changed')
        entries[row['key']]=row
    def check(row):
        if objects.absent(row['key']):raise ValueError('recorded addition missing at final accounting')
        identity=objects.head(row['key'])
        if identity['bytes']!=row['bytes'] or objects.hash(identity)!=row['sha256']:
            raise ValueError('addition differs at full final readback')
        return dict(identity=identity,sha256=row['sha256'])
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows=list(pool.map(check,entries.values()))
    keys={r['identity']['key'] for r in rows};token=None
    while True:
        page=objects.page(PRODUCTION_CERTIFICATE,token=token,limit=1000)
        if any(r['key'] not in keys for r in page['rows']):raise ValueError('unaccounted task-prefix object')
        if page['complete']:break
        token=page['next_token']
    return rows


def self_counted_receipt(value):
    value=dict(value)
    for _ in range(20):
        raw=raw_json(value);size=len(raw)
        expected=value['other_added_bytes']+size
        if value.get('added_bytes')==expected and value.get('receipt_bytes')==size:
            return raw
        value.update(added_bytes=expected,receipt_bytes=size,net_s3_released_bytes=value['removed_s3_bytes']-expected)
    raise ValueError('self-accounting receipt failed to converge')


def evidence_archive(base):
    output=io.BytesIO();files=[]
    with zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as package:
        for path in sorted(base.rglob('*')):
            name=path.relative_to(base).as_posix()
            if (not path.is_file() or path.is_symlink() or name.startswith('guard-runtime/')
                    or 'seal-' in path.name or path.suffix not in ('.json','.jsonl','.log','.txt','.path')):continue
            before=path.stat();raw=path.read_bytes();after=path.stat()
            if (before.st_mtime_ns,before.st_size)!=(after.st_mtime_ns,after.st_size):
                raise ValueError('evidence changed during final archive')
            if len(raw)>32*1024**2:raise ValueError('control file exceeds bounded evidence size')
            files.append(dict(path=name,bytes=len(raw),sha256=sha(raw)))
            package.writestr(name,raw)
        package.writestr('CONTENTS.json',raw_json(files))
    raw=output.getvalue()
    if len(raw)>64*1024**2:raise ValueError('compressed control evidence exceeds budget')
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        if package.testzip() is not None:raise ValueError('control ZIP CRC differs')
        for row in files:
            content=package.read(row['path'])
            if sha(content)!=row['sha256'] or len(content)!=row['bytes']:raise ValueError('control ZIP SHA differs')
    return raw,files


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--account',choices=['wenjie','wangly'],required=True)
    args=p.parse_args();account=args.account;base=Path.home()/'.local/state/sirui'/TASK
    if Path.home()!=Path('/home')/account or os.getuid()!=({'wenjie':1005,'wangly':1007}[account]):raise ValueError('wrong account')
    os.environ['SIRUI_CLEANUP_ADDITIONS']=str(base/'additions.jsonl')
    objects=BoundedReads(client(account));hot=json.loads((base/'hot-apply.json').read_bytes())
    if any('prepared_files' in r for r in hot['results']):raise ValueError('hot materials not released')
    if account=='wangly':
        verified=json.loads((base/'logs/verification.json').read_bytes())
        resume=json.loads((base/'logs/resume-verification.json').read_bytes())
        if not verified['passed'] or not resume['passed']:raise ValueError('production readers or cleanup not verified')
        removed=verified['removed_bytes'];count=verified['removed']
        z5=json.loads((base/'z5/COMPLETE.json').read_bytes())
        if z5['passed'] is not False:raise ValueError('r05 preservation scope changed')
    else:removed=0;count=0
    raw,files=evidence_archive(base)
    evidence=put(objects,account,PRODUCTION_CERTIFICATE+'evidence/'+account+'/'+sha(raw)+'.zip',raw)
    additions=account_additions(objects,account,base/'additions.jsonl')
    raw=self_counted_receipt(dict(schema='two-account-cleanup-final-v1',account=account,
        removed_s3_objects=count,removed_s3_bytes=removed,
        released_hot_files=sum(r.get('files',0) for r in hot['results']),
        released_hot_logical_bytes=sum(r.get('logical_bytes',0) for r in hot['results']),
        released_hot_allocated_bytes=sum(r.get('allocated_bytes',0) for r in hot['results']),
        added_objects=len(additions)+1,other_added_bytes=sum(r['identity']['bytes'] for r in additions),
        additions=additions,evidence=evidence,evidence_files=len(files),
        physical_accounting='native object identities; hot release is separate from S3',
        r05_preserved=account=='wangly',final_s3_write=True))
    key=PRODUCTION_CERTIFICATE+'final/'+account+'/COMPLETE.json'
    if not objects.absent(key):raise ValueError('final receipt already exists; verify existing seal instead of rewriting')
    final=put(objects,account,key,raw)
    # No S3 writes follow the self-counted immutable seal.
    durable_json(base/'seal-result.json',dict(final=final,result=json.loads(raw)))
    print(json.dumps(dict(final=final,result={k:v for k,v in json.loads(raw).items() if k!='additions'})),flush=True)
    return 0


if __name__=='__main__':raise SystemExit(main())
