"""Guarded Wenjie pilot, admission and development scan, in that order."""
from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

import _bootstrap
from t0_stage0_contracts import (
    BIT_IDENTITY_PROOF_SCHEMA, BUDGET, COMPATIBLE_BASE_IDENTITY, COMPATIBLE_BASE_REVISION,
    DAYS, MAX_STOCK_ROWS_LIMIT, PREFIX, PROBES, SIZE, aggregate, atlas, calendar_check, columns,
    daily_summary, day_check, encode, guard_check, project, require, science_execution,
    science_identity, sha, st_coverage, validate_bit_identity_proof, validate_export, validate_science,
)
from t0_stage0_inputs import compare_szse, load_calendar, load_pools, preload_l1, prepare
from t0_stage0_storage import Partition, ResilientS3, capacity, pack, unpack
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


class ReadOnlyS3:
    """Forbid any S3 write or delete while proving 3-day bit identity."""

    def __init__(self, store):
        self._store = store

    def create(self, *args, **kwargs):
        raise RuntimeError('S3 write forbidden during bit-identity proof')

    def delete_objects(self, *args, **kwargs):
        raise RuntimeError('S3 delete forbidden during bit-identity proof')

    def __getattr__(self, name):
        return getattr(self._store, name)


def book_cost_monotone(snapshot_science):
    names = columns('snapshot')
    for group in snapshot_science['groups'].values():
        values = group['sums']
        for offset in range(0, len(values), len(names)):
            row = dict(zip(names, values[offset:offset+len(names)], strict=True))
            for side in ('buy', 'sell'):
                costs = [row[f'{side}.matched_cost.{i}'] for i in range(5)]
                if costs != sorted(costs):
                    return False
    return True


def scoped():
    cgroup = Path('/proc/self/cgroup').read_text().strip().split('::',1)[1]
    require(re.search(r'/guard-t0fp-stage0-(?:a|b|prove)-[a-zA-Z0-9]+\.scope$',cgroup), 'guard required')
    root = Path('/sys/fs/cgroup')/cgroup.lstrip('/')
    require((root/'memory.swap.max').read_text().strip()=='0'
            and int((root/'memory.swap.current').read_text())==0, 'nonzero swap')
    peak = int((root/'memory.peak').read_text())
    require(0 < peak < 20<<30, 'pilot memory exceeded')
    return dict(peak=peak,current=int((root/'memory.current').read_text()),
                swap_current=0, swap_max=0)


def lane_threads(day_lanes):
    return {1: 16, 2: 8, 3: 6}[day_lanes]


def identity(args):
    rev = subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    require(subprocess.check_output(['git','branch','--show-current'],text=True).strip() ==
            'wip/t0fp-stage0-wenjie','wrong branch')
    require(not subprocess.check_output(['git','status','--porcelain','--untracked-files=no']),
            'modified tracked source')
    return dict(revision=rev,binaries={name:sha((BIN/name).read_bytes()) for name in ARTIFACTS},
                reference_sha256=args.reference_sha256,supplement_sha256=args.supplement_sha256,
                protocol='t0-physics-v2-split',threads=lane_threads(args.day_lanes),
                day_lanes=args.day_lanes,query_workers=args.sql_workers,sql_slots=args.sql_slots)


def collect(family, day, payload, expected, prepared, threads=16, sql_workers=2):
    args = [BIN/COLLECTORS[family], str(threads)]
    if prepared:
        args.append(BIN/'doris_prepared_mysql')
    env = dict(os.environ, SIRUI_STAGE0_SQL_WORKERS=str(sql_workers))
    measure = time.monotonic()
    result = json.loads(subprocess.check_output(args,input=payload,env=env))
    native_s = time.monotonic()-measure
    science = result['science']
    validate_science(science,family,day,expected)
    metrics = result['telemetry']
    require(all(m['max_rows']<=1_000_000 and m['max_bytes']<=64<<20 for m in metrics),'page limits')
    rows = sum(m['retained'] for m in metrics)
    require(rows>0, 'empty scan')
    return science, dict(wall_s=native_s,rows=rows,telemetry=metrics,
                         native_s=native_s,binary_sha256=sha(encode(science)))


def compute_day_family(day, family, pool_map, ident):
    start = time.monotonic()
    request, expected, counts = prepare(day, family, pool_map)
    payload_sha = sha(request)
    science, metric = collect(family, day, request, expected, True,
                              threads=ident['threads'], sql_workers=ident['query_workers'])
    metric['wall_s'] = time.monotonic() - start
    metric['bytes'] = len(pack(encode(science)))
    return science, payload_sha, metric, request, expected, counts


def compute_full_day(day, pool_map, ident, key):
    values = dict(date=day_check(day), identity=key)
    report = dict(day=day)
    for family in BUDGET:
        science, payload_sha, metric, _, _, _ = compute_day_family(day, family, pool_map, ident)
        values[family] = science
        values[family+'_input_sha256'] = payload_sha
        report[family] = metric
    body = encode(values)
    blob = pack(body)
    return values, report, body, blob


def commit_day(day, values, report, body, blob, part, previous, lock):
    with lock:
        start = time.monotonic()
        if previous is not None:
            require(previous==values,'pilot repeat differs from signed object')
            require(part.read(day)==previous, 'repeat readback differs')
        else:
            part.commit(day,body,blob)
        publication = time.monotonic()-start
        for family in BUDGET:
            report[family]['wall_s'] += publication
        report.update(publication_s=publication,packed_bytes=len(blob),memory=scoped())
        return publication


def check_pilot(path, ident, refs, *, allow_compatible_base=False, proof=None):
    evidence = read(path/'worker.json')
    guard = read(path/'guard.json')
    require(evidence['phase']=='a' and guard['repo_root']==str(CHECKOUT)
            and guard['name']=='t0fp-stage0-a' and str(path) in guard['argv'], 'wrong pilot')
    if evidence['execution'] == ident:
        pilot_rev = ident['revision']
    else:
        require(allow_compatible_base
                and evidence['execution'].get('revision') == COMPATIBLE_BASE_REVISION
                and evidence['identity'] == COMPATIBLE_BASE_IDENTITY
                and science_execution(evidence['execution']) == science_execution(ident),
                'wrong pilot')
        if proof is not None:
            validate_bit_identity_proof(proof, base_execution=evidence['execution'],
                                        candidate_execution=ident)
        pilot_rev = COMPATIBLE_BASE_REVISION
    resources = guard_check(guard,pilot_rev)
    for row in evidence['new']:
        pair = row['pair']
        ref = refs[row['day']]
        require(pair=={k:ref[k] for k in ('date','science_sha256','curve')}, 'pilot pair differs')
        require(row['memory']['swap_current']==row['memory']['swap_max']==0,'pilot swap')
    speed = project(evidence['new'],evidence['setup_s'],evidence.get('batch_walls'),
                    day_lanes=ident.get('day_lanes', 1))
    return dict(resources=resources,speed=speed,identity=evidence['identity'],
                pilot_revision=pilot_rev,pilot_sha256=sha((path/'worker.json').read_bytes()))


def load_refs(args):
    raw = args.references.read_bytes()
    require(sha(raw)==args.reference_sha256,'wrong reference file')
    refs = json.loads(raw)
    require(set(refs)==set(PROBES) and all(set(r)=={'date','curve','science_sha256'} for r in refs.values()),
            'expected three aggregate-only references')
    return refs


def _run_pilot_days(days, pools, ident, part, refs, work):
    # Pre-warm L1 cache for the 3 pilot days so family batch timers measure pure formal throughput.
    l1_start = time.monotonic()
    for d in days:
        for fam in BUDGET:
            prepare(d, fam, pools[d])
    l1_overhead_per_day = (time.monotonic() - l1_start) / len(days)

    per_day = {d: dict(values=dict(date=day_check(d), identity=part.identity), report=dict(day=d), aux={})
               for d in days}
    batch_walls = {}
    for family in BUDGET:
        fam_start = time.monotonic()
        with ThreadPoolExecutor(max_workers=ident['day_lanes']) as ex:
            futs = {ex.submit(compute_day_family, d, family, pools[d], ident): d for d in days}
            for fut, d in futs.items():
                science, payload_sha, metric, request, expected, counts = fut.result()
                per_day[d]['values'][family] = science
                per_day[d]['values'][family+'_input_sha256'] = payload_sha
                per_day[d]['report'][family] = metric
                per_day[d]['aux'][family] = (request, expected, counts)
        l1_3d = l1_overhead_per_day * len(days) / len(BUDGET)
        batch_walls[family] = (time.monotonic() - fam_start) + l1_3d
        batch_walls[family + '_aux_s'] = l1_3d

    # Proportionality Rule 1: Verify binary vs text transport parity on full dual-market day PROBES[0],
    # and verify exact SZSE 88x4 pairing curve on all 3 stratified pilot days.
    d0 = days[0]
    for family in BUDGET:
        req0, exp0, _ = per_day[d0]['aux'][family]
        text_sci, diag = collect(family, d0, req0, exp0, False,
                                 threads=ident['threads'], sql_workers=ident['query_workers'])
        require(per_day[d0]['values'][family] == text_sci, 'transport differs')
        per_day[d0]['report'][family]['text_sha256'] = diag['binary_sha256']
        per_day[d0]['report'][family]['text_wall_s'] = diag['wall_s']

    for d in days:
        _, _, counts = per_day[d]['aux']['snapshot']
        per_day[d]['report']['pair'] = compare_szse(d, counts, BIN, refs[d], ident['revision'], work)

    lock = threading.Lock()
    total_pub = 0.0
    out_rows = []
    for d in days:
        existing = part.read(d)
        values = per_day[d]['values']
        report = per_day[d]['report']
        body = encode(values)
        blob = pack(body)
        total_pub += commit_day(d, values, report, body, blob, part, existing, lock)
        write(work/(d+'.json'), report)
        out_rows.append((d, values, report))
    for family in BUDGET:
        batch_walls[family] += total_pub
        batch_walls[family + '_aux_s'] = batch_walls.get(family + '_aux_s', 0.0) + total_pub / len(BUDGET)
    return out_rows, batch_walls


def _prove_worker_body(args, ident):
    start = time.monotonic()
    work = args.work
    refs = load_refs(args)
    pilot_evidence = read(args.pilot/'worker.json')
    gate = check_pilot(args.pilot, ident, refs, allow_compatible_base=True)
    require(gate['speed']['passed'], 'do not launch beyond the speed gate')
    store = ReadOnlyS3(ResilientS3(NativeS3('wenjie')))
    before = capacity(store)
    days = calendar_check(load_calendar(store))
    pools = load_pools(store, list(PROBES), args.supplement, args.supplement_sha256)
    candidate_key = sha(encode(dict(execution=ident, calendar=days)))
    sci_id = science_identity(ident, days)
    signed_part = Partition(store, COMPATIBLE_BASE_IDENTITY, days)
    signed_part.inspect()
    signed_objs = {}
    for d in PROBES:
        signed_val = signed_part.read(d)
        require(signed_val is not None, 'missing signed probe day')
        signed_objs[d] = signed_val
    setup = time.monotonic() - start

    for d in PROBES:
        for fam in BUDGET:
            prepare(d, fam, pools[d])

    recomputed = {d: {} for d in PROBES}
    batch_walls = {}
    for family in BUDGET:
        fam_start = time.monotonic()
        with ThreadPoolExecutor(max_workers=ident['day_lanes']) as ex:
            futs = {ex.submit(compute_day_family, d, family, pools[d], ident): d for d in PROBES}
            for fut, d in futs.items():
                science, payload_sha, metric, _, _, _ = fut.result()
                recomputed[d][family] = (science, payload_sha, metric)
        batch_walls[family] = time.monotonic() - fam_start

    pilot_records = {r['day']: r for r in pilot_evidence['new']}
    proof_days = {}
    new_rows = []
    for d in PROBES:
        ack = signed_part.accepted[d]
        signed_val = signed_objs[d]
        pilot_rec = pilot_records[d]
        snap_sci, snap_in_sha, snap_metric = recomputed[d]['snapshot']
        sse_sci, sse_in_sha, sse_metric = recomputed[d]['sse']
        compat_values = dict(
            date=day_check(d),
            identity=COMPATIBLE_BASE_IDENTITY,
            snapshot=snap_sci,
            snapshot_input_sha256=snap_in_sha,
            sse=sse_sci,
            sse_input_sha256=sse_in_sha,
        )
        recomp_body = encode(compat_values)
        recomp_blob = pack(recomp_body)
        monotone = book_cost_monotone(snap_sci)
        entry = dict(
            date=d,
            signed_zst_sha256=ack['sha256'],
            recomputed_zst_sha256=sha(recomp_blob),
            signed_zst_bytes=ack['bytes'],
            recomputed_zst_bytes=len(recomp_blob),
            signed_body_sha256=ack['body_sha256'],
            recomputed_body_sha256=sha(recomp_body),
            book_cost_monotone=monotone,
            snapshot=dict(
                signed_binary_sha256=sha(encode(signed_val['snapshot'])),
                recomputed_binary_sha256=snap_metric['binary_sha256'],
                pilot_binary_sha256=pilot_rec['snapshot']['binary_sha256'],
                signed_input_sha256=signed_val['snapshot_input_sha256'],
                recomputed_input_sha256=snap_in_sha,
                wall_s=snap_metric['wall_s'],
                rows=snap_metric['rows'],
            ),
            sse=dict(
                signed_binary_sha256=sha(encode(signed_val['sse'])),
                recomputed_binary_sha256=sse_metric['binary_sha256'],
                pilot_binary_sha256=pilot_rec['sse']['binary_sha256'],
                signed_input_sha256=signed_val['sse_input_sha256'],
                recomputed_input_sha256=sse_in_sha,
                wall_s=sse_metric['wall_s'],
                rows=sse_metric['rows'],
            ),
        )
        entry['bit_identical'] = (
            entry['recomputed_zst_sha256'] == entry['signed_zst_sha256']
            and entry['recomputed_zst_bytes'] == entry['signed_zst_bytes']
            and entry['recomputed_body_sha256'] == entry['signed_body_sha256']
            and entry['snapshot']['recomputed_binary_sha256'] == entry['snapshot']['signed_binary_sha256']
            and entry['sse']['recomputed_binary_sha256'] == entry['sse']['signed_binary_sha256']
            and entry['snapshot']['recomputed_input_sha256'] == entry['snapshot']['signed_input_sha256']
            and entry['sse']['recomputed_input_sha256'] == entry['sse']['signed_input_sha256']
        )
        proof_days[d] = entry
        rep = dict(day=d, snapshot=snap_metric, sse=sse_metric, packed_bytes=len(recomp_blob), memory=scoped())
        write(work/(d+'.json'), rep)
        new_rows.append(rep)
        print(json.dumps(dict(day=d, bit_identical=entry['bit_identical'],
                              signed_zst_sha256=entry['signed_zst_sha256'],
                              recomputed_zst_sha256=entry['recomputed_zst_sha256'],
                              memory=rep['memory'])), flush=True)

    proof_doc = dict(
        schema=BIT_IDENTITY_PROOF_SCHEMA,
        s3_prefix=PREFIX,
        s3_writes_performed=0,
        max_stock_rows_limit=MAX_STOCK_ROWS_LIMIT,
        base_revision=COMPATIBLE_BASE_REVISION,
        base_identity=COMPATIBLE_BASE_IDENTITY,
        base_execution=pilot_evidence['execution'],
        candidate_revision=ident['revision'],
        candidate_identity=candidate_key,
        candidate_execution=ident,
        science_identity=sci_id,
        all_days_bit_identical=all(v['bit_identical'] for v in proof_days.values()),
        days=proof_days,
    )
    validate_bit_identity_proof(proof_doc, base_execution=pilot_evidence['execution'],
                                candidate_execution=ident, candidate_identity=candidate_key,
                                calendar=days)
    write(work/'3day_bit_identity_proof.json', proof_doc)
    summary = dict(phase='prove', identity=candidate_key, execution=ident, setup_s=setup,
                   new=new_rows, reused=[], before=before, after=capacity(store),
                   days=list(PROBES), batch_walls=batch_walls, gate=gate)
    write(work/'worker.json', summary)


def _worker_body(args, ident):
    if args.phase == 'prove':
        _prove_worker_body(args, ident)
        return
    start = time.monotonic()
    work = args.work
    refs = load_refs(args)
    pilot = args.phase=='a'
    proof_doc = read(args.bit_identity_proof) if getattr(args, 'bit_identity_proof', None) else None
    proof_sha = sha(args.bit_identity_proof.read_bytes()) if getattr(args, 'bit_identity_proof', None) else None
    if not pilot:
        pilot_evidence = read(args.pilot/'worker.json')
        require(pilot_evidence['execution'] == ident or proof_doc is not None,
                'bit-identity proof required when execution differs from pilot')
        gate = check_pilot(args.pilot, ident, refs,
                           allow_compatible_base=(proof_doc is not None), proof=proof_doc)
        require(gate['speed']['passed'],'do not launch beyond the speed gate')
    store = ResilientS3(NativeS3('wenjie'))
    before = capacity(store)
    days = calendar_check(load_calendar(store))
    todo = list(PROBES) if pilot else list(PROBES)+[day for day in days if day not in PROBES]
    pools = load_pools(store, todo, args.supplement, args.supplement_sha256)
    preload_l1(todo, workers=min(4, args.sql_slots))
    key = sha(encode(dict(execution=ident,calendar=days)))
    compat_ids = ()
    if not pilot:
        if proof_doc is not None:
            compat_ids = validate_bit_identity_proof(
                proof_doc, base_execution=pilot_evidence['execution'],
                candidate_execution=ident, candidate_identity=key, calendar=days,
            )
        else:
            require(key==gate['identity'],'pilot identity differs')
    part = Partition(store,key,days,compatible_identities=compat_ids)
    part.inspect()
    setup = time.monotonic()-start
    new, reused = [], []
    groups = {family:{} for family in BUDGET}
    daily = {}
    batch_walls = None

    if pilot:
        pilot_rows, batch_walls = _run_pilot_days(list(PROBES), pools, ident, part, refs, work)
        for day, data, result in pilot_rows:
            new.append(result)
            for family in BUDGET:
                aggregate(groups[family], data[family])
            daily[day] = {f:daily_summary(f,data[f]) for f in BUDGET}
            print(json.dumps(dict(day=day,accepted=len(part.accepted),elapsed_s=result['snapshot']['wall_s']+result['sse']['wall_s'],
                                  reused=False,bytes=part.size(),memory=scoped())),flush=True)
    else:
        pending_days = []
        pilot_records = {r['day']: r for r in read(args.pilot/'worker.json')['new']}
        for day in todo:
            data = part.read(day)
            if data is not None:
                reused.append(day)
                for family in BUDGET:
                    if day in PROBES:
                        matching = pilot_records[day]
                        require(sha(encode(data[family]))==matching[family]['binary_sha256'],'pilot object differs')
                    current, expected, _ = prepare(day,family,pools[day])
                    require(sha(current)==data[family+'_input_sha256'], 'restored L1 or component identity')
                    validate_science(data[family],family,day,expected)
                    aggregate(groups[family],data[family])
                daily[day] = {f:daily_summary(f,data[f]) for f in BUDGET}
                print(json.dumps(dict(day=day,accepted=len(part.accepted),elapsed_s=0.0,
                                      reused=True,bytes=part.size(),memory=scoped())),flush=True)
            else:
                require(day not in PROBES, 'pilot object lost')
                pending_days.append(day)

        if pending_days:
            lock = threading.Lock()
            scan_start = time.monotonic()
            max_inflight = ident['day_lanes'] * 2
            it = iter(pending_days)
            with ThreadPoolExecutor(max_workers=ident['day_lanes']) as ex:
                inflight = {}
                def fill():
                    while len(inflight) < max_inflight:
                        nxt = next(it, None)
                        if nxt is None:
                            return
                        inflight[ex.submit(compute_full_day, nxt, pools[nxt], ident, key)] = (nxt, time.monotonic())
                fill()
                while inflight:
                    done, _ = wait(inflight, return_when=FIRST_COMPLETED)
                    for fut in done:
                        day, began = inflight.pop(fut)
                        data, result, body, blob = fut.result()
                        commit_day(day, data, result, body, blob, part, None, lock)
                        new.append(result)
                        write(work/(day+'.json'), result)
                        for family in BUDGET:
                            aggregate(groups[family], data[family])
                        daily[day] = {f:daily_summary(f,data[f]) for f in BUDGET}
                        print(json.dumps(dict(day=day,accepted=len(part.accepted),elapsed_s=time.monotonic()-began,
                                              reused=False,bytes=part.size(),memory=scoped())),flush=True)
                        if len(new) >= 30:
                            wall_so_far = time.monotonic() - scan_start
                            projected_span = len(pending_days) if len(reused) > len(PROBES) else DAYS
                            projected_total = setup + wall_so_far * projected_span / len(new)
                            require(projected_total <= sum(BUDGET.values()) * 1.5,
                                    'actual cold-HDD throughput exceeded 1.5x combined budget')
                            require(part.size()*DAYS/len(part.accepted)+2_000_000 < SIZE, 'capacity projection failed')
                        if len(part.accepted)%25==0:
                            capacity(store)
                    fill()

    summary = dict(phase=args.phase,identity=key,execution=ident,setup_s=setup,new=new,reused=reused,
                   before=before,after=capacity(store),days=sorted(part.accepted))
    if batch_walls is not None:
        summary['batch_walls'] = batch_walls
    if not pilot:
        require(sorted(part.accepted)==days,'development date coverage')
        write(work/'st_coverage.json',st_coverage(daily))
        summary['gate'] = gate
        summary['ledger'] = part.seal(
            work, ident['revision'],
            base_revision=COMPATIBLE_BASE_REVISION if proof_doc is not None else None,
            proof_sha256=proof_sha if proof_doc is not None else None,
        )
        sample_day = part.read(PROBES[0])
        for family in BUDGET:
            for name, obj in atlas(family,groups[family],sample_day[family]['latency_upper_ns']).items():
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
    parser.add_argument('phase',choices=('a','prove','b'))
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--pilot',type=Path)
    parser.add_argument('--bit-identity-proof',type=Path)
    parser.add_argument('--references',type=Path,required=True)
    parser.add_argument('--reference-sha256',required=True)
    parser.add_argument('--supplement',required=True)
    parser.add_argument('--supplement-sha256',required=True)
    parser.add_argument('--day-lanes',type=int,choices=(1,2,3),default=3)
    parser.add_argument('--sql-workers',type=int,choices=(1,2,3),default=3)
    parser.add_argument('--sql-slots',type=int,choices=(2,4,6,8,9),default=9)
    parser.add_argument('--worker',action='store_true')
    args = parser.parse_args()
    require(sys.platform=='linux','requires the Wenjie Linux checkout')
    require(args.day_lanes * args.sql_workers <= args.sql_slots, 'sql_slots below lane * sql_workers')
    from snapshot.account_sql import account_sql_limit
    require(os.getuid()==1005 and Path.home()==Path('/home/wenjie') and Path.cwd()==CHECKOUT
            and Path(__file__).resolve().parents[1]==CHECKOUT and account_sql_limit()==2,'wrong host or slots')
    for path in (args.work,args.pilot):
        if path:
            require(path.is_absolute() and path.resolve().parent==CHECKOUT and
                    re.fullmatch(r'run-[a-z0-9-]+',path.name),'invalid run path')
    if args.bit_identity_proof is not None:
        require(args.phase=='b' and args.bit_identity_proof.is_absolute()
                and args.bit_identity_proof.resolve().is_relative_to(CHECKOUT)
                and args.bit_identity_proof.is_file(), 'invalid bit-identity proof path')
    require((args.phase in ('prove','b'))==(args.pilot is not None),'pilot evidence required for prove/b only')
    ident = identity(args)
    if args.worker:
        worker(args,ident)
        return
    refs = load_refs(args)
    proof_doc = read(args.bit_identity_proof) if args.bit_identity_proof is not None else None
    if args.phase=='prove':
        require(check_pilot(args.pilot,ident,refs,allow_compatible_base=True)['speed']['passed'],'pilot failed')
    elif args.phase=='b':
        pilot_ev = read(args.pilot/'worker.json')
        require(pilot_ev['execution']==ident or proof_doc is not None,
                'bit-identity proof required when execution differs from pilot')
        require(check_pilot(args.pilot,ident,refs,
                            allow_compatible_base=(proof_doc is not None),proof=proof_doc)['speed']['passed'],
                'pilot failed')
    args.work.mkdir(exist_ok=False,mode=0o700)
    manifest = args.work/'guard.json'
    env = dict(os.environ, SIRUI_GUARD_RUNTIME_ROOT=f'/run/user/{os.getuid()}/sirui-guard')
    command = [sys.executable,'scripts/run_guarded.py','--repo-root',CHECKOUT,
               '--name','t0fp-stage0-'+args.phase,'--lock-name','heavy_task','--trading-window','freeze',
               '--cpu-quota','1600%','--memory-max','100G','--memory-swap-max','0','--manifest-out',manifest,
               '--log',args.work/'worker.log','--',sys.executable,'-B','scripts/run_t0_stage0.py',*sys.argv[1:],
               '--worker']
    try:
        subprocess.run(command,check=True,env=env)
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
                                     batch_walls=receipt.get('batch_walls'),new=receipt['new']))
    if args.phase=='a':
        admission = check_pilot(args.work,ident,refs)
        write(export/'speed.json',admission)
        write(export/'pairs.json',[r['pair'] for r in receipt['new']])
    elif args.phase=='prove':
        write(export/'3day_bit_identity_proof.json',read(args.work/'3day_bit_identity_proof.json'))
        write(export/'speed.json',receipt['gate'])
    else:
        for name in ('daily_coverage','st_coverage','clock','book','events','survival'):
            write(export/(name+'.json'),read(args.work/(name+'.json')))
        write(export/'ledger.json',receipt['ledger'])
        write(export/'speed.json',receipt['gate'])
        write(export/'pairs.json',[r['pair'] for r in read(args.pilot/'worker.json')['new']])
        if proof_doc is not None:
            write(export/'3day_bit_identity_proof.json',proof_doc)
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
