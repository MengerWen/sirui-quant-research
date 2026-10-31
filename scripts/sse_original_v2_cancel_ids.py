"""Complete the two all-channel order-number audits with cancel identities."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import time
import pandas as pd
from pathlib import Path as _Path
import runpy as _runpy
_runpy.run_path(str(_Path(__file__).resolve().with_name("_bootstrap.py")))
from algobench.audits.server_inputs import collect, load_raw, sha, write
from sirui_trading_window import active_monotonic
from sse_original_v2_inputs import ROOT,ResearchBudget,save_payload
from algobench.sse_order_id_audit import first_appearances,collision_summary,audit_scope,gap_summary

WORK=Path('/tmp/wenjie-sse-original-v2-20261013/cancel-ids')
FIELDS=('seq','channel_no','code','data_time','order_id')


def verified_first_stage(source,item,cache,restore):
    """Read the registered bytes through a verified cache or object service."""
    from algobench.formal_artifact_retirement import require_historical_artifact
    require_historical_artifact(source)
    source,cache,restore=Path(source),Path(cache),Path(restore)
    for candidate,method in ((cache,'verified_task_cache'),(source,'verified_persistent_file')):
        try:
            if candidate.stat().st_size==item['bytes'] and sha(candidate)==item['sha256']:
                return candidate,method
        except (FileNotFoundError,PermissionError):pass
    relative=source.relative_to('/home/wenjie/hdd-store')
    restore.parent.mkdir(parents=True,exist_ok=True)
    temporary=restore.with_suffix(restore.suffix+'.partial')
    with temporary.open('wb') as stream:
        subprocess.run(['mc','cat','quota/wenjie/'+relative.as_posix()],stdout=stream,
                       stderr=subprocess.PIPE,check=True,timeout=120)
    if temporary.stat().st_size!=item['bytes'] or sha(temporary)!=item['sha256']:
        raise ValueError('restored first-stage evidence checksum differs')
    temporary.replace(restore)
    return restore,'verified_object_restore'


def complete_cancel_ids(root=ROOT,work=WORK):
    if os.name!='posix' or os.environ.get('USER')!='wenjie':raise RuntimeError('order identity research requires wenjie')
    root,work=Path(root),Path(work);work.mkdir(parents=True,exist_ok=True)
    budget=ResearchBudget(root);budget.market='XSHG';budget.install('sse-original-v2-cancel-identities')
    receipt=dict(schema='all-channel-original-order-ids-with-cancel-v2',days=[])
    registry={f['path']:f for f in json.loads((root/'storage.json').read_text())['files']}
    for day in ('2024-01-02','2026-06-30'):
        started=active_monotonic();out=work/day;out.mkdir(parents=True,exist_ok=True)
        source=root/'order-ids'/day/'first-appearance.parquet'
        if str(source) not in registry:raise ValueError('first-stage zero-query evidence is not registered')
        local_source,source_method=verified_first_stage(source,registry[str(source)],
            work.parent/'order-ids'/day/'first-appearance.parquet',out/'first-stage-restored.parquet')
        baseline=pd.read_parquet(local_source)
        narrow=out/'raw';collect(day,narrow,{'cancel':FIELDS},tables=('cancel',),all_codes=True,bounds=(400000,999999))
        manifest=json.loads((narrow/'cancel-complete.json').read_text());pages=[]
        for page,item in enumerate(manifest['files']):
            pages.append(dict(save_payload(item['path'],root/'cancel-ids'/'raw'/day/f'cancel-{page:04}.parquet',root),
                              code_range=item['code_range'],rows=item['rows'],metrics=item['metrics']))
        cancel=load_raw(narrow,'cancel',columns=FIELDS)
        combined=first_appearances({'order':baseline,'cancel':cancel})
        del cancel
        scopes={};payloads=[]
        for label,scope in (('channel',('channel_no',)),('security',('code',)),('channel_security',('channel_no','code'))):
            summary,gaps=audit_scope(combined,scope)
            scopes[label]=dict(groups=len(summary),monotone_groups=int(summary.monotone_by_first_bizindex.sum()),
                arrival_reversals=int(summary.arrival_reversals.sum()),repeated_numbers=int(summary.repeated_numbers.sum()),**gap_summary(gaps))
            local=out/f'{label}-summary.json';summary.to_json(local,orient='records',indent=2)
            payloads.append(save_payload(local,root/'cancel-ids'/day/local.name,root))
            if label=='channel' and len(gaps):
                local=out/'channel-gaps.parquet';gaps.to_parquet(local,index=False,compression='zstd')
                payloads.append(save_payload(local,root/'cancel-ids'/day/local.name,root))
            del summary,gaps
        record=dict(date=day,original_first_stage_identities=len(baseline),cancel_completed_identities=len(combined),
                    first_stage_source_sha256=registry[str(source)]['sha256'],first_stage_read_method=source_method,
                    identities_newly_seen_in_cancel=len(combined)-len(baseline),collisions=collision_summary(combined),
                    scopes=scopes,cancel_pages=pages,private_payloads=payloads,seconds=active_monotonic()-started,
                    scope_range=['400000','999999'],interpretation='all retained A/T references plus C identities; numeric gaps alone do not prove unpublished orders')
        receipt['days'].append(record);write(work/'summary.json',receipt)
        local=out/'summary.json';write(local,record);save_payload(local,root/'cancel-ids'/day/local.name,root)
        print(json.dumps({k:record[k] for k in ('date','original_first_stage_identities','cancel_completed_identities','identities_newly_seen_in_cancel','seconds')}),flush=True)
        del baseline,combined
    return receipt


if __name__=='__main__':complete_cancel_ids()
