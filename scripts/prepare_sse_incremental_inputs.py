"""准备沪市冻结340列新增日期的PIT参考及已认证字段投影。"""
from __future__ import annotations

import argparse
from copy import deepcopy
import faulthandler
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace

import _bootstrap
import pandas as pd

from algobench.anchors.l1_io import fetch_l1_day
from algobench.anchors.sse_reference import build_day, TABLES
from algobench.formal_model328_manifest import content_hash
from algobench.formal_sse_incremental import SCHEMA, additional_metadata, validate_inputs
from algobench.formal_sse_runtime import validate_sse_runtime
from algobench.formal_runtime_corrected344 import local_parameter_sources
from algobench.formal_structural_binding import resolve_stock_structural_scales
from algobench.formal_sse_incremental import scoring_binding
from algobench.formal_factor_resources import observe_scope_resources
from snapshot.external_snapshot import load_sse_phase_codes
from factor_computation_sse_phases import canonical_phase, projection_summary, SCHEMA as PHASE_SCHEMA
from prepare_corrected344_incremental_inputs import RetainedInputs, incremental_dates, independent_root, l2_readiness
from release_factor_computation_h0 import quota
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES
import run_sse_public340_factor_production as production


def capacity(args):
    from cleanup_s3_retired_trials import client
    account = client('wenjie').account()
    parent = production.publication().read_json(args.parent_output/'ACCOUNT_CAPACITY_BASELINE.json')
    if (parent['account'] != 'wenjie' or parent['runtime_sha256'] != production.RUNTIME_SHA
            or parent['root'] != str(args.parent_output)
            or parent['content_sha256'] != content_hash({k:v for k,v in parent.items() if k != 'content_sha256'})
            or parent['quota_bytes'] != account['details']['quota']['quota']):
        raise ValueError('增量容量基数与原任务或账户不一致')
    campaign=getattr(args,'campaign_output',None)
    fixed=(production.publication().read_json(campaign/'ACCOUNT_CAPACITY_BASELINE.json',optional=True)
        if campaign is not None else None)
    if fixed is not None and (fixed['content_sha256']!=content_hash({k:v for k,v in fixed.items() if k!='content_sha256'})
            or fixed['root']!=str(campaign) or fixed['parent_baseline_sha256']!=parent['content_sha256']
            or fixed.get('account')!='wenjie' or fixed.get('runtime_sha256')!=production.RUNTIME_SHA
            or fixed.get('quota_bytes')!=parent['quota_bytes']):
        raise ValueError('恢复时新增期固定容量来源改变')
    if not hasattr(args,'_parent_capacity'):
        acceptance,acceptance_sha=production.publication().read_json(args.parent_acceptance,with_sha256=True)
        if (acceptance_sha!=args.expected_parent_acceptance_sha256
                or acceptance.get('content_sha256')!=content_hash({k:v for k,v in acceptance.items() if k!='content_sha256'})
                or acceptance.get('passed') is not True or acceptance.get('scientific_complete') is not True
                or acceptance.get('expected_dates')!=601 or len(acceptance.get('accepted_dates',[]))!=601
                or acceptance.get('gaps') or acceptance.get('stock_days')!=1370521
                or acceptance.get('runtime_sha256')!=production.RUNTIME_SHA
                or acceptance.get('all_source_artifacts_readback_exact') is not True):
            raise ValueError('增量输入准备需要原601日完整科学签收')
        if fixed is not None:
            cached=fixed['parent_capacity']
            if (cached.get('acceptance_path')!=str(args.parent_acceptance)
                    or cached.get('acceptance_sha256')!=acceptance_sha or cached.get('baseline')!=parent
                    or cached.get('signed_capacity_credit_claimed') is not False
                    or cached.get('reusable_signed_artifact_bytes')!=0
                    or type(cached.get('retained_bytes')) is not int or not 0<cached['retained_bytes']<=60_000_000_000
                    or type(cached.get('objects')) is not int or cached['objects']<=0):
                raise ValueError('已封存父成果的容量凭证来源改变')
            retained,objects=cached['retained_bytes'],cached['objects']
        else:
            options=SimpleNamespace(output=args.parent_output,formal_production=True,
                hot=args.hot/'parent-capacity',control=args.control/'parent-capacity',attempt='incremental-parent-footprint')
            storage=production.check_storage(options)
            retained,objects=storage['persistent_bytes'],storage['persistent_objects']
        # 父成果不在本轮重用载荷，容量保守计入全部对象，不领取签收抵扣。
        peak=production.capacity_projection(account['size'],parent,retained,0,60_000_000_000)
        measured=dict(baseline=parent,retained_bytes=retained,reusable_signed_artifact_bytes=0,
            remaining_envelope_bytes=60_000_000_000,conservative_peak_bytes=peak,
            objects=objects,signed_capacity_credit_claimed=False,reused_parent_inventory=fixed is not None,
            admitted=retained<=60_000_000_000 and peak<=parent['quota_bytes'])
        if not measured['admitted']:
            raise ValueError('原601日容量核对未通过')
        args._parent_capacity=dict(measured,acceptance_path=str(args.parent_acceptance),acceptance_sha256=acceptance_sha)
    footprint=args._parent_capacity
    extra=footprint['retained_bytes']-footprint['reusable_signed_artifact_bytes']
    # 原成果包络之外仍保留的恢复材料，也进入固定基数，不能被新任务漏计。
    carried=parent['baseline_account_bytes']+60_000_000_000+extra
    if fixed is not None:carried=max(carried,fixed['baseline_account_bytes'])
    peak = max(account['size'], carried) + sum(
        parent[k] for k in ('additional_account_reserve_bytes','migration_peak_bytes','fault_reserve_bytes'))
    peak += 12_000_000_000 + 256*1024**2 + 1024**3
    system = quota()
    if peak > parent['quota_bytes'] or system['available_bytes'] < SYSTEM_FREE_RESERVE_BYTES + 600*1024**2:
        raise ValueError('沪市新增82日容量准入未通过')
    return dict(account_bytes=account['size'],conservative_peak_bytes=peak,quota=parent['quota_bytes'],
        parent_baseline=parent,parent_capacity=footprint,carried_baseline_bytes=carried,
        system=system,observed_epoch=time.time())


def frozen_binding(args):
    seed=json.loads(args.parent_preflight.read_bytes())
    if seed['runtime_sha256']!=production.RUNTIME_SHA:
        raise ValueError('原预检不是沪市冻结参数')
    raw=Path(seed['runtime_path']).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=production.RUNTIME_SHA:
        raise ValueError('冻结参数原字节改变')
    runtime=json.loads(raw)
    with local_parameter_sources(seed['sources']):
        binding=dict(validate_sse_runtime(runtime),benchmark_only=False)
    return runtime,binding


def resolve_pending_phases(args,retained,files):
    """只补已保留输入中的待补阶段，发布独立完成凭证。"""
    started=time.perf_counter()
    completed=files.existing(Path('INPUTS_COMPLETE-resolved.json'))
    if completed is not None:
        validate_inputs(completed,runtime_sha256=production.RUNTIME_SHA,scope_sha256=retained['scope_sha256'])
        if completed.get('phase_resolution_parent',{}).get('content_sha256')!=retained['content_sha256']:
            raise ValueError('已补齐输入的父凭证改变')
        files.keep_many(completed['artifacts'])
        return completed
    pending=retained.get('pending_dates',[])
    if not pending or args.phase_clock_map is None:
        raise ValueError('阶段补齐需要待补日期及已核实的批次时间映射')
    clock_raw=args.phase_clock_map.read_bytes();clocks=json.loads(clock_raw)
    if (clocks.get('complete') is not True or set(clocks.get('days',{}))!=set(pending)
            or not clocks.get('source_path') or len(clocks.get('source_sha256',''))!=64):
        raise ValueError('批次时间映射的覆盖或来源不一致')
    admission=capacity(args)
    files.keep_many(retained['artifacts'])
    clock_ref=files.json(Path('phase-clock-map.json'),clocks)
    runtime,binding=frozen_binding(args)
    result=deepcopy(retained);catalog=result['phase_catalog'];resolutions=[]
    gaps={row['date']:row for row in retained['source_gaps']}
    for month in sorted({day[:7] for day in pending}):
        record=result['months'][month]
        refs=[ref for ref in record['artifacts'] if Path(ref['path']).parent.name=='universe']
        if len(refs)!=1:raise ValueError('月断点缺少唯一股票池')
        universe=files.frame(refs[0],columns=['date','code'])
        for day in [d for d in pending if d.startswith(month)]:
            codes=sorted(universe.loc[universe.date.astype(str)==day,'code'].astype(str).tolist())
            if (not codes or len(codes)!=len(set(codes))
                    or content_hash(codes)!=gaps[day]['stock_keys_sha256']):
                raise ValueError('待补阶段的时点股票池改变：'+day)
            saved=files.existing(Path('resolutions')/(day+'.json'))
            rules=clocks['days'][day]
            if saved is None:
                phase,metrics=load_sse_phase_codes(day,codes,current_snapshot_fallback=True,clock_rules=rules)
                phase=canonical_phase(phase);summary=projection_summary(phase,codes)
                ref=files.parquet(Path('phases')/day/'phases.parquet',phase)
                entry=dict(schema_version=PHASE_SCHEMA,date=day,revision=args.expected_revision,
                    metrics=metrics,point_in_time_codes_sha256=content_hash(codes),**ref,**summary)
                saved=dict(date=day,phase=entry,parent_gap=gaps[day],clock_offsets_hours=rules,
                    clock_map_sha256=hashlib.sha256(clock_raw).hexdigest())
                files.json(Path('resolutions')/(day+'.json'),saved)
            else:
                if (saved['parent_gap']!=gaps[day] or saved['clock_offsets_hours']!=rules
                        or saved['clock_map_sha256']!=hashlib.sha256(clock_raw).hexdigest()):
                    raise ValueError('阶段补齐断点的来源改变')
                files.keep(saved['phase']['path'],saved['phase']['sha256'])
            catalog['days'][day]=saved['phase'];record['phases'][day]=saved['phase']
            record['artifacts'].append({k:saved['phase'][k] for k in ('path','sha256','bytes')})
            resolutions.append(saved)
            print(json.dumps(dict(event='sse_phase_resolved',date=day,stocks=len(codes),
                phase_rows=saved['phase']['rows'])),flush=True)
        record['source_gaps']=[]
    members={day:row['requested_codes'] for day,row in catalog['days'].items()}
    metadata=additional_metadata(runtime,members);scoring=scoring_binding(binding,metadata)
    for day in pending:
        for code in members[day]:resolve_stock_structural_scales(scoring,code,date=day)
    catalog_ref=files.json(Path('phase-catalog-resolved.json'),catalog)
    result.update(dates=sorted(members),pending_dates=[],source_gaps=[],requested_scope_complete=True,
        revision=args.expected_revision,phase_catalog_reference=catalog_ref,additional_stock_metadata=metadata,
        stock_days=sum(map(len,members.values())),storage_admission=admission,
        phase_resolution_parent=dict(path=str(args.output/'INPUTS_COMPLETE.json'),
            content_sha256=retained['content_sha256']),phase_resolutions=resolutions,
        phase_clock_map_reference=clock_ref,
        phase_resolution_elapsed_seconds=time.perf_counter()-started,artifacts=list(files.artifacts.values()))
    result.pop('content_sha256');result['content_sha256']=content_hash(result)
    validate_inputs(result,runtime_sha256=production.RUNTIME_SHA,scope_sha256=retained['scope_sha256'])
    files.json(Path('INPUTS_COMPLETE-resolved.json'),result)
    production.durable_json(args.control/'complete-resolved.json',result)
    print(json.dumps(dict(event='sse_incremental_inputs_resolved',dates=len(result['dates']),
        stock_days=result['stock_days'],resolved_dates=pending)),flush=True)
    return result


def prepare(args):
    trace_seconds=int(os.environ.get('SIRUI_INPUT_TRACEBACK_SECONDS','0'))
    if trace_seconds:
        if trace_seconds<30:raise ValueError('输入等待栈采样间隔不得小于30秒')
        faulthandler.dump_traceback_later(trace_seconds,repeat=True)
    def stage(name,**extra):
        print(json.dumps(dict(event='sse_incremental_input_stage',stage=name,epoch=time.time(),**extra)),flush=True)
    stage('execution_identity')
    production.revision(args.expected_revision)
    resource = observe_scope_resources()
    if resource['cpu_cores'] != 16 or resource['memory_max_bytes'] != 100*1024**3:
        raise ValueError('沪市输入准备需要正式16核/100GiB scope')
    independent_root(args.output, args.parent_output)
    independent_root(args.campaign_output, args.parent_output)
    if args.output != args.campaign_output/'inputs':
        raise ValueError('增量参考输入须位于独立运行根的inputs目录')
    args.hot.mkdir(parents=True,exist_ok=True)
    args.control.mkdir(parents=True,exist_ok=True)
    pub = production.publication()
    files = RetainedInputs(args.output,args.hot,pub,account='wenjie')
    calendar_path = production.ROOT/'lv2_snapshot_workspace/src/trading_holidays.json'
    calendar = json.loads(calendar_path.read_bytes())
    days = incremental_dates(calendar,args.start,args.end,parent_last='2026-06-30')
    scope = production.production_manifest()['scope_sha256']
    identity = dict(schema_version=SCHEMA,dates=days,parent_last_date='2026-06-30',
        runtime_sha256=production.RUNTIME_SHA,scope_sha256=scope,
        calendar_sha256=production.sha(calendar_path),parent_catalog_sha256=production.CATALOG_SHA,
        parent_acceptance=dict(path=str(args.parent_acceptance),sha256=args.expected_parent_acceptance_sha256),
        output=str(args.output),input_policy='single-date-code-range-v1',
        metadata_policy='frozen_XSHG_Main_STAR_global_v1')
    stage('input_identity')
    existing = files.existing(Path('identity.json'))
    if existing is None:
        identity['fetched_at']=datetime.now(timezone.utc).isoformat()
        files.json(Path('identity.json'),identity)
    else:
        if {k:v for k,v in existing.items() if k!='fetched_at'} != identity or not existing.get('fetched_at'):
            raise ValueError('已存在的沪市增量输入身份改变')
        identity=existing
    retained = files.existing(Path('INPUTS_COMPLETE.json'))
    if retained is not None:
        validate_inputs(retained,runtime_sha256=production.RUNTIME_SHA,scope_sha256=scope)
        if retained['identity'] != identity:
            raise ValueError('已完成增量输入范围改变')
        if getattr(args,'resolve_pending_phases',False):
            return resolve_pending_phases(args,retained,files)
        if retained.get('pending_dates') and not getattr(args,'defer_empty_phase_days',False):
            raise ValueError('输入保留了阶段源缺口，须显式启用延后缺失日期模式')
        files.keep_many(retained['artifacts'])
        print(json.dumps(dict(event='sse_incremental_inputs_reused',dates=len(days))),flush=True)
        return retained
    stage('capacity')
    admission = capacity(args)
    baseline = dict(admission['parent_baseline'])
    baseline.pop('content_sha256')
    baseline.update(root=str(args.campaign_output),
        baseline_account_bytes=admission['carried_baseline_bytes'],
        baseline_source='original fixed account base plus 601-day retained envelope and uncovered recovery bytes',
        parent_baseline_sha256=admission['parent_baseline']['content_sha256'],
        parent_capacity=admission['parent_capacity'],
        parent_campaign=str(args.parent_output),parent_retained_envelope_bytes=60_000_000_000,
        migration_peak_bytes=baseline['migration_peak_bytes']+1024**3)
    baseline['content_sha256'] = content_hash(baseline)
    baseline_path = args.campaign_output/'ACCOUNT_CAPACITY_BASELINE.json'
    existing_baseline = pub.read_json(baseline_path,optional=True)
    if existing_baseline is not None:
        fixed=lambda value:{k:v for k,v in value.items() if k not in ('content_sha256','parent_capacity')}
        if (existing_baseline['content_sha256']!=content_hash({k:v for k,v in existing_baseline.items() if k!='content_sha256'})
                or fixed(existing_baseline)!=fixed(baseline)
                or existing_baseline['parent_capacity'].get('acceptance_sha256')!=args.expected_parent_acceptance_sha256):
            raise ValueError('增量账户固定基数不能在恢复时重置')
    if existing_baseline is None:
        local = args.control/'ACCOUNT_CAPACITY_BASELINE.json'
        production.durable_json(local,baseline)
        from algobench.artifact_io import publish_file
        publish_file(local,baseline_path,object_publication=pub,prepare_parent=False)
    stage('frozen_parameters')
    runtime,binding=frozen_binding(args)
    catalog = dict(identity=identity,days={})
    months = {};source_gaps=[]
    started = time.perf_counter()
    for month in sorted({day[:7] for day in days}):
        stage('month_restore',month=month)
        selected = [day for day in days if day.startswith(month)]
        relative = Path('months')/(month+'.json')
        record = files.existing(relative)
        if record is not None:
            if record['dates'] != selected or record['identity_sha256'] != content_hash(identity):
                raise ValueError('增量月级断点身份改变')
            if record.get('source_gaps') and not getattr(args,'defer_empty_phase_days',False):
                raise ValueError('月断点保留了阶段源缺口，须显式启用延后模式')
            files.keep_many(record['artifacts'])
            catalog['days'].update(record['phases'])
            source_gaps.extend(record.get('source_gaps',[]))
            months[month] = record
            continue
        raw = {table:[] for table in TABLES}
        universes, phases, telemetry, readiness = [], {}, [], []
        artifacts = [];month_gaps=[]
        for day in selected:
            stage('day_sources',date=day)
            frames = {table:fetch_l1_day(table,day=day,telemetry=telemetry.append) for table in TABLES}
            universe = build_day(day,*(frames[table] for table in TABLES))
            if universe.empty:
                raise ValueError('沪市增量日期没有PIT普通A股')
            for table in TABLES:
                raw[table].append(frames[table])
            codes = universe.code.astype(str).tolist()
            if codes != sorted(set(codes)):
                raise ValueError('沪市PIT股票键重复或行序不一致')
            universes.append(universe)
            readiness.append(l2_readiness(day,frames['daily_bar'],probe_codes=('600000','600519'),
                closing_trade_window_seconds=60))
            phase, metrics = load_sse_phase_codes(day,codes,current_snapshot_fallback=True)
            phase = canonical_phase(phase)
            if phase.empty and getattr(args,'defer_empty_phase_days',False):
                pages=[*metrics.get('pages',[]),*metrics.get('history_probe_pages',[])]
                if (metrics.get('source')!='l2.snapshot' or not metrics.get('pages')
                        or not metrics.get('history_probe_pages') or any(row['read_rows']!=0 for row in pages)):
                    raise ValueError('阶段投影为空，但源页并非完整空结果：'+day)
                gap=dict(date=day,status='missing_phase_source',phase_source=metrics,
                    requested_stocks=len(codes),stock_keys_sha256=content_hash(codes))
                ref=files.json(Path('source-gaps')/(day+'.json'),gap)
                artifacts.append(ref);month_gaps.append(dict(gap,evidence=ref))
                print(json.dumps(dict(event='sse_incremental_phase_gap',date=day,
                    stocks=len(codes),reason='history_and_current_phase_sources_empty')),flush=True)
                continue
            summary = projection_summary(phase,codes)
            ref = files.parquet(Path('phases')/day/'phases.parquet',phase)
            artifacts.append(ref)
            phases[day] = dict(schema_version=PHASE_SCHEMA,date=day,revision=args.expected_revision,
                metrics=metrics,point_in_time_codes_sha256=content_hash(codes),**ref,**summary)
            print(json.dumps(dict(event='sse_incremental_input_day',date=day,stocks=len(codes),
                phase_rows=len(phase),l1_queries=sum(x['query_count'] for x in telemetry))),flush=True)
        for table,parts in {**raw,'universe':universes}.items():
            artifacts.append(files.parquet(Path('anchors/raw/reference')/table/(month+'.parquet'),
                pd.concat(parts,ignore_index=True)))
        record = dict(identity_sha256=content_hash(identity),dates=selected,artifacts=artifacts,
            phases=phases,telemetry=telemetry,readiness=readiness,provider='DorisL1',source_gaps=month_gaps)
        files.json(relative,record)
        catalog['days'].update(phases)
        source_gaps.extend(month_gaps)
        months[month] = record
        capacity(args)
    ready_days=sorted(catalog['days'])
    members = {day:catalog['days'][day]['requested_codes'] for day in ready_days}
    metadata = additional_metadata(runtime,members)
    scoring = scoring_binding(binding,metadata)
    for day,codes in members.items():
        for code in codes:
            resolve_stock_structural_scales(scoring,code,date=day)
    catalog_ref = files.json(Path('phase-catalog.json'),catalog)
    value = dict(identity,identity=identity,status='complete',revision=args.expected_revision,
        dates=ready_days,requested_dates=days,pending_dates=sorted(row['date'] for row in source_gaps),
        source_gaps=source_gaps,requested_scope_complete=not source_gaps,
        phase_root=str(args.output/'phases'),phase_catalog=catalog,phase_catalog_reference=catalog_ref,
        stock_days=sum(map(len,members.values())),additional_stock_metadata=metadata,
        months=months,artifacts=list(files.artifacts.values()),storage_admission=admission,
        labels_or_returns_read=False,parameters_reestimated=False,
        raw_three_tables_persisted=False,elapsed_seconds=time.perf_counter()-started)
    value['content_sha256'] = content_hash(value)
    validate_inputs(value,runtime_sha256=production.RUNTIME_SHA,scope_sha256=scope)
    files.json(Path('INPUTS_COMPLETE.json'),value)
    production.durable_json(args.control/'complete.json',value)
    print(json.dumps(dict(event='sse_incremental_inputs_complete',dates=len(ready_days),
        requested_dates=len(days),pending_dates=value['pending_dates'],
        stock_days=value['stock_days'],new_codes=len(metadata))),flush=True)
    return value


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--expected-revision',required=True)
    p.add_argument('--control',type=Path,required=True)
    p.add_argument('--hot',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--campaign-output',type=Path,required=True)
    p.add_argument('--parent-output',type=Path,required=True)
    p.add_argument('--parent-preflight',type=Path,required=True)
    p.add_argument('--parent-acceptance',type=Path,required=True)
    p.add_argument('--expected-parent-acceptance-sha256',required=True)
    p.add_argument('--start',default='2026-07-01')
    p.add_argument('--end',default='2026-10-30')
    p.add_argument('--defer-empty-phase-days',action='store_true',
        help='仅延后两类阶段源均完整返回空的日期，保留原请求日历及缺口凭证')
    p.add_argument('--resolve-pending-phases',action='store_true')
    p.add_argument('--phase-clock-map',type=Path)
    prepare(p.parse_args())


if __name__ == '__main__':
    main()
