"""Compare three complete in-memory SSE source days with certified pages."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import gc
import json
import multiprocessing
import os
from pathlib import Path
import runpy
import subprocess

runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
import pandas as pd
from algobench.artifact_io import ObjectPublication
from algobench.audits.server_inputs import Budget, sha
from algobench.durable_control import durable_json
from algobench.formal_sse_inputs import COMPONENTS, FIELDS, TABLES, load_memory_day, stock_row_identity
from algobench.formal_model328_manifest import content_hash
from algobench.formal_factor_resources import observe_scope_resources
from cleanup_s3_retired_trials import client
from inspect_factor_computation_sse_inputs import storage_inventory
from factor_computation_sse_phases import OUTPUT as PHASES

REPO = Path(__file__).resolve().parents[1]
CONTROL = Path('/home/wenjie/.local/state/sirui/sse-public340-calibration-20261026/input-equality')
OUTPUT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-public340-calibration-20261026/input-equality')
HOT = Path('/tmp/wenjie-factor-computation-input-equality-20261026')
DATES = ('2024-10-08','2025-07-01','2026-06-30')
AUDIT = REPO/'reports/2026-10/2026-10-22-sse-native-replay-certification-evidence/input-audit.json'
AUDIT_SHA = '1504ea32f14444066c7c06ad3af1079c5877fb19b24fd0b3fc95af0cc982ee6a'
NEW = OLD = GROUPS = DTYPES = TABLE = None


def compare_stock(code):
    fields = FIELDS[TABLE]
    reference = OLD.iloc[GROUPS[code]] if code in GROUPS else OLD.iloc[:0]
    current = NEW.get(code, reference.iloc[:0])
    left = stock_row_identity(reference,fields,DTYPES)
    right = stock_row_identity(current,fields,DTYPES)
    return dict(code=code, equal=left==right, reference=left, current=right)


def compare_stock_frames(payload):
    code, reference, current, fields, dtypes = payload
    left = stock_row_identity(reference, fields, dtypes)
    right = stock_row_identity(current, fields, dtypes)
    return dict(code=code, equal=left==right, reference=left, current=right)


def compare_table(raw, paths, table, *, executor=None, executor_workers=12):
    global NEW, OLD, GROUPS, DTYPES, TABLE
    from run_sse_adapter_acceptance import read_certified_pages, scope_sample
    TABLE = table; NEW = raw.table_frames[table]
    OLD = read_certified_pages(paths)
    OLD['code'] = OLD.code.map(lambda value:(value.decode() if isinstance(value,bytes) else str(value)).split('.')[0])
    DTYPES = OLD.loc[:,list(FIELDS[table])].dtypes.to_dict()
    GROUPS = OLD.groupby('code',sort=False).indices
    codes = sorted(set(NEW) | set(GROUPS))
    sizes = {code:int(NEW[code].memory_usage(deep=True,index=True).sum()) if code in NEW else 0 for code in codes}
    reference_bytes = int(OLD.memory_usage(deep=True,index=True).sum())
    sizes = {code:value+int(reference_bytes*len(GROUPS.get(code,()))/max(1,len(OLD))) for code,value in sizes.items()}
    ordered = sorted(codes,key=lambda c:(-sizes[c],c))
    before = scope_sample()
    workers = min(16,len(codes))
    while workers and before['memory_bytes']+4*sum(sizes[c] for c in ordered[:workers]) > 76*1024**3:
        workers -= 1
    if not workers:
        raise ValueError('SSE exactness worker memory admission failed')
    sequential = [compare_stock(code) for code in ordered[:7]]
    if executor is None:
        with ProcessPoolExecutor(max_workers=workers,mp_context=multiprocessing.get_context('fork')) as pool:
            rows = list(pool.map(compare_stock,ordered,chunksize=1))
    else:
        workers = min(workers, executor_workers)
        from collections import deque
        pending, rows = deque(), []
        def submit(code):
            reference = OLD.iloc[GROUPS[code]] if code in GROUPS else OLD.iloc[:0]
            return executor.submit(compare_stock_frames,
                (code,reference,NEW.get(code,reference.iloc[:0]),FIELDS[table],DTYPES))
        for code in ordered:
            if len(pending) >= workers*2:
                rows.append(pending.popleft().result())
            pending.append(submit(code))
        rows.extend(future.result() for future in pending)
    after = scope_sample()
    by_code = {row['code']:row for row in rows}
    if any(row != by_code[row['code']] for row in sequential):
        raise ValueError('SSE exactness changes with process count')
    rows.sort(key=lambda row:row['code'])
    differences = [row for row in rows if not row['equal']]
    elapsed = after['wall']-before['wall']; cpu = after['cpu_seconds']-before['cpu_seconds']
    result = dict(table=table, stocks=len(codes), equal=not differences,
        reference_rows=sum(row['reference']['rows'] for row in rows), current_rows=sum(row['current']['rows'] for row in rows),
        reference_sha256=content_hash([(row['code'],row['reference']) for row in rows]),
        current_sha256=content_hash([(row['code'],row['current']) for row in rows]),
        differing_stocks=len(differences), differences=differences[:20], workers=workers,
        wall_seconds=elapsed,cpu_seconds=cpu,average_effective_cores=cpu/elapsed,
        memory_peak_bytes=after['memory_peak_bytes'], one_vs_many_verified=len(sequential))
    NEW = OLD = GROUPS = DTYPES = TABLE = None
    gc.collect()
    return result


def persist(publication, relative, value):
    local = CONTROL/relative
    durable_json(local,value)
    publication.upload(local,OUTPUT/relative)
    if publication.readback_sha256(OUTPUT/relative) != sha(local):
        raise ValueError('SSE equality receipt readback differs')


def release_reference_day(publication, day, audit):
    directory=HOT/day
    if not directory.exists():
        return
    expected={directory/f"{row['table']}-{index:04}.parquet":row
        for index,row in enumerate(r for r in audit['pages'] if r['date']==day)}
    for path in directory.iterdir():
        if path not in expected or path.is_symlink() or sha(path)!=expected[path]['sha256']:
            raise ValueError('certified reference cleanup has unregistered or changed bytes')
    from certify_sse_native_replay_r2 import remove_day
    remove_day(directory,expected,CONTROL,
        write_receipt=lambda path,value:persist(publication,path.relative_to(CONTROL),value))


def run(expected_revision, *, day_loader=None, table_comparer=None, reference_workers=16, admission_check=None):
    revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=REPO,text=True).strip()
    resources = observe_scope_resources()
    if (os.name!='posix' or os.getuid()!=1005 or revision!=expected_revision or resources['cpu_cores']!=16
            or resources['memory_max_bytes']!=100*1024**3 or sha(AUDIT)!=AUDIT_SHA):
        raise ValueError('SSE equality execution or certified input identity differs')
    publication = ObjectPublication('/home/wenjie/hdd-store','quota/wenjie')
    complete = publication.read_json(PHASES/'complete.json')
    if (complete['completed']!=601 or len(complete['q1_comparisons'])!=13
            or complete['admitted'] is not True
            or publication.readback_sha256(PHASES/'catalog.json')!=complete['catalog_sha256']):
        raise ValueError('complete phase coverage is not accepted')
    CONTROL.mkdir(parents=True,exist_ok=True);HOT.mkdir(parents=True,exist_ok=True)
    audit = json.loads(AUDIT.read_text())
    audit['pages'] = [row for row in audit['pages'] if row['table'] in TABLES and row['date'] in DATES]
    contract_sha=content_hash(dict(fields=FIELDS,components=COMPONENTS,cutoff_exclusive='09:35:00',
        normalization='certified-dtypes-stable-sort-fields-v1',complete_context=True))
    budget = Budget(CONTROL/'query-budget')
    budget.value['XSHG'].update(max_queries=5000,max_bytes=40_000_000_000)
    budget.install('sse-h1-three-table-memory-equivalence')
    from certify_sse_native_replay_r2 import stage_day
    from run_sse_adapter_acceptance import scope_sample
    records=[]
    for day in DATES:
        prior = publication.read_json(OUTPUT/(day+'.json'),optional=True)
        if prior is not None:
            if (not prior.get('passed') or prior['audit_sha256']!=AUDIT_SHA
                    or prior['input_contract_sha256']!=contract_sha):
                raise ValueError('prior SSE equality record is not accepted')
            release_reference_day(publication,day,audit)
            records.append(prior);continue
        admission = (admission_check() if admission_check is not None else
            storage_inventory(client('wenjie'),task_budget=5_000_000_000,hot_path=HOT,
                hot_budget=4*1024**3,control_budget=100*1024**2,control_within_h2=True))
        durable_json(CONTROL/'storage-admission.json',admission)
        if not admission['admitted']:
            raise ValueError('SSE equality storage admission failed')
        entries = [row for row in audit['pages'] if row['date']==day]
        if set(row['table'] for row in entries)!=set(TABLES) or sum(row['bytes'] for row in entries)+max(row['bytes'] for row in entries)>4*1024**3:
            raise ValueError('SSE certified reference hot admission failed')
        before=scope_sample()
        paths=stage_day(day,audit,HOT,verify_workers=reference_workers)
        staged=scope_sample()
        raw, telemetry=(day_loader or load_memory_day)(day)
        loaded=scope_sample()
        comparisons=[(table_comparer or compare_table)(raw,paths[name],name) for name in TABLES]
        result=dict(date=day,revision=revision,audit_sha256=AUDIT_SHA,resources=resources,
            input_contract_sha256=contract_sha,
            phase_catalog_sha256=complete['catalog_sha256'],passed=all(row['equal'] for row in comparisons),
            telemetry=telemetry,comparisons=comparisons,raw_three_table_persisted=False,
            certified_reference_stage_seconds=staged['wall']-before['wall'],
            query_scope_cpu_seconds=loaded['cpu_seconds']-staged['cpu_seconds'],
            query_scope_wall_seconds=loaded['wall']-staged['wall'],admission=admission)
        persist(publication,day+'.json',result)
        if not result['passed']:
            raise ValueError('SSE three-table content differs from certified reference')
        del raw;gc.collect()
        release_reference_day(publication,day,audit)
        records.append(result)
        print(json.dumps(dict(date=day,passed=True,query_seconds=telemetry['elapsed_seconds'],
            rows=sum(row['current_rows'] for row in comparisons))),flush=True)
    read_seconds=sum(row['telemetry']['elapsed_seconds'] for row in records)
    persist(publication,'complete.json',dict(dates=list(DATES),passed=True,revision=revision,
        audit_sha256=AUDIT_SHA,input_contract_sha256=contract_sha,observed_single_pass_seconds=read_seconds,
        projected_three_pass_601_seconds=read_seconds/3*601*3,
        boundary='new Doris reads, parsing, grouping and in-memory ownership; excludes factor computation and phase reads'))


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-revision',required=True)
    run(parser.parse_args().expected_revision)
