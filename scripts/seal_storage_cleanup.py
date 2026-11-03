"""核对本次全部新增、删除和保留证据，封存账户净变化。"""
from concurrent.futures import ThreadPoolExecutor
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import zipfile
import shutil
import stat

from cleanup_inactive_storage_hot import TASK
from retire_large_s3_artifacts import BoundedReads,client,put,raw_json,checked_references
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


def release_control(objects,account,base,hot):
    """回读并实际还原封存证据后，释放不再参与正常读取的重复控制展开。"""
    seal=json.loads((base/'seal-result.json').read_bytes());ref=seal['final']
    if objects.head(ref['identity']['key'])!=ref['identity'] or objects.hash(ref['identity'])!=ref['sha256']:
        raise ValueError('immutable final receipt differs')
    ref=seal['result']['evidence']
    if objects.head(ref['identity']['key'])!=ref['identity']:
        raise ValueError('control archive identity differs')
    with objects.request('GET','/'+account+'/'+ref['identity']['key']) as stream:raw=stream.read(64*1024**2+1)
    if len(raw)!=ref['identity']['bytes'] or sha(raw)!=ref['sha256']:raise ValueError('control archive SHA differs')
    if hot.exists():raise ValueError('control restore destination already exists')
    hot.mkdir(parents=True);rows=[];total=0
    with zipfile.ZipFile(io.BytesIO(raw)) as package:
        rows=json.loads(package.read('CONTENTS.json'))
        names=[r['path'] for r in rows]
        if len(names)!=len(set(names)) or set(package.namelist())!=set(names)|{'CONTENTS.json'}:
            raise ValueError('control archive member inventory differs')
        for row in rows:
            name=row['path']
            if name.startswith('/') or '\\' in name or ':' in name or any(p in ('','.','..') for p in name.split('/')):
                raise ValueError('control archive member escapes restore root')
            total+=row['bytes']
            if total>256*1024**2:raise ValueError('control restore exceeds its budget')
            target=hot/name;target.parent.mkdir(parents=True,exist_ok=True)
            with package.open(name) as source,target.open('xb') as output:shutil.copyfileobj(source,output,1024**2)
            with target.open('rb') as source:actual=hashlib.file_digest(source,'sha256').hexdigest()
            if target.stat().st_size!=row['bytes'] or actual!=row['sha256']:
                raise ValueError('actual restored control SHA differs')
    prefixes=('logs/prepared/','logs/pending/','logs/removed/','hot/')
    checked_references([str(base/p) for p in prefixes],account=account)
    removed=[];kept=[]
    for row in rows:
        if not row['path'].startswith(prefixes):continue
        path=base/row['path']
        if not path.exists():continue
        for parent in (path,*path.parents):
            if parent.is_symlink():raise ValueError('linked control file')
            if parent==base:break
        info=path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_nlink!=1
                or info.st_dev!=base.stat().st_dev):raise ValueError('control owner, device or type differs')
        with path.open('rb') as source:actual=hashlib.file_digest(source,'sha256').hexdigest()
        if actual!=row['sha256']:
            kept.append(row['path']);continue
        after=path.lstat()
        if any(getattr(after,k)!=getattr(info,k) for k in ('st_size','st_mtime_ns','st_ino','st_dev','st_mode','st_nlink')):
            raise ValueError('control file changed during final verification')
        path.unlink();removed.append(dict(path=row['path'],bytes=info.st_size,allocated_bytes=getattr(info,'st_blocks',0)*512))
        if path.exists():raise ValueError('released control file still exists')
    shutil.rmtree(hot)
    result=dict(account=account,actual_archive_restore_verified=True,removed_files=len(removed),
        logical_bytes=sum(r['bytes'] for r in removed),allocated_bytes=sum(r['allocated_bytes'] for r in removed),
        retained_changed_files=kept,authoritative_reader_registry_preserved=True,final_s3_receipt=seal['final'])
    durable_json(base/'control-closeout.json',result)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--account',choices=['wenjie','wangly'],required=True)
    p.add_argument('--phase',choices=['seal','release-control'],default='seal')
    args=p.parse_args();account=args.account;base=Path.home()/'.local/state/sirui'/TASK
    if Path.home()!=Path('/home')/account or os.getuid()!=({'wenjie':1005,'wangly':1007}[account]):raise ValueError('wrong account')
    os.environ['SIRUI_CLEANUP_ADDITIONS']=str(base/'additions.jsonl')
    objects=BoundedReads(client(account));hot=json.loads((base/'hot-apply.json').read_bytes())
    if args.phase=='release-control':
        result=release_control(objects,account,base,Path('/tmp')/(account+'-'+TASK)/'control-restore')
        print(json.dumps(result),flush=True);return 0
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
