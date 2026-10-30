"""从签收事实有界计数 F40 候选，记录原有图内存准入的申请。"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import subprocess
import time
from unittest.mock import patch

import _bootstrap
from algobench.artifact_io import ObjectPublication
from algobench.formal_calibration_lineage import scientific_code_identity
from algobench.formal_factor_resources import observe_scope_resources
from algobench.formal_f40_execution import current_f40_execution
from algobench.formal_f40_stages import (local_f40_sources, read_f40_prepared_source,
    _bind_f40_parameters, _f40_side_groups, build_f40_candidates)
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from benchmark_sse_f40_encoding import prepared_source
from benchmark_sse_h2_h3_speed import HOT, persist
from calibrate_open5m_f40_stages import _load_sources, _matching_pool, _bounded_map
from profile_sse_f40_stocks import validate_signed_day_stage
from run_sse_adapter_acceptance import scope_sample
from run_sse_public340_calibration import check_signed, signed
from sse_f40_exactness import validate_stage_binding

PROBE_FORMAL = False


class AdmissionCaptured(Exception):
    pass


def formal_requests(task):
    from calibrate_open5m_f40_stages import _collect_f40_stage_with_resources
    requests = []
    class StopAdmission:
        def __enter__(self):
            raise AdmissionCaptured()
        def __exit__(self,*args):
            return False
    def capture(path, *, required, capacity):
        requests.append(dict(required_slots=int(required),capacity_slots=int(capacity),
            required_type=type(required).__name__,capacity_type=type(capacity).__name__,
            graph_memory_bytes=current_f40_execution().matching_memory_bytes))
        return StopAdmission()
    path,source,values = task
    with patch('algobench.formal_f40_execution.weighted_file_slots',capture):
        try:
            _collect_f40_stage_with_resources((path,source,'match',values,1.))
        except AdmissionCaptured:
            pass
    return requests


def memory_request(edges):
    from algobench.formal_f40_streaming import _memory_slot
    observed = {}
    @contextmanager
    def capture(path, *, required, capacity):
        observed.update(required_slots=required, capacity_slots=capacity,
            feasible=type(required) is int and type(capacity) is int and 1<=required<=capacity<=64)
        yield
    with patch('algobench.formal_f40_execution.weighted_file_slots', capture):
        with _memory_slot(edges):
            pass
    return observed


def count_stock(task):
    path, source, values = task
    started = time.monotonic()
    parameters = _bind_f40_parameters(source, StructuralCalibrationParameters(**values))
    orders, episodes, tick = read_f40_prepared_source(Path(path), source, parameters)
    rows = []
    for left, right in _f40_side_groups(episodes, orders):
        edges = 0
        def count(batch):
            nonlocal edges
            edges += len(batch['W'])
        empty, _ = build_f40_candidates(left, right, parameters, raw_units_per_tick=tick,
            minimum_weight=parameters.lambda40, candidate_sink=count)
        if edges != empty.attrs['streamed_candidate_count']:
            raise ValueError('candidate sink count differs from the formal builder')
        rows.append(dict(side=str(left.side.iloc[0]) if len(left) else 'empty',
            episodes=len(left), orders=len(right), edges=edges,
            candidates=int(empty.attrs['full_candidate_count']), **memory_request(edges)))
    formal = formal_requests(task) if PROBE_FORMAL else None
    return dict(date=source['date'], code=source['code'], seconds=time.monotonic()-started,
        formal_admission_requests=formal,
        graph_memory_bytes=current_f40_execution().matching_memory_bytes, sides=rows)


def verified_day_inputs(publication,source_root,day,parameter_day,revision):
    identity = check_signed(publication.read_json(source_root/'run_identity.json'))
    if (not {day,parameter_day}<=set(identity['dates'])
            or identity['scientific_code']['content_sha256']!=scientific_code_identity()['content_sha256']):
        raise ValueError('probe dates or scientific source identity differ')
    manifests = _load_sources(source_root,sorted({day,parameter_day}),revision)
    receipt_path = source_root/'f40/f40_stages/match_1'/('date='+parameter_day)/'receipt.json'
    receipt, receipt_sha = publication.read_json(receipt_path,with_sha256=True)
    validate_signed_day_stage(receipt,manifests[parameter_day][1])
    if publication.readback_sha256(receipt_path.parent/'supports.npz')!=receipt['support_sha256']:
        raise ValueError('parameter-day matching support differs')
    source = manifests[day][1]
    cost = publication.read_json(source_root/'f40/f40_stages/cost'/('date='+day)/'receipt.json')
    validate_stage_binding(cost,source)
    if cost['stage']!='cost' or cost['completed_stocks']!=len(source['sources']):
        raise ValueError('target facts lack their full cost-stage receipt')
    parameters = asdict(StructuralCalibrationParameters(**receipt['parameters']))
    path, prepared = prepared_source(publication,source_root,day,source,
        parameters=parameters,execution=identity['f40_date_schedule'])
    if sum(row['bytes'] for row in prepared['sources'])>1024**3:
        raise MemoryError('probe prepared input exceeds one GiB')
    return dict(identity=identity,source_path=manifests[day][0],source=source,parameters=parameters,
        prepared_path=path,prepared=prepared,parameter_receipt_sha256=receipt_sha)


def main():
    global PROBE_FORMAL
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--date', required=True)
    parser.add_argument('--parameter-date', required=True)
    parser.add_argument('--label', required=True)
    parser.add_argument('--limit', type=int, choices=range(1,17), default=16)
    parser.add_argument('--offset', type=int, choices=range(257), default=0)
    parser.add_argument('--workers', type=int, choices=(1,4,8,16), default=16)
    parser.add_argument('--formal-admission',action='store_true')
    args = parser.parse_args()
    PROBE_FORMAL = args.formal_admission
    if os.getuid()!=1005 or not re.fullmatch('[a-z0-9-]{1,64}', args.label):
        parser.error('probe requires wenjie and a bounded label')
    if ('..' in args.source_root.parts or not args.source_root.is_absolute()
            or Path('/home/wenjie/hdd-store/outputs/sirui') not in args.source_root.parents):
        parser.error('source must be below the canonical result root')
    resources = observe_scope_resources()
    if resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3:
        raise ValueError('admission probe requires the sixteen-core/100-GiB guard')
    revision = subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip()
    publication = ObjectPublication('/home/wenjie/hdd-store','quota/wenjie',native_control_reads=True)
    inputs=verified_day_inputs(publication,args.source_root,args.date,args.parameter_date,revision)
    identity,source,parameters,path,prepared,receipt_sha=(inputs[key] for key in
        ('identity','source','parameters','prepared_path','prepared','parameter_receipt_sha256'))
    ordered = sorted(prepared['sources'], key=lambda row:(
        row['orders']*max(row.get('episodes',0),row.get('passive_trades',0),1),row['code']),reverse=True)
    selected = ordered[args.offset:args.offset+args.limit]
    if not selected:
        raise ValueError('probe offset exceeds the source inventory')
    next_row = ordered[args.offset+len(selected):args.offset+len(selected)+1]
    hot = HOT/args.label
    hot.mkdir(exist_ok=False)
    os.environ['SIRUI_F40_TEMP_ROOT'] = str(hot)
    before = scope_sample()
    started = time.monotonic()
    with local_f40_sources(path,prepared) as local:
        tasks = [(str(local/row['file']),row,parameters) for row in selected]
        with _matching_pool(args.workers,process_context='fork',borrow_sides=PROBE_FORMAL) as pool:
            stocks = list(_bounded_map(pool,tasks,count_stock))
    result = signed(dict(revision=revision,date=args.date,parameter_date=args.parameter_date,
        source_root=str(args.source_root),source_run_identity_sha256=identity['content_sha256'],
        parameter_receipt_sha256=receipt_sha,source_manifest_identity=prepared['identity_sha256'],
        selected=[{key:row.get(key) for key in ('code','orders','episodes','passive_trades')} for row in selected],
        workers=args.workers,formal_admission_probe=PROBE_FORMAL,selection_offset=args.offset,
        next_maximum_possible_edges=next_row[0]['orders']*next_row[0]['episodes'] if next_row else 0,
        seconds=time.monotonic()-started,
        cpu_seconds=scope_sample()['cpu_seconds']-before['cpu_seconds'],stocks=stocks,
        raw_sql_queries=0,purpose='candidate_count_and_large_graph_admission_before_allocation'))
    persist(args.label+'.json',result)
    print(json.dumps(dict(stocks=len(stocks),seconds=result['seconds'],
        maximum_edges=max(row['edges'] for stock in stocks for row in stock['sides']),
        content_sha256=result['content_sha256'])),flush=True)


if __name__=='__main__':
    main()
