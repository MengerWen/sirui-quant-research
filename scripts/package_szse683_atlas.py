"""Native object readback and bounded archives for the factor atlas consumer."""
import argparse
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
import getpass
import gzip
import hashlib
import json
import re
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
import zipfile
from szse683_report_payload import normalized_factor

from cleanup_s3_retired_trials import client


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def price_baseline(path, expected_sha):
    """Bind reusable label bytes to the previously signed transfer archive."""
    if sha(path.read_bytes())!=expected_sha:raise ValueError('baseline archive SHA differs')
    with tarfile.open(path,'r:gz') as archive:
        manifests=[m for m in archive.getmembers() if m.name=='ATLAS_TRANSFER.json']
        if len(manifests)!=1 or not manifests[0].isfile() or manifests[0].size>4*1024**2:
            raise ValueError('baseline transfer manifest differs')
        document=json.load(archive.extractfile(manifests[0]))
    if document['schema']!='atlas-price-transfer-v1':raise ValueError('baseline schema differs')
    rows=document['files'];names=[r['path'] for r in rows]
    if len(names)!=len(set(names)):raise ValueError('duplicate baseline path')
    labels={}
    for row in rows:
        name=row['path'];parsed=PurePosixPath(name)
        if parsed.is_absolute() or '..' in parsed.parts or '\\' in name:raise ValueError('unsafe baseline path')
        if name.startswith('labels/'):
            if len(parsed.parts)!=2 or parsed.suffix!='.parquet':raise ValueError('baseline label path differs')
            labels[name]=row['sha256']
        elif name not in ('labels.json','identity.json'):raise ValueError('unexpected baseline member')
    if not labels:raise ValueError('baseline has no labels')
    return labels


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--exchange',choices=('XSHE','XSHG'),default='XSHE')
    p.add_argument('--result-name')
    p.add_argument('--trial',action='store_true')
    p.add_argument('--kind',choices=('prices','evaluation'),required=True)
    p.add_argument('--root',type=Path,required=True)
    p.add_argument('--guard-pointer',type=Path,required=True)
    p.add_argument('--archive',type=Path,required=True)
    p.add_argument('--price-baseline',type=Path,help='已签收620日归档；只传未复用的标签，仍原生核验全683日')
    p.add_argument('--price-baseline-sha256')
    a=p.parse_args()
    if bool(a.price_baseline)!=bool(a.price_baseline_sha256) or a.price_baseline and a.kind!='prices':
        raise ValueError('price baseline arguments differ')
    baseline=price_baseline(a.price_baseline,a.price_baseline_sha256) if a.price_baseline else {}
    account=getpass.getuser()
    producer = 'wenjie' if a.exchange=='XSHG' else dict(prices='wenjie',evaluation='wangly')[a.kind]
    ncol = 340 if a.exchange=='XSHG' else 344
    stock_days = 1560216 if a.exchange=='XSHG' else 1957362
    result_name = a.result_name or 'szse683-atlas-20261101'
    if a.exchange=='XSHE' and result_name!='szse683-atlas-20261101':
        raise ValueError('深市打包保留既有结果根')
    if a.exchange=='XSHG' and (not a.result_name or not re.fullmatch(r'sse683-atlas-[a-zA-Z0-9-]+',result_name)):
        raise ValueError('沪市打包必须指定独立结果根')
    if a.trial and (a.exchange!='XSHG' or a.kind!='evaluation' or not a.root.resolve().is_relative_to('/tmp')):
        raise ValueError('试运行只允许独立/tmp沪市评价根')
    if account not in ('wenjie','wangly') or account!=producer:
        raise ValueError('producer account differs')
    mount=Path('/home')/account/'hdd-store'
    expected=mount/'outputs/sirui/published'/result_name/dict(prices='prices',evaluation='evaluation')[a.kind]
    market_prefix = 'sse683-' if a.exchange=='XSHG' else 'szse683-'
    if ((not a.trial and a.root!=expected) or a.archive.parent!=Path('/tmp')
            or not a.archive.name.startswith(account+'-'+market_prefix)):
        raise ValueError('archive paths outside atlas scope')
    if a.archive.exists():raise ValueError('archive already exists')
    objects=None if a.trial else client(account)
    def native(path,expected_sha=None):
        if a.trial:
            raw=path.read_bytes();key=str(path)
        else:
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
        if (not proof['passed'] or proof['columns']!=ncol
                or (a.trial and (not proof.get('trial') or proof['dates']!=10))
                or (not a.trial and (proof.get('trial') or proof['dates']!=683 or proof['stock_days']!=stock_days))):
            raise ValueError('evaluation proof differs')
        segments=('full','base') if a.trial else ('full','base','increment')
        expected_contexts={s+'-'+h for s in segments for h in ('10m','lunch','close')}
        if {r['id'] for r in proof['datasets']}!=expected_contexts:raise ValueError('contexts incomplete')
        files=[('evaluation-result.json',sha(proof_raw)),('factor-overlap.json',None),('matrix-days.json',None),('evaluate-days.json',None)]
        for row in proof['datasets']:
            name=row['id']+'/summary.json.gz';raw=native(a.root/name,row['summary_sha256'])
            summary=json.loads(gzip.decompress(raw))
            if len(summary['factors'])!=ncol:raise ValueError('factor count differs')
            files.append((name,row['summary_sha256']))
            summaries[row['id']]=summary
        source_hash=sha(proof_raw)
    for name,_ in files:
        parsed=PurePosixPath(name)
        if parsed.is_absolute() or '..' in parsed.parts or '\\' in name:raise ValueError('unsafe archive member')
    if len({n for n,_ in files})!=len(files):raise ValueError('duplicate archive member')
    payload_budget = 200*1024**2 if a.trial else 1024**3
    total=0;inventory=[];source_inventory=[];bundles=[];reused=[]
    temporary=a.archive.with_suffix(a.archive.suffix+'.partial')
    with zipfile.ZipFile(temporary,'x',compression=zipfile.ZIP_STORED,allowZip64=True) as archive:
        for begin in range(0,len(files),32):
            with ThreadPoolExecutor(max_workers=8) as pool:
                for (name,expected_sha),raw in zip(files[begin:begin+32],pool.map(lambda item:native(a.root/item[0],item[1]),files[begin:begin+32])):
                    if name in baseline:
                        if sha(raw)!=baseline[name]:raise ValueError('accepted baseline label bytes changed')
                        reused.append(name)
                    else:
                        total+=len(raw)
                        if total>payload_budget:raise ValueError('archive payload exceeds 1GiB')
                        archive.writestr(name,raw)
                    inventory.append(dict(path=name,sha256=sha(raw),bytes=len(raw)))
            print(json.dumps(dict(event='native_readback',files=len(inventory),total_files=len(files),bytes=total)),flush=True)
        if a.kind=='evaluation':
            with ProcessPoolExecutor(max_workers=4 if a.trial else 16) as cpu, ThreadPoolExecutor(max_workers=8) as io:
                for horizon in ('10m','lunch','close'):
                    for begin in range(0,ncol,16):
                        pending=[]
                        for j in range(begin,min(begin+16,ncol)):
                            task=[]
                            for segment in segments:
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
                            if total>payload_budget:raise ValueError('normalized payload exceeds 1GiB')
                            archive.writestr(name,raw)
                            entry=dict(path=name,sha256=sha(raw),bytes=len(raw));inventory.append(entry);bundles.append(entry)
                        print(json.dumps(dict(event='normalized_factors',horizon=horizon,completed=min(begin+16,ncol),bytes=total)),flush=True)
            archive.writestr('EXPORT_FORMAT.json',canonical(dict(schema='szse683-atlas-normalized-export-v1',bundles=bundles)))
        acceptance=dict(schema='szse683-atlas-consumer-acceptance-v1',passed=True,kind=a.kind,
            native_objects_verified=len(files)+len(source_inventory),source_document_sha256=source_hash,guard_exit_code=guard['exit_code'],
            scope_absent=True,oom=False,swap_peak_bytes=0,guard_manifest=str(guard_path))
        raw=canonical(acceptance)
        if a.trial:
            (a.root/'consumer-acceptance.json').write_bytes(raw)
        else:
            key=(a.root/'consumer-acceptance.json').relative_to(mount).as_posix()
            with objects.request('PUT','/'+account+'/'+key,headers={'Content-Type':'application/json'},data=raw) as response:response.read()
        if native(a.root/'consumer-acceptance.json')!=raw:raise ValueError('acceptance native readback differs')
        archive.writestr('consumer-acceptance.json',raw)
        if set(baseline)!=set(reused):raise ValueError('baseline is not a subset of final labels')
        archive.writestr('ATLAS_TRANSFER.json',canonical(dict(files=inventory,source_files=source_inventory,
            reused_files=reused,baseline_archive_sha256=a.price_baseline_sha256,acceptance_sha256=sha(raw))))
    temporary.replace(a.archive)
    receipt=dict(archive=str(a.archive),bytes=a.archive.stat().st_size,sha256=sha(a.archive.read_bytes()),kind=a.kind,passed=True)
    a.archive.with_suffix(a.archive.suffix+'.json').write_bytes(canonical(receipt))
    print(json.dumps(receipt),flush=True)


if __name__=='__main__':main()
