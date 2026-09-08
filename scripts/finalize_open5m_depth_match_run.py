#!/usr/bin/env python3
"""Seal results only after launcher and guarded scopes have exited."""
import argparse
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'因子/algobench/src'))
from algobench.depth_match_run import atomic_json,read_json,file_hash,exact_checkout,utc_now
from validate_open5m_depth_match_run import validate


def compare_panels(previous,current):
    import numpy as np
    import pandas as pd
    from algobench.depth_match_registry import depth_match_columns
    previous,current=Path(previous),Path(current)
    configs=[read_json(r/'config.json') for r in (previous,current)]
    if {k:v for k,v in configs[0].items() if k!='runtime'}!={k:v for k,v in configs[1].items() if k!='runtime'}:
        raise ValueError('comparison research configuration differs')
    if any(c['runtime']['memory_max']!='100G' for c in configs):
        raise ValueError('comparison memory contract differs')
    left=read_json(previous/'panel/run_manifest.json');right=read_json(current/'panel/run_manifest.json')
    if left['dates']!=right['dates']:raise ValueError('comparison dates differ')
    maximum=0.;hashes={};passed=True;counts_exact=True;ties_exact=True
    for day in left['dates']:
        roots=[r/'panel/days'/day for r in (previous,current)]
        identities=[read_json(r/'manifest.json')['identity'] for r in roots]
        for key in ('codes','input_hash','registry_hash'):
            if identities[0][key]!=identities[1][key]:raise ValueError(f'comparison input contract differs: {key}')
        for name in ('factors.parquet','diagnostics.parquet'):
            a,b=[pd.read_parquet(r/name).sort_values(['date','code']).reset_index(drop=True) for r in roots]
            if set(a.columns)!=set(b.columns) or not a[['date','code']].equals(b[['date','code']]):raise ValueError('comparison keys or columns differ')
            for c in a.columns:
                if c in ('date','code'):continue
                x=a[c].to_numpy(float);y=b[c].to_numpy(float)
                mask=np.isfinite(x)&np.isfinite(y)
                if mask.any():maximum=max(maximum,float(np.max(np.abs(x[mask]-y[mask]))))
                passed &= bool(np.array_equal(np.isnan(x),np.isnan(y)) and np.allclose(x,y,rtol=1e-12,atol=1e-14,equal_nan=True))
                if name=='diagnostics.parquet' and ('__observable' in c and not c.endswith('_rate') or '__unknown' in c or '__reason__' in c or c in ('N','buy_orders','sell_orders')):
                    counts_exact &= bool(np.array_equal(x,y,equal_nan=True))
                if c in depth_match_columns():
                    ties_exact &= bool(np.array_equal(pd.Series(x).rank().to_numpy(),pd.Series(y).rank().to_numpy(),equal_nan=True))
            for r in roots:hashes[str(r/name)]=file_hash(r/name)
    return dict(passed=passed and counts_exact and ties_exact,max_absolute_difference=maximum,
        counts_exact=counts_exact,ties_exact=ties_exact,rtol=1e-12,atol=1e-14,input_file_hashes=hashes,
        runtime_before=configs[0]['runtime'],runtime_after=configs[1]['runtime'])


def load_guard(pointer):
    text=Path(pointer).read_text(encoding='utf-8').strip()
    path=Path(pointer) if text.startswith('{') else Path(text)
    guard=read_json(path)
    if not guard.get('end_ts') or guard.get('exit_code') is None:
        raise ValueError('guard is not finalized')
    return guard,path


def guard_correct(guard):
    return (guard.get('mode')=='systemd' and guard.get('exit_code')==0
        and guard.get('memory_max')=='100G' and not guard.get('guard_error')
        and not guard.get('killed_by_guard') and guard.get('scope_empty_after_cleanup') is not False
        and not guard.get('watchdog',{}).get('triggered')
        and all(guard.get('scope',{}).get('events_delta',{}).get(k,0)==0 for k in ('oom','oom_kill','high','max')))


def seal(root,result):
    root=Path(root)
    if (root/'RUN_SEAL.json').exists(): raise FileExistsError('sealed run is immutable')
    atomic_json(root/'DM_RESULT.json',result)
    entries={}
    for path in sorted(root.rglob('*')):
        if path.is_symlink(): raise ValueError('symlink cannot be sealed')
        if path.is_file() and path.relative_to(root).as_posix() not in ('evidence/SHA256SUMS','RUN_SEAL.json'):
            entries[path.relative_to(root).as_posix()]=file_hash(path)
    sums=root/'evidence/SHA256SUMS';sums.parent.mkdir(exist_ok=True)
    sums.write_text(''.join(f'{h}  {name}\n' for name,h in entries.items()),encoding='utf-8',newline='\n')
    if any(file_hash(root/name)!=h for name,h in entries.items()): raise ValueError('evidence changed during sealing')
    atomic_json(root/'RUN_SEAL.json',dict(sealed_at=utc_now(),result_hash=file_hash(root/'DM_RESULT.json'),
        inventory_hash=file_hash(sums),file_count=len(entries),status=result['status']))


def finalize(args):
    root=args.run_root
    if (root/'RUN_SEAL.json').exists(): raise FileExistsError('sealed run')
    exact_checkout(args.expected_revision)
    import psutil
    pid=int((root/'launcher.pid').read_text().strip())
    if psutil.pid_exists(pid) and psutil.Process(pid).status()!=psutil.STATUS_ZOMBIE:
        raise ValueError('launcher is still alive')
    guards={};checks={};evidence={}
    names=['guard_manifest.json'] if (root/'guard_manifest.json').exists() else [f'{s}_guard_manifest.json' for s in ('panel','labels','evaluation','report')]
    for name in names:
        guard,path=load_guard(root/name)
        unit=guard.get('scope_unit')
        if unit:
            state=subprocess.run(['systemctl','--user','show',unit,'--property=ActiveState','--value'],capture_output=True,text=True)
            if state.stdout.strip() not in ('inactive','failed','') or (state.returncode!=0 and 'not found' not in state.stderr.lower() and 'could not be found' not in state.stderr.lower()):
                raise ValueError('guard scope is active')
        else:
            raise ValueError('guard scope identity is missing')
        if guard.get('git_revision')!=args.expected_revision: raise ValueError('guard revision differs')
        guards[name]=guard;checks[name]=guard_correct(guard)
        evidence[name]=dict(source=str(path),sha256=file_hash(path))
    atomic_json(root/'guard_finalized.json',dict(guards=guards,source_evidence=evidence))
    error=None
    try: validation=validate(root,args.expected_revision)
    except Exception as exc:
        validation={'status':'failed'};error=f'{type(exc).__name__}: {exc}'
    gate=read_json(root/'PERFORMANCE_GATE.json') if (root/'PERFORMANCE_GATE.json').exists() else None
    business=validation['status']=='complete'
    correct=business and all(checks.values())
    status=(gate['status'] if gate else 'accepted') if correct else ('correctness_failed' if business else 'business_failed')
    contract=read_json(root/'launcher_contract.json')
    hot=Path(contract['HOT_ROOT'])
    orphan=[dict(path=str(p),bytes=p.stat().st_size) for p in hot.rglob('*') if p.is_file()]
    atomic_json(root/'orphan_inventory.json',dict(scratch_root=str(hot),files=orphan,deleted=False))
    cache_files={str(p.relative_to(hot)):file_hash(p) for p in (hot/'numba').rglob('*') if p.is_file()}
    atomic_json(root/'cache_artifact_hashes.json',cache_files)
    launcher_exit=int((root/'launcher_exit_code.txt').read_text().strip())
    if launcher_exit!=0:
        correct=False;status='business_failed'
    if (hot/'progress/heartbeat.json').exists():
        atomic_json(root/'progress_final.json',dict(terminal_status=status,observed_progress=read_json(hot/'progress/heartbeat.json')))
    if contract.get('PREVIOUS_RUN'):
        previous=Path(contract['PREVIOUS_RUN'])
        if previous.resolve().parent!=root.resolve().parent:raise ValueError('comparison source outside project runs')
        old=read_json(previous/'PERFORMANCE_GATE.json')
        rounds=[old,gate]
        if (previous/'PERFORMANCE_COMPARISON.json').exists():
            rounds=read_json(previous/'PERFORMANCE_COMPARISON.json')['rounds']+[gate]
        comparison=None
        if old['business_complete'] and old['correctness_passed'] and business:
            comparison=compare_panels(previous,root)
            if not comparison['passed']:
                correct=False;status='correctness_failed'
        atomic_json(root/'PERFORMANCE_COMPARISON.json',dict(rounds=rounds,comparison='across revisions',
            same_config=old['config_hash']==gate['config_hash'],same_resources=old['resource_hash']==gate['resource_hash'],
            timing_baseline_eligible=[r['business_complete'] and r['correctness_passed'] for r in rounds],
            numerical_comparison=comparison,source_result_hash=file_hash(previous/'DM_RESULT.json')))
    result=dict(schema_version='depth-match-result-v1',revision=args.expected_revision,status=status,
        business_complete=business,correctness_passed=correct,performance_passed=gate['performance_passed'] if gate else None,
        approval_status='awaiting_human_approval' if gate and correct and gate['performance_passed'] else 'not_eligible' if gate else 'approved',
        validation_error=error,guard_checks=checks,gate=gate,resource_usage={k:g['resource_usage'] for k,g in guards.items()},
        launcher_exited=True,launcher_exit_code=launcher_exit,checkout_clean=True,checked_at=utc_now(),paths=contract,cross_account_sync='not_requested')
    seal(root,result)
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run-root',type=Path,required=True)
    p.add_argument('--expected-revision',required=True)
    print(finalize(p.parse_args()))
