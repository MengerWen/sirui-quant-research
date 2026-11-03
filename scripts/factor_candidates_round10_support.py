"""Signed inputs and fail-closed admission for the approved round10 jobs."""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import run_factor_candidates_batch1a as base
from run_factor_candidates_round8 import source_manifest,read_part
from algobench.anchors.rqdata_fetch import _sha256_file
from algobench.durable_control import durable_json
from sirui_trading_window import BEIJING,seconds_until_allowed
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES

ROOT=Path('/home/wangly/hdd-store/outputs/sirui/factor-candidates')
R01=ROOT/'batch1c/fc-batch1c-20261102-r01'
RAW=ROOT/'batch1a/fc-batch1a-20261102-r01'
BAND=ROOT/'batch1c/fc-batch1c-ruleset06-20261102-r02'
ST='VAR-REGIME-RULESET-001-03'
BOARD='VAR-REGIME-RULESET-001-02'
LIMIT='VAR-REGIME-RULESET-001-06'


def identity(revision):
    if os.getuid()!=1007 or Path.home()!=Path('/home/wangly'):raise ValueError('wangly account required')
    actual=subprocess.check_output(['git','rev-parse','HEAD'],cwd=base.REPO,text=True).strip()
    if actual!=revision:raise ValueError('executing SHA differs')
    if seconds_until_allowed(datetime.now(BEIJING)):raise ValueError('protected trading window; no computation')


def scopes():
    rows=[]
    units=subprocess.check_output(['systemctl','--user','list-units','--type=scope','--state=running','--plain','--no-legend'],text=True)
    for line in units.splitlines():
        name=line.split()[0]
        if not name.startswith('guard-'):continue
        group=subprocess.check_output(['systemctl','--user','show',name,'-p','ControlGroup','--value'],text=True).strip()
        quota,period=(Path('/sys/fs/cgroup')/group.lstrip('/')/'cpu.max').read_text().split()
        if quota=='max':raise ValueError('unbounded peer scope: '+name)
        rows.append(dict(unit=name,group=group,cpu=float(quota)/float(period)))
    return rows


def preflight(root,revision,cpu):
    identity(revision)
    if not 1<=cpu<=16:raise ValueError('requested CPU must be between 1 and 16')
    peers=scopes()
    if sum(r['cpu'] for r in peers)+cpu>16:raise ValueError('account CPU admission failed: '+str(peers))
    from cleanup_s3_retired_trials import client
    account=client('wangly').account();quota=int(account['details']['quota']['quota'])
    other=32<<30;budget=464<<20;reserve=1<<30;peak=int(account['size'])+other+budget+reserve
    if peak>quota:raise ValueError('S3 capacity admission failed')
    output=subprocess.run(['quota','-w'],capture_output=True,text=True).stdout
    row=next(x.split() for x in output.splitlines() if '/dev/' in x)
    used,limit=int(row[1])*1024,int(row[3])*1024
    if limit-used<SYSTEM_FREE_RESERVE_BYTES+(64<<20):raise ValueError('personal system disk admission failed')
    receipt=Path(sys.prefix).parent/'COMPLETE.json'
    environment=json.loads(receipt.read_text())
    if not environment['complete'] or environment['lock_sha256']!=_sha256_file(base.REPO/'requirements/server-py314.lock'):raise ValueError('environment lock differs')
    proof=dict(status='passed',at=datetime.now(BEIJING).isoformat(),revision=revision,cpu=cpu,peers=peers,
        s3_current_bytes=account['size'],s3_quota_bytes=quota,projected_peak_bytes=peak,
        task_budget_bytes=budget,other_growth_envelope_bytes=other,other_growth_note='conservative 32GiB envelope; not a measured pending-write total',failure_reserve_bytes=reserve,
        system_used_bytes=used,system_quota_bytes=limit,environment_receipt=str(receipt),environment_lock_sha256=environment['lock_sha256'],python=sys.executable,
        scientific='signed r01/r02 and frozen preregister; approved review; focused tests recorded in Git',
        scale='3,928,502 stock-days; <=464MiB new output; stages sequential; <=12GiB expected residence',
        stability='existing bounded signed IO and per-stock vector path; actual full stage measured',
        recovery='new RUN_ID; immutable inputs; no accepted outputs overwritten; partial output cannot count complete',
        duration='each remaining business stage <30min; no repeated speed gate')
    root.mkdir(parents=True,exist_ok=True)
    if (root/'preflight.json').exists():raise ValueError('preflight receipt already exists; use a new attempt root')
    durable_json(root/'preflight.json',proof)
    return proof


def require_admission(root,revision,cpu):
    identity(revision);proof=json.loads((root/'preflight.json').read_text())
    age=(datetime.now(BEIJING)-datetime.fromisoformat(proof['at'])).total_seconds()
    if proof['status']!='passed' or proof['revision']!=revision or proof['cpu']!=cpu or not 0<=age<=900:raise ValueError('preflight is missing, stale, or mismatched')
    peers=scopes()
    if sum(r['cpu'] for r in peers)>16:raise ValueError('account CPU changed after preflight')
    own=Path('/proc/self/cgroup').read_text().strip().split(':')[-1]
    if not any(own==r['group'] and r['cpu']<=cpu for r in peers):raise ValueError('business command must be in its admitted guard scope')
    return dict(proof=proof,rechecked_scopes=peers,rechecked_at=datetime.now(BEIJING).isoformat())


def controls(*, preserve_missing_bands=False):
    import pandas as pd
    original=source_manifest(R01)
    acceptance=json.loads((base.REPO/'research/factor-candidates/reviews/2026-11-02-batch1c-ruleset06-acceptance.json').read_text())['acceptance']
    path=BAND/'values/manifest.json'
    expected=next(x['sha256'] for x in acceptance['native_manifest_readback'] if x['path']==str(path))
    if _sha256_file(path)!=expected:raise ValueError('signed corrected band manifest differs')
    band=json.loads(path.read_text());parts=[]
    for row in original['files']:
        counterpart=next(x for x in band['files'] if Path(x['path']).name==Path(row['path']).name)
        f=read_part(row,original['records'])[['date','code','market',BOARD,ST]]
        b=read_part(counterpart,band['records'])[['date','code',LIMIT]]
        parts.append(f.merge(b,on=['date','code'],how='left' if preserve_missing_bands else 'inner',validate='one_to_one'))
    return original,pd.concat(parts,ignore_index=True)


def references(original, *, daily_columns=()):
    import pandas as pd
    result=[]
    for root,expected,columns in [(RAW,original['source_manifest_sha256'],list(dict.fromkeys(['date','code','is_st','prev_close','limit_up','limit_down',*daily_columns]))),
                                  (R01,original['input_manifest_sha256'],['date','code','special_type'])]:
        path=root/'inputs/manifest.json'
        if _sha256_file(path)!=expected:raise ValueError('signed monthly manifest differs')
        m=json.loads(path.read_text());parts=[]
        for row in m['files']:
            if _sha256_file(row['path'])!=row['sha256']:raise ValueError('signed input month differs')
            parts.append(pd.read_parquet(row['path'],columns=columns))
        result.append(pd.concat(parts,ignore_index=True))
    return result[0].merge(result[1],on=['date','code'],how='left',validate='one_to_one')


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);p.add_argument('--revision',required=True);p.add_argument('--cpu',type=int,required=True);a=p.parse_args()
    print(json.dumps(preflight(a.root,a.revision,a.cpu)))
