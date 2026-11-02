"""Native object readback and bounded archives for the factor atlas consumer."""
import argparse
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
import getpass
import gzip
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import zipfile
from szse683_report_payload import normalized_factor

from cleanup_s3_retired_trials import client


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--kind',choices=('prices','evaluation'),required=True)
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--guard-pointer',type=Path,required=True)
    p.add_argument('--archive',type=Path,required=True)
    a=p.parse_args()
    account=getpass.getuser()
    if account not in ('wenjie','wangly') or account!=dict(prices='wenjie',evaluation='wangly')[a.kind]:
        raise ValueError('producer account differs')
    mount=Path('/home')/account/'hdd-store'
    expected=mount/'outputs/sirui/published/szse683-atlas-20261101'/dict(prices='prices',evaluation='evaluation')[a.kind]
    if a.root!=expected or a.archive.parent!=Path('/tmp') or not a.archive.name.startswith(account+'-szse683-'):
        raise ValueError('archive paths outside atlas scope')
    if a.archive.exists():raise ValueError('archive already exists')
    objects=client(account)
    def native(path,expected_sha=None):
        key=path.relative_to(mount).as_posix()
        with objects.request('GET','/'+account+'/'+key) as r:raw=r.read(25*1024**2+1)
        if len(raw)>25*1024**2 or expected_sha and sha(raw)!=expected_sha:
            raise ValueError('native object hash or size differs: '+key)
        return raw
    guard_path=Path(a.guard_pointer.read_text().strip())
    guard=json.loads(native(guard_path) if mount in guard_path.parents else guard_path.read_bytes())
    state=subprocess.run(['systemctl','--user','is-active',guard['scope_unit']],text=True,capture_output=True)
    if (guard['exit_code']!=0 or state.stdout.strip() not in ('inactive','unknown')
            or state.returncode not in (3,4) or guard['scope']['events_delta'].get('oom_kill',0)
            or guard['scope']['events_delta'].get('oom',0) or guard['resource_usage']['swap_peak_bytes']!=0):
        raise ValueError('guard exit/resources or scope cleanup not accepted')
    files=[];summaries={}
    if a.kind=='prices':
        manifest_raw=native(a.root/'labels.json');manifest=json.loads(manifest_raw)
        if not manifest['complete'] or len(manifest['dates'])!=683 or len(set(manifest['dates']))!=683:
            raise ValueError('full price calendar not complete')
        files=[('labels.json',sha(manifest_raw)),('identity.json',None)]
        files.extend((f'labels/{r["date"]}.parquet',r['sha256']) for r in manifest['days'])
        source_hash=sha(manifest_raw)
    else:
        proof_raw=native(a.root/'evaluation-result.json');proof=json.loads(proof_raw)
        if not proof['passed'] or proof['dates']!=683 or proof['columns']!=344 or proof['stock_days']!=1957362:
            raise ValueError('evaluation proof differs')
        expected_contexts={s+'-'+h for s in ('full','base','increment') for h in ('10m','lunch','close')}
        if {r['id'] for r in proof['datasets']}!=expected_contexts:raise ValueError('contexts incomplete')
        files=[('evaluation-result.json',sha(proof_raw)),('factor-overlap.json',None),('matrix-days.json',None),('evaluate-days.json',None)]
        for row in proof['datasets']:
            name=row['id']+'/summary.json.gz';raw=native(a.root/name,row['summary_sha256'])
            summary=json.loads(gzip.decompress(raw))
            if len(summary['factors'])!=344:raise ValueError('factor count differs')
            files.append((name,row['summary_sha256']))
            summaries[row['id']]=summary
        source_hash=sha(proof_raw)
    for name,_ in files:
        parsed=PurePosixPath(name)
        if parsed.is_absolute() or '..' in parsed.parts or '\\' in name:raise ValueError('unsafe archive member')
    if len({n for n,_ in files})!=len(files):raise ValueError('duplicate archive member')
    total=0;inventory=[];source_inventory=[];bundles=[]
    temporary=a.archive.with_suffix(a.archive.suffix+'.partial')
    with zipfile.ZipFile(temporary,'x',compression=zipfile.ZIP_STORED,allowZip64=True) as archive:
        for begin in range(0,len(files),32):
            with ThreadPoolExecutor(max_workers=8) as pool:
                for (name,expected_sha),raw in zip(files[begin:begin+32],pool.map(lambda item:native(a.root/item[0],item[1]),files[begin:begin+32])):
                    total+=len(raw)
                    if total>1024**3:raise ValueError('archive payload exceeds 1GiB')
                    archive.writestr(name,raw)
                    inventory.append(dict(path=name,sha256=sha(raw),bytes=len(raw)))
            print(json.dumps(dict(event='native_readback',files=len(inventory),total_files=len(files),bytes=total)),flush=True)
        if a.kind=='evaluation':
            with ProcessPoolExecutor(max_workers=16) as cpu, ThreadPoolExecutor(max_workers=8) as io:
                for horizon in ('10m','lunch','close'):
                    for begin in range(0,344,16):
                        pending=[]
                        for j in range(begin,min(begin+16,344)):
                            task=[]
                            for segment in ('full','base','increment'):
                                key=segment+'-'+horizon;summary=summaries[key];f=summary['factors'][j]
                                if f['path']!=f'factors/{j:03}.json.gz':raise ValueError('factor path differs from index')
                                name=key+'/'+f['path'];future=io.submit(native,a.root/name,f['sha256'])
                                task.append((segment,future,dict(dates=summary['dates'],periods=summary['periods']),name,f['sha256']))
                            pending.append((j,task))
                        jobs=[]
                        for j,task in pending:
                            inputs=[]
                            for segment,future,summary,name,digest in task:
                                raw=future.result();source_inventory.append(dict(path=name,sha256=digest,bytes=len(raw)))
                                inputs.append((segment,raw,summary))
                            jobs.append((j,cpu.submit(normalized_factor,inputs)))
                        for j,future in jobs:
                            raw=future.result();name=f'bundles/{horizon}/factors/{j:03}.json.gz'
                            total+=len(raw)
                            if total>1024**3:raise ValueError('normalized payload exceeds 1GiB')
                            archive.writestr(name,raw)
                            entry=dict(path=name,sha256=sha(raw),bytes=len(raw));inventory.append(entry);bundles.append(entry)
                        print(json.dumps(dict(event='normalized_factors',horizon=horizon,completed=min(begin+16,344),bytes=total)),flush=True)
            archive.writestr('EXPORT_FORMAT.json',canonical(dict(schema='szse683-atlas-normalized-export-v1',bundles=bundles)))
        acceptance=dict(schema='szse683-atlas-consumer-acceptance-v1',passed=True,kind=a.kind,
            native_objects_verified=len(files)+len(source_inventory),source_document_sha256=source_hash,guard_exit_code=guard['exit_code'],
            scope_absent=True,oom=False,swap_peak_bytes=0,guard_manifest=str(guard_path))
        raw=canonical(acceptance)
        key=(a.root/'consumer-acceptance.json').relative_to(mount).as_posix()
        with objects.request('PUT','/'+account+'/'+key,headers={'Content-Type':'application/json'},data=raw) as response:response.read()
        if native(a.root/'consumer-acceptance.json')!=raw:raise ValueError('acceptance native readback differs')
        archive.writestr('consumer-acceptance.json',raw)
        archive.writestr('ATLAS_TRANSFER.json',canonical(dict(files=inventory,source_files=source_inventory,acceptance_sha256=sha(raw))))
    temporary.replace(a.archive)
    receipt=dict(archive=str(a.archive),bytes=a.archive.stat().st_size,sha256=sha(a.archive.read_bytes()),kind=a.kind,passed=True)
    a.archive.with_suffix(a.archive.suffix+'.json').write_bytes(canonical(receipt))
    print(json.dumps(receipt),flush=True)


if __name__=='__main__':main()
