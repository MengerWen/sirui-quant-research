"""Guarded Wenjie pilot, admission and development scan, in that order."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import _bootstrap
from t0_stage0_contracts import (
    BUDGET, DAYS, PROBES, SIZE, aggregate, atlas, calendar_check, daily_summary, day_check, encode,
    guard_check, project, require, sha, st_coverage, validate_export, validate_science,
)
from t0_stage0_inputs import compare_szse, load_calendar, load_pools, prepare
from t0_stage0_storage import Partition, capacity, pack
from storage_lifecycle_cli import NativeS3

CHECKOUT = Path('/tmp/wenjie-t0fp-stage0')
BIN = CHECKOUT/'build-stage0'
COLLECTORS = {'snapshot':'collect_dual_snapshot_physics','sse':'collect_sse_intraday_workload'}
ARTIFACTS = (*COLLECTORS.values(),'doris_prepared_mysql','collect_szse_intraday_workload',
             'libszse_intraday_counts.so')


def write(path, obj):
    with path.open('xb') as out:
        out.write(encode(obj)+b'\n')


def read(path):
    return json.loads(path.read_bytes())


def scoped():
    cgroup = Path('/proc/self/cgroup').read_text().strip().split('::',1)[1]
    require(re.search(r'/guard-t0fp-stage0-[ab]-[a-zA-Z0-9]+\.scope$',cgroup), 'guard required')
    root = Path('/sys/fs/cgroup')/cgroup.lstrip('/')
    require((root/'memory.swap.max').read_text().strip()=='0'
            and int((root/'memory.swap.current').read_text())==0, 'nonzero swap')
    peak = int((root/'memory.peak').read_text())
    require(0 < peak < 20<<30, 'pilot memory exceeded')
    return dict(peak=peak,current=int((root/'memory.current').read_text()),
                swap_current=0, swap_max=0)


def identity(args):
    rev = subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    require(subprocess.check_output(['git','branch','--show-current'],text=True).strip() ==
            'wip/t0fp-stage0-wenjie','wrong branch')
    require(not subprocess.check_output(['git','status','--porcelain','--untracked-files=no']),
            'modified tracked source')
    return dict(revision=rev,binaries={name:sha((BIN/name).read_bytes()) for name in ARTIFACTS},
                reference_sha256=args.reference_sha256,supplement_sha256=args.supplement_sha256,
                protocol='t0-physics-v1',threads=16,query_workers=args.sql_slots)


def collect(family, day, payload, expected, prepared, sql_slots=2):
    import resource
    args = [BIN/COLLECTORS[family],'16']
    if prepared:
        args.append(BIN/'doris_prepared_mysql')
    env = dict(os.environ, SIRUI_STAGE0_SQL_WORKERS=str(sql_slots))
    measure = time.monotonic()
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    result = json.loads(subprocess.check_output(args,input=payload,env=env))
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    native_s = time.monotonic()-measure
    cpu_s = after.ru_utime+after.ru_stime-usage.ru_utime-usage.ru_stime
    science = result['science']
    validate_science(science,family,day,expected)
    metrics = result['telemetry']
    require(all(m['max_rows']<=1_000_000 and m['max_bytes']<=64<<20 for m in metrics),'page limits')
    rows = sum(m['retained'] for m in metrics)
    require(rows>0, 'empty scan')
    return science, dict(wall_s=time.monotonic()-measure,rows=rows,telemetry=metrics,
                         native_s=native_s,cpu_s=cpu_s,native_effective_cores=cpu_s/native_s,
                         binary_sha256=sha(encode(science)))


def day_run(day, pools, ident, part, refs, work, pilot, previous=None):
    values = dict(date=day_check(day),identity=part.identity)
    report = dict(day=day)
    for family in BUDGET:
        start = time.monotonic()
        request, expected, counts = prepare(day,family,pools[day])
        payload_sha = sha(request)
        science, metric = collect(family,day,request,expected,True,ident['query_workers'])
        values[family] = science
        values[family+'_input_sha256'] = payload_sha
        metric['wall_s'] = time.monotonic()-start
        metric['bytes'] = len(pack(encode(science)))
        if pilot:
            text, diagnostic = collect(family,day,request,expected,False,ident['query_workers'])
            require(science==text,'transport differs')
            metric['text_sha256'] = diagnostic['binary_sha256']
            metric['text_wall_s'] = diagnostic['wall_s']
            if family=='snapshot':
                report['pair'] = compare_szse(day,counts,BIN,refs[day],ident['revision'],work)
        report[family] = metric
    start = time.monotonic()
    body = encode(values)
    blob = pack(body)
    if previous is not None:
        require(previous==values,'pilot repeat differs from signed object')
        require(part.read(day)==previous, 'repeat readback differs')
    else:
        part.commit(day,body,blob)
    publication = time.monotonic()-start
    # Charge the complete shared commit to each family, a conservative upper estimate.
    for family in BUDGET:
        report[family]['wall_s'] += publication
    report.update(publication_s=publication,packed_bytes=len(blob),memory=scoped())
    return values, report


def check_pilot(path, ident, refs):
    evidence = read(path/'worker.json')
    guard = read(path/'guard.json')
    require(evidence['execution']==ident and evidence['phase']=='a' and
            guard['repo_root']==str(CHECKOUT) and guard['name']=='t0fp-stage0-a'
            and str(path) in guard['argv'], 'wrong pilot')
    resources = guard_check(guard,ident['revision'])
    for row in evidence['new']:
        pair = row['pair']
        ref = refs[row['day']]
        require(pair=={k:ref[k] for k in ('date','science_sha256','curve')}, 'pilot pair differs')
        require(row['memory']['swap_current']==row['memory']['swap_max']==0,'pilot swap')
    speed = project(evidence['new'],evidence['setup_s'])
    return dict(resources=resources,speed=speed,identity=evidence['identity'],
                pilot_sha256=sha((path/'worker.json').read_bytes()))


def load_refs(args):
    raw = args.references.read_bytes()
    require(sha(raw)==args.reference_sha256,'wrong reference file')
    refs = json.loads(raw)
    require(set(refs)==set(PROBES) and all(set(r)=={'date','curve','science_sha256'} for r in refs.values()),
            'expected three aggregate-only references')
    return refs


def _worker_body(args, ident):
    start = time.monotonic()
    work = args.work
    refs = load_refs(args)
    pilot = args.phase=='a'
    if not pilot:
        gate = check_pilot(args.pilot,ident,refs)
        require(gate['speed']['passed'],'do not launch beyond the speed gate')
    store = NativeS3('wenjie')
    before = capacity(store)
    days = calendar_check(load_calendar(store))
    todo = list(PROBES) if pilot else list(PROBES)+[day for day in days if day not in PROBES]
    pools = load_pools(store, todo, args.supplement, args.supplement_sha256)
    key = sha(encode(dict(execution=ident,calendar=days)))
    if not pilot:
        require(key==gate['identity'],'pilot identity differs')
    part = Partition(store,key,days)
    part.inspect()
    setup = time.monotonic()-start
    new, reused = [], []
    groups = {family:{} for family in BUDGET}
    daily = {}
    for day in todo:
        began = time.monotonic()
        data = part.read(day)
        if data is None or pilot:
            require(pilot or day not in PROBES, 'pilot object lost')
            data, result = day_run(day,pools,ident,part,refs,work,pilot,data)
            new.append(result)
            write(work/(day+'.json'),result)
        else:
            reused.append(day)
        for family in BUDGET:
            if day in reused and day in PROBES:
                matching = next(r for r in read(args.pilot/'worker.json')['new'] if r['day']==day)
                require(sha(encode(data[family]))==matching[family]['binary_sha256'],'pilot object differs')
            if day in reused:
                current, expected, _ = prepare(day,family,pools[day])
                require(sha(current)==data[family+'_input_sha256'], 'restored L1 or component identity')
                validate_science(data[family],family,day,expected)
            aggregate(groups[family],data[family])
        daily[day] = {f:daily_summary(f,data[f]) for f in BUDGET}
        print(json.dumps(dict(day=day,accepted=len(part.accepted),elapsed_s=time.monotonic()-began,
                              reused=day in reused,bytes=part.size(),memory=scoped())),flush=True)
        if not pilot and len(new) >= 3:
            for family, limit in BUDGET.items():
                projected = setup + sum(r[family]['wall_s'] for r in new)*DAYS/len(new)
                require(projected<=limit, 'actual throughput outside pilot budget')
            require(part.size()*DAYS/len(part.accepted)+2_000_000 < SIZE, 'capacity projection failed')
        if len(part.accepted)%25==0:
            capacity(store)
    summary = dict(phase=args.phase,identity=key,execution=ident,setup_s=setup,new=new,reused=reused,
                   before=before,after=capacity(store),days=sorted(part.accepted))
    if not pilot:
        require(sorted(part.accepted)==days,'development date coverage')
        write(work/'st_coverage.json',st_coverage(daily))
        summary['gate'] = gate
        summary['ledger'] = part.seal(work,ident['revision'])
        for family in BUDGET:
            for name, obj in atlas(family,groups[family],data[family]['latency_upper_ns']).items():
                write(work/(name+'.json'),obj)
        write(work/'daily_coverage.json',daily)
        summary['after'] = capacity(store)
    write(work/'worker.json',summary)


def worker(args, ident):
    from snapshot.account_sql import account_sql_limit, configure_account_sql
    scoped()
    require(account_sql_limit()==2,'SQL slots differ before worker')
    try:
        if args.sql_slots != 2:
            configure_account_sql(args.sql_slots)
            require(account_sql_limit()==args.sql_slots,'failed setting SQL slots')
        _worker_body(args, ident)
    finally:
        if account_sql_limit() != 2:
            configure_account_sql(2)
        require(account_sql_limit()==2,'SQL slots differ after worker')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('phase',choices=('a','b'))
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--pilot',type=Path)
    parser.add_argument('--references',type=Path,required=True)
    parser.add_argument('--reference-sha256',required=True)
    parser.add_argument('--supplement',required=True)
    parser.add_argument('--supplement-sha256',required=True)
    parser.add_argument('--sql-slots',type=int,choices=(2,4,6,8),default=2)
    parser.add_argument('--worker',action='store_true')
    args = parser.parse_args()
    require(sys.platform=='linux','requires the Wenjie Linux checkout')
    from snapshot.account_sql import account_sql_limit
    require(os.getuid()==1005 and Path.home()==Path('/home/wenjie') and Path.cwd()==CHECKOUT
            and Path(__file__).resolve().parents[1]==CHECKOUT and account_sql_limit()==2,'wrong host or slots')
    for path in (args.work,args.pilot):
        if path:
            require(path.is_absolute() and path.resolve().parent==CHECKOUT and
                    re.fullmatch(r'run-[a-z0-9-]+',path.name),'invalid run path')
    require((args.phase=='b')==(args.pilot is not None),'pilot evidence required for b only')
    ident = identity(args)
    if args.worker:
        worker(args,ident)
        return
    refs = load_refs(args)
    if args.phase=='b':
        require(check_pilot(args.pilot,ident,refs)['speed']['passed'],'pilot failed')
    args.work.mkdir(exist_ok=False,mode=0o700)
    manifest = args.work/'guard.json'
    command = [sys.executable,'scripts/run_guarded.py','--repo-root',CHECKOUT,
               '--name','t0fp-stage0-'+args.phase,'--lock-name','heavy_task','--trading-window','freeze',
               '--cpu-quota','1600%','--memory-max','100G','--memory-swap-max','0','--manifest-out',manifest,
               '--log',args.work/'worker.log','--',sys.executable,'-B','scripts/run_t0_stage0.py',*sys.argv[1:],
               '--worker']
    try:
        subprocess.run(command,check=True)
    finally:
        require(account_sql_limit()==2,'account SQL configuration changed')
    guard = read(manifest)
    audit = guard_check(guard,ident['revision'])
    receipt = read(args.work/'worker.json')
    export = args.work/'export'
    export.mkdir()
    write(export/'resources.json',dict(audit=audit,sql_slots=args.sql_slots,restored_sql_slots=account_sql_limit(),
                                       capacity=receipt['after'],execution=ident,phase=args.phase))
    write(export/'guard.json',{k:guard[k] for k in ('name','git_revision','scope_unit','mode','lock_name',
        'memory_max','memory_swap_max','scope_memory_peak_bytes','peak_source','cpu_quota','exit_code',
        'killed_by_guard','scope_empty_after_cleanup','resource_usage','scope')})
    write(export/'timings.json',dict(days=receipt['days'],reused=receipt['reused'],setup_s=receipt['setup_s'],
                                     new=receipt['new']))
    if args.phase=='a':
        admission = check_pilot(args.work,ident,refs)
        write(export/'speed.json',admission)
        write(export/'pairs.json',[r['pair'] for r in receipt['new']])
    else:
        for name in ('daily_coverage','st_coverage','clock','book','events','survival'):
            write(export/(name+'.json'),read(args.work/(name+'.json')))
        write(export/'ledger.json',receipt['ledger'])
        write(export/'speed.json',receipt['gate'])
        write(export/'pairs.json',[r['pair'] for r in read(args.pilot/'worker.json')['new']])
    entries = sorted(export.iterdir())
    for path in entries:
        validate_export(read(path))
    require(sum(path.stat().st_size for path in entries)<50_000_000,'summary size')
    with (export/'SHA256SUMS.txt').open('x',encoding='ascii') as dest:
        for path in entries:
            dest.write(f'{sha(path.read_bytes())}  {path.name}\n')
    subprocess.run(['sha256sum','--check','SHA256SUMS.txt'],cwd=export,check=True)
    if args.phase=='a':
        require(admission['speed']['passed'],'pilot gate failed; inspect telemetry before scaling')


if __name__=='__main__':
    main()
