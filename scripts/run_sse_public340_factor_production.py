"""沪市冻结参数下的有界验收与显式日期清单生产。"""
from __future__ import annotations

import argparse
import faulthandler
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import date
from functools import partial
import hashlib
import gzip
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import threading
import time
import traceback

import _bootstrap
import numpy as np
import pandas as pd

from algobench.artifact_io import ObjectPublication, publish_file, write_json
from algobench.durable_control import durable_json
from algobench.formal_model328_manifest import content_hash, source_columns
from algobench.formal_model328_sources import publish_source, merge_factor_sources, source_panel_frame
from algobench.formal_factor_run_schedule import ReceiptStore, business_clock, SOURCES
from algobench.formal_factor_day_overlap import CanonicalFactorPipeline
from algobench.formal_factor_resources import observe_scope_resources, staging_bytes
from algobench.formal_pair_shard_execution import (
    BBO_BOUNDED_BATCH_BACKENDS, BBO_DIAGNOSTIC_BACKENDS, BBO_INTERVAL_BACKENDS,
)
from algobench.formal_sse_production import production_manifest, initialize_worker, score_stock
from algobench.formal_sse_clock_stream import StreamingEquityClock, clock_columns, stock_clock_part
from algobench.formal_sse_inputs import context_plan, FIELDS
from algobench.formal_sse_calibration_records import cleaned
from algobench.formal_sse_runtime import validate_sse_runtime, verify_sse_resolvers
from algobench.formal_runtime_corrected344 import local_parameter_sources
from algobench.sse_channel_sequence import ChannelSequenceIndex, EQUITY_CLOCK
from algobench.sse_phase import phase_statuses
from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
from snapshot.day_pipeline import SharedCompute
from snapshot.resource_ledger import ResourceLedger
from snapshot.scheduler import CodeDayInput, ConsumerOutput, DailyScheduler
from factor_computation_sse_phases import OUTPUT as PHASE_ROOT, read_day
from cleanup_s3_retired_trials import client
from cleanup_wangly_s3 import StorageError
from release_factor_computation_h0 import quota
from _system_storage_policy import SYSTEM_FREE_RESERVE_BYTES

ROOT = Path(__file__).resolve().parents[1]
MOUNT = Path('/home/wenjie/hdd-store')
RUNTIME_ROOT = MOUNT/'outputs/sirui/sse-public340-calibration-20261029-17e9a303-01a1885a'
RUNTIME_SHA = '36a3f59383eaabe00e088cc4eca9d50b7bc30ca1c1cbe1a29ff34d873b1dffb9'
CATALOG_SHA = 'cb1509ca339ae6a7d72f6d8ba4437b9309936df4d0e4b80bb038dfa1e3f3f908'
DEFAULT_CONTROL = Path('/home/wenjie/.local/state/sirui/sse-factor-production-20261031-01a18fa1')
DEFAULT_HOT = Path('/tmp/wenjie-sse-factor-production-20261031-01a18fa1')
DEFAULT_OUTPUT = MOUNT/'outputs/sirui/sse-factor-production-20261031-01a18fa1'
HOT_LIMIT = 8*1024**3
OUTPUT_LIMIT = 2*1024**3
SHARED_DAY_INPUT_LIMIT = 8*1024**3
CLOCK_STOCK_BATCH_BYTES = 512*1024**2
_WORKER_TRACE = None
_WORKER_PHASE_TRACE = False


def write_worker_trace(stage, context, *, failure=False, **details):
    document = dict(context, stage=stage, epoch=time.time(), details=details)
    if failure:
        durable_json(_WORKER_TRACE, document)
    else:
        write_json(_WORKER_TRACE, document, allow_nan=False)


def initialize_observed_worker(trace_root, phase_trace, cancel_phase_library, native_stock_stream, *arguments,
                               native_arrays=None, f40_grouped_assignment=False):
    global _WORKER_TRACE, _WORKER_PHASE_TRACE
    faulthandler.enable(all_threads=True)
    _WORKER_TRACE = Path(trace_root)/f'{os.getpid()}.json'
    _WORKER_PHASE_TRACE = phase_trace
    write_worker_trace('initialize', dict(pid=os.getpid()))
    initialize_worker(*arguments,cancel_phase_library=cancel_phase_library,native_stock_stream=native_stock_stream,
        native_arrays=native_arrays,f40_grouped_assignment=f40_grouped_assignment)
    write_worker_trace('idle', dict(pid=os.getpid()))


def observed_score_stock(item, phase):
    context=dict(pid=os.getpid(),date=item.date,code=item.code,input_rows=item.input_rows)
    write_worker_trace('running', context)
    try:
        options = {'on_phase': partial(write_worker_trace, context=context)} if _WORKER_PHASE_TRACE else {}
        if getattr(item,'post_quote_projection',False):
            options['post_quote_projection']=True
        value=score_stock(item,phase,**options)
    except BaseException as error:
        write_worker_trace('failed', context, failure=True, error_type=type(error).__name__, message=str(error))
        raise
    write_worker_trace('completed', context)
    marker=getattr(getattr(item,'trade',None),'attrs',{}).get('sse_trade_side_recovery')
    if marker is not None:value['input_recovery']=marker
    return value


def observed_stock_clock_part(item):
    context=dict(pid=os.getpid(),date=item.date,code=item.code,input_rows=item.input_rows)
    write_worker_trace('clock_running', context)
    try:
        value=stock_clock_part(item)
    except BaseException as error:
        write_worker_trace('clock_failed', context, failure=True, error_type=type(error).__name__, message=str(error))
        raise
    write_worker_trace('clock_completed', context)
    return value


def observed_stock_clock_batch(items):
    return tuple(observed_stock_clock_part(item) for item in items)


def clock_stock_batches(items, maximum_stocks, maximum_bytes):
    batch, size = [], 0
    for item in items:
        reservation = max(16*1024**2, item.input_rows*4096)
        if batch and size + reservation > maximum_bytes:
            yield tuple(batch), size
            batch, size = [], 0
        batch.append(item)
        size += reservation
        if len(batch) == maximum_stocks or size >= maximum_bytes:
            yield tuple(batch), size
            batch, size = [], 0
    if batch:
        yield tuple(batch), size


def worker_failure_context(executor, trace_root):
    exits={str(pid):process.exitcode for pid,process in tuple((executor._processes or {}).items())}
    paths=[trace_root/(pid+'.json') for pid in sorted(exits)]
    traces=[json.loads(path.read_text(encoding='utf-8')) for path in paths if path.is_file()]
    return dict(worker_exitcodes=exits,worker_contexts=traces)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def dates(values, *, formal=False):
    result = tuple(values)
    if (not 1 <= len(result) <= (601 if formal else 3) or result != tuple(sorted(set(result)))
            or any(date.fromisoformat(day).isoformat() != day for day in result)):
        raise ValueError('须按日期升序声明唯一日期；正式日期清单最多 601 日，有界验收最多三日')
    return result


def selected_dates(args):
    values = args.date
    if getattr(args,'date_file',None) is not None:
        if values:
            raise ValueError('显式日期文件不能与逐项日期混用')
        values = json.loads(args.date_file.read_text(encoding='utf-8'))
        if isinstance(values,dict): values=values['dates']
        if not isinstance(values,list) or any(not isinstance(day,str) for day in values):
            raise ValueError('日期文件须为 ISO 日期列表')
    return dates(values or (),formal=getattr(args,'formal_production',False))


def output_limit(args):
    if getattr(args,'incremental_inputs',None) is not None:
        return 12_000_000_000
    return 60_000_000_000 if getattr(args,'formal_production',False) else OUTPUT_LIMIT


def campaign_root(args):
    return args.output.parent if getattr(args,'formal_production',False) and args.output.name in ('A','B') else args.output


def capacity_projection(account,baseline,retained,signed,envelope):
    if not 0<=signed<=min(retained,envelope):
        raise ValueError('签收容量覆盖不能超过实际保留或全期包络')
    return max(account,baseline['baseline_account_bytes']+retained)+(envelope-signed)+sum(
        baseline[name] for name in ('additional_account_reserve_bytes','migration_peak_bytes','fault_reserve_bytes'))


def capacity_page(args,objects,prefix,token=None):
    """同一只读容量页最多请求三次；权限和内容错误直接保留。"""
    started=time.monotonic();request_id=str(time.time_ns());events=[]
    page_size=100 if getattr(args,'formal_production',False) else 1000
    request_timeout=120 if getattr(args,'formal_production',False) else getattr(objects,'timeout',30)
    control=getattr(args,'control',None)
    local=Path(control)/'storage_reads'/(request_id+'.json') if control is not None else None
    def record(outcome):
        value=dict(request_id=request_id,attempt=getattr(args,'attempt',None),
            operation='ListObjectsV2',prefix=prefix,page_size=page_size,request_timeout_seconds=request_timeout,
            token_sha256=hashlib.sha256((token or '').encode()).hexdigest(),
            outcome=outcome,events=events,raw_elapsed_seconds=time.monotonic()-started)
        if local is not None:
            try:durable_json(local,value)
            except OSError as error:value['local_evidence_error']=str(error)
        return value
    for number in range(1,4):
        try:
            prior_timeout=getattr(objects,'timeout',None)
            try:
                objects.timeout=request_timeout
                value=objects.page(prefix,token=token,limit=page_size)
            finally:
                if prior_timeout is None:del objects.timeout
                else:objects.timeout=prior_timeout
        except StorageError as error:
            transient=(error.status in (408,429,500,502,503,504) or
                error.status==0 and error.code in ('TimeoutError','URLError','ConnectionError',
                    'ConnectionResetError','ConnectionAbortedError','RemoteDisconnected','IncompleteRead'))
            retry=transient and number<3
            delay=(1 if number==1 else 4) if retry else 0
            events.append(dict(number=number,epoch=time.time(),status=error.status,code=error.code,
                retry=retry,delay_seconds=delay))
            event=record('retrying' if retry else 'failed')
            print(json.dumps(dict(event='sse_storage_read_retry' if retry else 'sse_storage_read_failed',
                **event)),flush=True)
            if not retry:raise
            time.sleep(delay)
        else:
            if events:record('recovered')
            return value


def formal_capacity(args,account):
    root=campaign_root(args)
    pub=publication()
    baseline=pub.read_json(root/'ACCOUNT_CAPACITY_BASELINE.json')
    if (baseline['content_sha256']!=content_hash({k:v for k,v in baseline.items() if k!='content_sha256'})
            or baseline['account']!='wenjie' or baseline['root']!=str(root)
            or baseline['quota_bytes']!=account['details']['quota']['quota']
            or baseline['runtime_sha256']!=RUNTIME_SHA):
        raise ValueError('正式生产容量基数与账户、根目录或冻结身份不一致')
    objects=client('wenjie');prefix=root.relative_to(MOUNT).as_posix()+'/'
    token=None;inventory={}
    for _ in range(10000):
        page=capacity_page(args,objects,prefix,token)
        inventory.update({row['key']:row for row in page['rows']})
        if page['complete']:break
        token=page['next_token']
    else:raise ValueError('正式生产容量盘点超过有界对象数')
    signed_keys=set()
    for batch in ('A','B'):
        bank=root/batch/'factor-bank'
        bank_prefix=bank.relative_to(MOUNT).as_posix()+'/'
        markers=[key for key in inventory if key.startswith(bank_prefix+'day_receipts/')
            and key.endswith('/model328/COMMIT.json')]
        if not markers:continue
        identity=pub.read_json(bank/'run_identity.json')
        hot=args.hot/'capacity-check'/batch;hot.mkdir(parents=True,exist_ok=True)
        store=ReceiptStore(bank,hot,identity,production_manifest(),publisher=pub)
        for key in markers:
            day=key[len(bank_prefix+'day_receipts/'):].split('/')[0]
            if store.load(day,'model328') is None:continue
            for source in (*SOURCES,'model328'):
                receipt=store.load(day,source)
                for artifact in receipt['artifacts']:
                    artifact_key=Path(artifact['path']).relative_to(MOUNT).as_posix()
                    if not artifact_key.startswith(prefix):raise ValueError('容量签收引用越出本任务根')
                    if artifact_key not in inventory:inventory[artifact_key]=objects.head(artifact_key)
                    signed_keys.add(artifact_key)
    retained=sum(row['bytes'] for row in inventory.values())
    signed=sum(inventory[key]['bytes'] for key in signed_keys)
    projected=capacity_projection(account['size'],baseline,retained,signed,output_limit(args))
    return dict(baseline=baseline,retained_bytes=retained,reusable_signed_artifact_bytes=signed,
        remaining_envelope_bytes=output_limit(args)-signed,conservative_peak_bytes=projected,
        objects=len(inventory),admitted=retained<=output_limit(args) and projected<=baseline['quota_bytes'])


def counter():
    observation = observe_scope_resources()
    root = Path(observation['scope'])
    cpu = dict(line.split() for line in (root/'cpu.stat').read_text().splitlines())
    return dict(clock=business_clock(),cpu_seconds=int(cpu['usage_usec'])/1e6,
        memory_peak_bytes=int((root/'memory.peak').read_text()))


def delta(first):
    last = counter()
    seconds = last['clock']-first['clock']
    return dict(wall_seconds=seconds,cpu_seconds=last['cpu_seconds']-first['cpu_seconds'],
        effective_cores=(last['cpu_seconds']-first['cpu_seconds'])/seconds,
        memory_peak_bytes=last['memory_peak_bytes'])


def revision(expected):
    actual = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    if (actual != expected or subprocess.check_output(['git','branch','--show-current'],cwd=ROOT,text=True).strip() != 'main'
            or subprocess.check_output(['git','diff','--name-only'],cwd=ROOT,text=True).strip()):
        raise ValueError('沪市验收要求已发布目标版本及干净的 main')
    if os.getuid() != 1005:
        raise ValueError('沪市验收仅在 wenjie 执行')
    return actual


class _SSEPublication(ObjectPublication):
    native_parquet_uploads = True
    native_npz_uploads = True
    native_readback_max_bytes = 16 * 1024**2


def publication():
    return _SSEPublication(str(MOUNT),'quota/wenjie',native_control_reads=True)


def stage_parameter(pub,source,target,expected,maximum_bytes=2*1024**2):
    if target.exists():
        if (target.is_symlink() or not target.is_file() or target.stat().st_size>maximum_bytes
                or sha(target)!=expected or pub.readback_sha256(source)!=expected):
            raise ValueError('已暂存参数或其持久保留源身份改变')
        return
    pub.stage_verified(source,target,expected_sha256=expected,maximum_bytes=maximum_bytes)


@contextmanager
def require_bbo_reuse(enabled):
    if not enabled:
        yield
        return
    from unittest.mock import patch
    from algobench import formal_bbo_checkpoint
    load=formal_bbo_checkpoint.load_side
    def required(source,task):
        value=load(source,task)
        if value is None:raise ValueError('指定复用的 BBO 侧断点未被接受；先核对完整依赖身份')
        return value
    with patch.object(formal_bbo_checkpoint,'load_side',required):yield


def save(args, name, value):
    local = args.control/name
    durable_json(local,cleaned(value))
    digest = publish_file(local,args.output/name,object_publication=publication(),prepare_parent=False)
    return dict(path=str(args.output/name),sha256=digest,bytes=local.stat().st_size)


def check_storage(args):
    started=time.monotonic()
    objects = client('wenjie')
    prefix = campaign_root(args).relative_to(MOUNT).as_posix()+'/'
    token,total,count = None,0,0
    for page_number in range(1,(10000 if getattr(args,'formal_production',False) else 20)+1):
        page = capacity_page(args,objects,prefix,token)
        total += sum(row['bytes'] for row in page['rows'])
        count += len(page['rows'])
        if total>output_limit(args) or staging_bytes(args.hot)>HOT_LIMIT:
            raise ValueError('沪市有界验收产物超过预算')
        if page['complete']:
            value=dict(persistent_bytes=total,persistent_objects=count,hot_bytes=staging_bytes(args.hot))
            if getattr(args,'formal_production',False) and getattr(args,'control',None) is not None:
                durable_json(args.control/'storage-capacity.json',dict(**value,complete=True,prefix=prefix,
                    attempt=getattr(args,'attempt',None),pages=page_number,observed_epoch=time.time(),
                    scan_wall_seconds=time.monotonic()-started))
            return value
        token = page['next_token']
    raise ValueError('沪市有界验收对象数超过预期')


def admission_calendar(catalog,selected,document):
    accepted=dates(document['dates'],formal=True)
    requested=document.get('requested_dates')
    partial=(requested is not None and list(dates(requested,formal=True))==list(selected)
        and set(accepted)<=set(requested))
    if ((not set(selected)<=set(accepted) and not partial)
            or not set(accepted)<=set(catalog['days'])
            or requested is not None and not set(requested)<=set(catalog['days'])):
        raise ValueError('候选准入日历未覆盖所选日期或越出已封存阶段输入')
    return dict(dates=list(accepted),members={day:catalog['days'][day]['requested_codes'] for day in accepted})


def trade_side_recovery(path,selected):
    if path is None:return None
    from algobench.sse_trade_side_recovery import validate_policy,DATES
    if not selected or not set(selected)<=set(DATES):
        raise ValueError('成交方向恢复只能用于两个指定日期的独立追加批次')
    raw=Path(path).read_bytes()
    policy=validate_policy(json.loads(raw))
    return dict(path=str(path),sha256=hashlib.sha256(raw).hexdigest(),policy=policy)


def recovered_inputs(items,preflight):
    recovery=preflight.get('trade_side_recovery')
    if recovery is None:return items
    from algobench.sse_trade_side_recovery import recover_stock
    return (recover_stock(item,recovery['policy']) for item in items)


def interval_runtime_reference(pub, complete_path, expected_sha, selected):
    frozen, digest = pub.read_json(complete_path, with_sha256=True)
    if (digest != expected_sha
            or frozen.get('schema_version') != 'sse-public340-calibration-complete-v1'
            or frozen.get('content_sha256') != content_hash({k: v for k, v in frozen.items() if k != 'content_sha256'})
            or frozen.get('timing_only') is not True or frozen.get('acceptance', {}).get('passed') is not True
            or not set(selected) <= set(frozen['dates'])):
        raise ValueError('区间定参完成凭证、样本日期或用途不符')
    upstream = frozen.get('engineering_kernel_used_for_second_pass')
    if upstream is not None:
        identity = pub.read_json(complete_path.parent / 'run_identity.json')
        identity_sha = content_hash({k: v for k, v in identity.items() if k != 'content_sha256'})
        if (identity.get('content_sha256') != identity_sha or frozen['identity_sha256'] != identity_sha
                or identity.get('timing_only') is not True or identity.get('dates') != frozen['dates']
                or identity.get('fixed_f40_inputs') != upstream or identity.get('engineering_kernel') != upstream):
            raise ValueError('区间定参使用的工程参数未绑定固定上游和 F40 阶段输入')
    reference = frozen['runtime']
    runtime = Path(reference['path'])
    if runtime != complete_path.parent / 'runtime_parameters.json':
        raise ValueError('区间参数包与完成凭证目录不一致')
    return runtime, reference['sha256'], upstream


def prepare(args):
    revision(args.expected_revision)
    selected = selected_dates(args)
    recovery=trade_side_recovery(getattr(args,'trade_side_recovery',None),selected)
    args.control.mkdir(parents=True,exist_ok=True)
    args.hot.mkdir(parents=True,exist_ok=True)
    objects = client('wenjie')
    account,system = objects.account(),quota()
    capacity=formal_capacity(args,account) if getattr(args,'formal_production',False) else None
    peak = (capacity['conservative_peak_bytes'] if capacity else
        account['size']+110_000_000_000+output_limit(args)+HOT_LIMIT+64_000_000_000)
    if (peak > account['details']['quota']['quota']
            or capacity is not None and not capacity['admitted']
            or system['available_bytes'] < SYSTEM_FREE_RESERVE_BYTES+600*1024**2):
        raise ValueError('沪市有界验收容量准入不通过')
    pub = publication()
    incremental = getattr(args,'incremental_inputs',None)
    incremental_value = None
    additional_stock_metadata = None
    if incremental is None:
        catalog,catalog_sha = pub.read_json(PHASE_ROOT/'catalog.json',with_sha256=True)
        if catalog_sha != CATALOG_SHA or len(catalog['days']) != 601:
            raise ValueError('沪市 H1 阶段码与股票池来源改变')
        if sum(len(row['requested_codes']) for row in catalog['days'].values()) != 1370521:
            raise ValueError('沪市全期股票日数改变')
    else:
        from algobench.formal_sse_incremental import validate_inputs
        incremental_value,incremental_sha = pub.read_json(incremental,with_sha256=True)
        validate_inputs(incremental_value,runtime_sha256=RUNTIME_SHA,
            scope_sha256=production_manifest()['scope_sha256'])
        catalog = incremental_value['phase_catalog']
        catalog_sha = incremental_value['phase_catalog_reference']['sha256']
        retained_catalog,retained_catalog_sha=pub.read_json(
            Path(incremental_value['phase_catalog_reference']['path']),with_sha256=True)
        if retained_catalog_sha != catalog_sha or retained_catalog != catalog:
            raise ValueError('增量阶段目录原字节改变')
        additional_stock_metadata = incremental_value['additional_stock_metadata']
    if not set(selected)<=set(catalog['days']):
        raise ValueError('显式日期超出已签收输入日历')
    members = {day:catalog['days'][day]['requested_codes'] for day in selected}
    source_dir = args.control/'parameters'
    source_dir.mkdir(exist_ok=True)
    local = source_dir/'runtime_parameters.json'
    interval_probe = getattr(args,'command',None)=='interval-stock'
    runtime_source, runtime_sha = RUNTIME_ROOT/local.name, RUNTIME_SHA
    fixed_interval_upstream = None
    if interval_probe:
        runtime_source, runtime_sha, fixed_interval_upstream = interval_runtime_reference(pub, args.interval_complete,
            args.interval_complete_sha256, selected)
    stage_parameter(pub,runtime_source,local,runtime_sha)
    runtime = json.loads(local.read_text(encoding='utf-8'))
    sources = {}
    for name,reference in runtime['source_files'].items():
        target = source_dir/(name+'.json')
        stage_parameter(pub,reference['path'],target,reference['sha256'])
        sources[reference['sha256']] = str(target)
    with local_parameter_sources(sources):
        validate_sse_runtime(runtime,timing_only=interval_probe)
        acceptance = verify_sse_resolvers(runtime,members,timing_only=interval_probe,
            additional_stock_metadata=additional_stock_metadata)
    resources = json.loads(args.resource_config.read_text(encoding='utf-8'))
    if getattr(args,'production_post_quote_projection',False):
        resources['post_quote_projection']=True
    resource_profile=deepcopy(resources)
    if getattr(args,'bbo_checkpoint_root',None) is not None and not getattr(args,'bbo_side_checkpoints',False):
        raise ValueError('指定 BBO 断点来源时须启用 --bbo-side-checkpoints')
    if getattr(args,'f40_cache_root',None):
        resources['f40_cache_roots']=[str(path.resolve()) for path in args.f40_cache_root]
    stock_results={}
    for root in getattr(args,'stock_result_root',None) or ():
        index=pub.read_json(root/'stock_results/index.json')
        for key,reference in index['stocks'].items():
            if key in stock_results and stock_results[key]!=reference:
                raise ValueError('重复股票结果来源身份冲突')
            stock_results[key]=reference
    tail_inventory=None
    if getattr(args,'tail_inventory',None) is not None:
        document,digest=pub.read_json(args.tail_inventory,with_sha256=True)
        if (document['dates']!=sorted(catalog['days'])
                or document['stock_days']!=sum(len(row['requested_codes']) for row in catalog['days'].values())):
            raise ValueError('尾部名单与已签收输入日历不一致')
        tail_inventory=dict(path=str(args.tail_inventory),sha256=digest,
            stocks={row['date']+'/'+row['code']:row for row in document['tails']})
    if getattr(args,'bbo_side_checkpoints',False):
        checkpoint_root=getattr(args,'bbo_checkpoint_root',None) or args.output/'bbo-side-checkpoints'
        if (not checkpoint_root.is_absolute() or '..' in checkpoint_root.parts
                or not checkpoint_root.is_relative_to(MOUNT/'outputs/sirui')):
            raise ValueError('BBO 完整侧断点要求本账户已声明的持久结果目录')
        resources['production_pair_sharding'].update(bbo_checkpoint_root=str(checkpoint_root),
            bbo_checkpoint_scratch=str(args.hot/'bbo-side-checkpoints'),
            bbo_checkpoint_contract=content_hash(dict(runtime=runtime_sha,scope=production_manifest()['scope_sha256'])))
    if getattr(args,'bbo_native_build',None) is not None:
        resources['production_pair_sharding']['bbo_native_build_manifest'] = str(args.bbo_native_build)
    if getattr(args,'bbo_shared_assignment',False):
        resources['production_pair_sharding']['bbo_shared_sparse_assignment'] = True
    from algobench.formal_model328_sources import resource_settings
    resource_settings(resources)
    from algobench.formal_array_native import array_native_identity
    native_arrays = array_native_identity(resources)
    if native_arrays and getattr(args,'formal_production',False):
        raise ValueError('共用原生数组须先通过沪市有界验收')
    native_bbo = None
    from algobench.formal_calibration_assignment_native import load_calibration_assignment, preferred_assignment_build
    assignment = preferred_assignment_build(getattr(args,'f40_assignment_build',None))
    assignment_library = None if assignment is None else load_calibration_assignment(str(assignment.resolve()))
    if resources['production_pair_sharding'].get('bbo_shared_sparse_assignment') and (
            assignment_library is None or not assignment_library.shared_f40):
        raise ValueError('BBO 共用稀疏指派需要已核验的 F40 构建')
    if resources.get('f40_grouped_assignment') and (
            assignment_library is None or not assignment_library.certified_reverse):
        raise ValueError('F40 分组指派需要已核验的原生匹配证书接口')
    native_f40 = None if assignment_library is None else dict(path=str(assignment.resolve()),
        identity=assignment_library.identity)
    exact_object = getattr(args,'exact_object_build',None)
    native_exact_object = None
    if exact_object is not None:
        from algobench.formal_exactness_native import load_exact_object_library
        path = str(exact_object.resolve(strict=True))
        native_exact_object = dict(path=path, identity=load_exact_object_library(path).identity)
    if resources['production_pair_sharding'].get('bbo_native_build_manifest'):
        from algobench.formal_pair_native import NativePairLibrary
        path = resources['production_pair_sharding']['bbo_native_build_manifest']
        native_bbo = dict(path=path,identity=NativePairLibrary(path).identity)
    workload = pub.read_json(MOUNT/'outputs/sirui/sse-h2-h3-speed-20261027/workload.json')
    value = dict(schema_version='sse-public340-preflight-v1',revision=args.expected_revision,
        dates=list(selected),members=members,phases={day:catalog['days'][day] for day in selected},
        phase_catalog_sha256=catalog_sha,runtime_path=str(local),runtime_sha256=runtime_sha,sources=sources,
        resources=resources,resource_config_sha256=sha(args.resource_config),resolver_acceptance=acceptance,native_bbo=native_bbo,
        resource_profile=resource_profile, **({'native_f40_assignment':native_f40} if native_f40 else {}),
        manifest=production_manifest(),stock_results=stock_results,tail_inventory=tail_inventory,
        formal_production=getattr(args,'formal_production',False),
        workload={k:v for k,v in workload.items() if k in ('proxy','days','full_proxy_total')},
        storage=dict(account_bytes=account['size'],conservative_peak_bytes=peak,quota=account['details']['quota']['quota'],
            campaign_capacity=capacity,
            system=system,retained_limit=output_limit(args),hot_limit=HOT_LIMIT),raw_three_tables_persisted=False)
    prepared_mysql = getattr(args,'prepared_mysql',None)
    if prepared_mysql is not None:
        from snapshot.native_doris_prepared import prepared_mysql_identity
        resources['prepared_mysql'] = prepared_mysql_identity(prepared_mysql)
    stock_stream_build = getattr(args,'native_stock_pair_build',None)
    if stock_stream_build is not None:
        from algobench.formal_sse_pair_dispatch import stock_stream_identity
        resources['native_stock_pair_stream'] = stock_stream_identity(stock_stream_build)
    if getattr(args,'share_day_clock_input',False):
        resources['shared_day_input_limit_bytes'] = SHARED_DAY_INPUT_LIMIT
    clock_workers = getattr(args,'clock_finalize_workers',1)
    if clock_workers != 1:
        resources['clock_finalize_workers'] = clock_workers
    clock_stock_batch_size = getattr(args, 'clock_stock_batch_size', 1)
    if clock_stock_batch_size != 1:
        resources['clock_stock_batch_size'] = clock_stock_batch_size
    if getattr(args, 'overlap_clock_publication', False):
        resources['overlap_clock_publication'] = True
    source_workers = getattr(args, 'source_publication_workers', 1)
    if source_workers != 1:
        resources['source_publication_workers'] = source_workers
    cancel_phase_library = getattr(args,'cancel_phase_library',None)
    if cancel_phase_library is not None:
        from algobench.formal_cancel_phase_native import load_cancel_phase_reducer
        library = cancel_phase_library.resolve(strict=True)
        value['native_cancel_phase'] = dict(path=str(library),binary_sha256=sha(library))
        load_cancel_phase_reducer(**value['native_cancel_phase'])
    if recovery is not None:value['trade_side_recovery']=recovery
    if native_exact_object is not None:value['native_exact_object']=native_exact_object
    if native_arrays is not None:value['native_arrays']=native_arrays
    from algobench.formal_sse_order_ledger_native import order_ledger_build
    order_ledger = order_ledger_build()
    if order_ledger is not None:
        value['native_order_ledger']=order_ledger[1]
    if interval_probe:
        value['interval_calibration']=dict(path=str(args.interval_complete),sha256=args.interval_complete_sha256)
        if fixed_interval_upstream is not None:
            value['interval_calibration']['fixed_upstream_sha256'] = fixed_interval_upstream
    if getattr(args,'clock_root',None) is not None:
        value['shared_clock_root']=str(clock_root(args))
    if incremental_value is not None:
        from algobench.formal_sse_incremental import additional_metadata
        all_members = {day:entry['requested_codes'] for day,entry in catalog['days'].items()}
        if additional_metadata(runtime,all_members) != additional_stock_metadata:
            raise ValueError('增量新上市证券元数据与股票池不一致')
        value.update(incremental_inputs=dict(path=str(incremental),sha256=incremental_sha),
            phase_root=incremental_value['phase_root'],additional_stock_metadata=additional_stock_metadata)
    if getattr(args,'daily_method_audit',False):
        value['daily_method_audit']=True
    admission=getattr(args,'admission_inventory',None)
    if admission is not None:
        from build_sse_admission_inventory import validate_inventory
        document,digest=pub.read_json(admission,with_sha256=True)
        validate_inventory(document,dict(value,**admission_calendar(catalog,selected,document)))
        value['admission_inventory']=dict(path=str(admission),sha256=digest,
            day_references=dict(document['day_references']))
    compatibility=getattr(args,'execution_compatibility',None)
    if compatibility is not None:
        _,digest=pub.read_json(compatibility,with_sha256=True)
        value['execution_compatibility']=dict(path=str(compatibility),sha256=digest)
        validate_execution_compatibility(value)
    value['content_sha256'] = content_hash(value)
    save(args,Path('preflight.json'),value)
    print(json.dumps(dict(event='sse_prepared',dates=selected,stock_days=sum(map(len,members.values())),
        runtime_sha256=runtime_sha,resources_sha256=sha(args.resource_config))),flush=True)
    return value


def load_preflight(args):
    value = json.loads((args.control/'preflight.json').read_text(encoding='utf-8'))
    if value.get('interval_calibration'):
        raise ValueError('区间参数的单股核对须通过 interval-stock 重新核验完成凭证')
    if (value['content_sha256'] != content_hash({k:v for k,v in value.items() if k != 'content_sha256'})
            or value['revision'] != args.expected_revision or sha(value['runtime_path']) != value['runtime_sha256']
            or sha(args.resource_config) != value['resource_config_sha256']):
        raise ValueError('沪市验收输入身份改变')
    recovery_path=getattr(args,'trade_side_recovery',None)
    if recovery_path is not None or value.get('trade_side_recovery'):
        if trade_side_recovery(recovery_path,value['dates'])!=value.get('trade_side_recovery'):
            raise ValueError('成交方向恢复政策与预检不一致')
    if bool(value.get('formal_production'))!=bool(getattr(args,'formal_production',False)):
        raise ValueError('正式生产用途与 preflight 不一致')
    if bool(value.get('daily_method_audit')) != bool(getattr(args,'daily_method_audit',False)):
        raise ValueError('逐日方法审计要求与预检不一致')
    if bool(value['resources'].get('post_quote_projection')) != bool(getattr(args,'production_post_quote_projection',False)):
        raise ValueError('盘口后态列投影与预检不一致')
    if value['resources'].get('clock_finalize_workers',1) != getattr(args,'clock_finalize_workers',1):
        raise ValueError('频道时钟发布工位数与预检不一致')
    if value['resources'].get('clock_stock_batch_size', 1) != getattr(args, 'clock_stock_batch_size', 1):
        raise ValueError('逐股建钟批大小与预检不一致')
    if bool(value['resources'].get('overlap_clock_publication')) != getattr(args, 'overlap_clock_publication', False):
        raise ValueError('建钟发布并行方式与预检不一致')
    if value['resources'].get('source_publication_workers', 1) != getattr(args, 'source_publication_workers', 1):
        raise ValueError('因子来源发布工位数与预检不一致')
    requested_driver = getattr(args,'prepared_mysql',None)
    if requested_driver is not None and str(requested_driver.resolve(strict=True)) != value['resources'].get('prepared_mysql',{}).get('path'):
        raise ValueError('Doris 预处理客户端与预检不一致')
    requested_clock=getattr(args,'clock_root',None)
    admission=value.get('admission_inventory')
    if str(getattr(args,'admission_inventory',None))!=str((admission or {}).get('path')):
        raise ValueError('候选准入清单与预检不一致')
    if admission and publication().readback_sha256(Path(admission['path']))!=admission['sha256']:
        raise ValueError('候选准入清单原字节改变')
    if ((str(clock_root(args)) if requested_clock is not None else None)!=value.get('shared_clock_root')):
        raise ValueError('共享频道时钟目录与预检不一致')
    requested_native=getattr(args,'bbo_native_build',None)
    frozen_assignment = value.get('native_f40_assignment')
    explicit_assignment = getattr(args,'f40_assignment_build',None)
    if explicit_assignment and str(explicit_assignment.resolve()) != (frozen_assignment or {}).get('path'):
        raise ValueError('F40 assignment differs from the signed production preflight')
    if frozen_assignment:
        from algobench.formal_calibration_assignment_native import load_calibration_assignment
        if load_calibration_assignment(frozen_assignment['path']).identity != frozen_assignment['identity']:
            raise ValueError('F40 assignment build differs from the signed production preflight')
    frozen_exact_object = value.get('native_exact_object')
    requested_exact_object = getattr(args,'exact_object_build',None)
    if requested_exact_object is not None and str(requested_exact_object.resolve()) != (frozen_exact_object or {}).get('path'):
        raise ValueError('对象哈希构建与已冻结预检不一致')
    if frozen_exact_object:
        from algobench.formal_exactness_native import load_exact_object_library
        if load_exact_object_library(frozen_exact_object['path']).identity != frozen_exact_object['identity']:
            raise ValueError('对象哈希构建身份改变')
    from algobench.formal_array_native import array_native_identity
    if array_native_identity(value['resources']) != value.get('native_arrays'):
        raise ValueError('原生数组构建与已冻结预检不一致')
    frozen_cancel_phase = value.get('native_cancel_phase')
    requested_cancel_phase = getattr(args,'cancel_phase_library',None)
    if requested_cancel_phase is not None and str(requested_cancel_phase.resolve()) != (frozen_cancel_phase or {}).get('path'):
        raise ValueError('撤单相位库与已冻结预检不一致')
    if frozen_cancel_phase:
        from algobench.formal_cancel_phase_native import load_cancel_phase_reducer
        load_cancel_phase_reducer(**frozen_cancel_phase)
    stock_stream = value['resources'].get('native_stock_pair_stream')
    requested_stock_stream = getattr(args,'native_stock_pair_build',None)
    if requested_stock_stream is not None and str(requested_stock_stream.resolve()) != (stock_stream or {}).get('path'):
        raise ValueError('原生逐股配对库与已冻结预检不一致')
    if stock_stream is not None:
        from algobench.formal_sse_pair_dispatch import stock_stream_identity
        if stock_stream_identity(stock_stream['path']) != stock_stream:
            raise ValueError('沪市原生逐股配对构建身份改变')
    day_input_limit = value['resources'].get('shared_day_input_limit_bytes')
    if day_input_limit not in (None,SHARED_DAY_INPUT_LIMIT) or (getattr(args,'share_day_clock_input',False) and day_input_limit is None):
        raise ValueError('行情共享预算与已冻结预检不一致')
    from algobench.formal_sse_order_ledger_native import order_ledger_build
    order_ledger = order_ledger_build()
    if (None if order_ledger is None else order_ledger[1]) != value.get('native_order_ledger'):
        raise ValueError('沪市盘口重放构建与已冻结预检不一致')
    if requested_native is not None and str(requested_native)!=((value.get('native_bbo') or {}).get('path')):
        raise ValueError('BBO 原生构建与已冻结 preflight 不一致')
    if getattr(args,'bbo_shared_assignment',False) and not value['resources']['production_pair_sharding'].get('bbo_shared_sparse_assignment'):
        raise ValueError('BBO 共用稀疏指派未在 preflight 启用')
    requested_f40=getattr(args,'f40_cache_root',None)
    if requested_f40 and [str(path.resolve()) for path in requested_f40]!=value['resources'].get('f40_cache_roots',[]):
        raise ValueError('F40 缓存来源与已冻结 preflight 不一致')
    requested_compatibility=getattr(args,'execution_compatibility',None)
    if requested_compatibility is not None and str(requested_compatibility)!=(value.get('execution_compatibility') or {}).get('path'):
        raise ValueError('执行兼容凭证与已冻结 preflight 不一致')
    if getattr(args,'bbo_side_checkpoints',False) and not value['resources']['production_pair_sharding'].get('bbo_checkpoint_root'):
        raise ValueError('BBO 断点未在 preflight 启用')
    requested_checkpoints=getattr(args,'bbo_checkpoint_root',None)
    if requested_checkpoints is not None and str(requested_checkpoints)!=value['resources']['production_pair_sharding'].get('bbo_checkpoint_root'):
        raise ValueError('BBO 断点来源与已冻结 preflight 不一致')
    if value.get('native_bbo'):
        from algobench.formal_pair_native import NativePairLibrary
        native = value['native_bbo']
        if NativePairLibrary(native['path']).identity != native['identity']:
            raise ValueError('沪市原生 BBO 构建身份改变')
    if value.get('execution_compatibility'):
        validate_execution_compatibility(value)
    requested_incremental=getattr(args,'incremental_inputs',None)
    if requested_incremental is not None or value.get('incremental_inputs'):
        reference=value.get('incremental_inputs') or {}
        if str(requested_incremental)!=reference.get('path'):
            raise ValueError('增量输入来源与预检不一致')
        document,digest=publication().read_json(requested_incremental,with_sha256=True)
        if digest!=reference['sha256']:
            raise ValueError('已签收增量输入原字节改变')
        from algobench.formal_sse_incremental import validate_inputs
        validate_inputs(document,runtime_sha256=value['runtime_sha256'],
            scope_sha256=value['manifest']['scope_sha256'])
        if (document['additional_stock_metadata']!=value['additional_stock_metadata']
                or document['phase_root']!=value['phase_root']):
            raise ValueError('增量元数据或阶段来源改变')
    return value


def clock_root(args):
    requested=getattr(args,'clock_root',None)
    if requested is None:return args.hot/'clocks'
    root=Path(requested).resolve()
    if (getattr(args,'command',None) not in ('prepare','stock') or not Path(requested).is_absolute()
            or root.name!='clocks' or not root.is_relative_to(args.hot.resolve().parent)):
        raise ValueError('单股共享时钟必须位于同一任务热根内，正式日使用自身时钟')
    return root


def expected_equity_channels(day):
    return set(range(1001,1009)) if day >= '2026-09-21' else set(range(1,7))


def validate_equity_channels(day, channels):
    expected=expected_equity_channels(day)
    observed={int(channel) for channel in channels}
    if observed!=expected:
        raise ValueError(f'沪市完整上下文频道不符：date={day},expected={sorted(expected)},observed={sorted(observed)}')


def clock_worker_map(shared, workers, function, items):
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import nullcontext
    with shared.publication(workers) if shared else nullcontext():
        if workers == 1:
            return list(map(function, items))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            return list(executor.map(function, items))


def publish_clock_entry(target, output, expected_sha256):
    started = time.perf_counter()
    pub = publication()
    publish_file(target, output / target.name, expected_sha256=expected_sha256,
        object_publication=pub, prepare_parent=False)
    sidecar = target.with_suffix('.npz.json')
    publish_file(sidecar, output / sidecar.name, object_publication=pub, prepare_parent=False)
    return time.perf_counter() - started


def publish_clock_entries(output, directory, entries, shared, workers):
    def publish(item):
        channel, entry = item
        return channel, publish_clock_entry(directory / entry['name'], output, entry['sha256'])

    return dict(clock_worker_map(shared, workers, publish, entries.items()))


def ensure_clock(args, preflight, day, shared=None, *, stock_inputs=None, on_local_clock=None):
    directory = clock_root(args)/day
    path = directory/'clock.json'
    pending = directory/'clock-publication-pending.json'
    resources = preflight.get('resources', {})
    workers = resources.get('clock_finalize_workers', 1)
    if not path.exists() and preflight.get('admission_inventory'):
        from build_sse_admission_inventory import read_day
        from inspect_sse_factor_admission import restore_clock
        from types import SimpleNamespace
        descriptor=read_day(preflight,day)
        retained=Path(descriptor['clock']['path'])
        restore_clock(SimpleNamespace(output=retained.parents[2],hot=directory.parent.parent),day,descriptor['clock'])
    if path.exists():
        proof = json.loads(path.read_text(encoding='utf-8'))
        if proof['date']!=day:raise ValueError('频道时钟日期不一致')
        if proof.get('trade_side_recovery')!=preflight.get('trade_side_recovery'):
            raise ValueError('频道时钟与成交方向恢复政策不一致')
        validate_equity_channels(day,proof['indices'])
        for entry in proof['indices'].values():
            ChannelSequenceIndex.load(directory/entry['name'],expected_clock=EQUITY_CLOCK,
                expected_identity=entry['identity'])
        if pending.exists():
            if getattr(args,'clock_root',None) is not None:
                raise ValueError('共享时钟须先完成原输出目录的持久签收')
            output = args.output/'clocks'/day
            started = time.perf_counter()
            timings = publish_clock_entries(output, directory, proof['indices'], shared, workers)
            proof['phases']['resumed_publication_seconds'] = time.perf_counter() - started
            for channel, seconds in timings.items():
                proof['phases']['channels'][channel]['publish_seconds'] = seconds
            durable_json(path,proof)
            publish_file(path,output/path.name,object_publication=publication(),prepare_parent=False)
            pending.unlink()
        return proof
    if getattr(args,'clock_root',None) is not None:
        raise ValueError('共享时钟须由完整日期描述符先行验收，单股入口不重建')
    output = args.output/'clocks'/day
    directory.mkdir(parents=True,exist_ok=True)
    stream = StreamingEquityClock(day)
    telemetry = []
    sample = counter()
    own_cpu = time.process_time()
    started = time.perf_counter()
    base = context_plan(day)
    retain_stocks = set(preflight['members'][day]) if stock_inputs is not None else set()
    retained_bytes = 0
    if stock_inputs is not None and not retain_stocks.issubset(base.codes):
        raise ValueError('沪市评分股票超出频道时钟的取数范围')
    columns=FIELDS if stock_inputs is not None or preflight.get('trade_side_recovery') else clock_columns()
    plan = QueryPlan.for_research(day,base.codes,tables=tuple(FIELDS),columns_by_table=columns,
        data_time_upper_bound=day+' 09:35:00')
    transport = stock_transport(preflight) if stock_inputs is not None else {}
    from contextlib import nullcontext
    from snapshot.scheduler import _payload_retained_bytes

    def clock_items():
        nonlocal retained_bytes
        items=iter_raw_day_by_code(plan,arrow_threads=4,group_arrow_pages=True,
            telemetry_sink=lambda row:telemetry.append(asdict(row)),**transport)
        for item in recovered_inputs(items,preflight):
            if item.code in retain_stocks:
                if item.code in stock_inputs:
                    raise ValueError('沪市共用行情中有重复股票')
                retained_bytes += _payload_retained_bytes((item.order,item.trade,item.cancel))
                if retained_bytes>preflight['resources']['shared_day_input_limit_bytes']:
                    raise MemoryError('沪市共用行情超过当日内存预算')
                stock_inputs[item.code] = item
            if item.input_rows:
                yield item

    stock_tasks = 0
    with shared.extraction(4) if shared else nullcontext():
        if shared is None:
            for item in clock_items():
                stream.consume(item)
                stock_tasks += 1
        else:
            parts = []
            target_stocks = resources.get('clock_stock_batch_size', 1)
            target_bytes = min(CLOCK_STOCK_BATCH_BYTES, shared.dispatch_memory_bytes or CLOCK_STOCK_BATCH_BYTES)
            for batch, size in clock_stock_batches(clock_items(), target_stocks, target_bytes):
                while (future := shared.try_submit(size, observed_stock_clock_batch, batch)) is None:
                    shared.wait_change()
                parts.append(future)
            for part in parts:
                for index in part.result():
                    stream.merge(index)
            stock_tasks = len(parts)
    collected = time.perf_counter()
    clocks,proof = stream.finish()
    merged = time.perf_counter()
    validate_equity_channels(day,clocks)
    def serialize_clock(item):
        channel, clock = item
        target = directory/f'equity-{day}-channel-{channel}.npz'
        serialize_started = time.perf_counter()
        clock.save(target, compression_level=1,
                   encode_deltas=resources.get('clock_delta_encoding', False))
        entry = dict(name=target.name,sha256=sha(target),identity=clock.identity)
        timings = dict(serialize_seconds=time.perf_counter()-serialize_started)
        if on_local_clock is None:
            timings['publish_seconds'] = publish_clock_entry(target,output,entry['sha256'])
        return str(channel), entry, timings

    staged = clock_worker_map(shared, workers, serialize_clock, clocks.items())
    entries = {channel:entry for channel,entry,_ in staged}
    channel_phases = {channel:timing for channel,_,timing in staged}
    proof.update(indices=entries,queries=telemetry,
        phases=dict(collect_seconds=collected-started,merge_seconds=merged-collected,
            workers=workers,channels=channel_phases,stock_tasks=stock_tasks))
    if preflight.get('trade_side_recovery'):
        proof['trade_side_recovery']=preflight['trade_side_recovery']
    if stock_inputs is not None:
        if set(stock_inputs)!=retain_stocks:
            raise ValueError('频道时钟取数未覆盖全部评分股票')
        proof['retained_stock_input']=dict(stocks=len(stock_inputs),bytes=retained_bytes)
    if on_local_clock is not None:
        ready = time.perf_counter()
        proof['phases']['local_clock_ready_seconds'] = ready - started
        proof.update(measurement=delta(sample),coordinator_cpu_seconds=time.process_time()-own_cpu)
        durable_json(pending, dict(date=day))
        durable_json(path,proof)
        on_local_clock(proof.copy())
        publication_seconds = publish_clock_entries(output, directory, entries, shared, workers)
        for channel, seconds in publication_seconds.items():
            channel_phases[channel]['publish_seconds'] = seconds
    proof.update(measurement=delta(sample),coordinator_cpu_seconds=time.process_time()-own_cpu)
    proof['phases']['serialize_publish_seconds'] = time.perf_counter() - merged
    durable_json(path,proof)
    publish_file(path,output/path.name,object_publication=publication(),prepare_parent=False)
    if pending.exists():
        pending.unlink()
    print(json.dumps(dict(event='sse_clock_ready',date=day,**proof['measurement'])),flush=True)
    return proof


def read_stocks(day, codes, telemetry, *, priority_codes=(), popen_factory=None):
    plan = stock_plan(day,codes,priority_codes=priority_codes)
    options=dict(popen_factory=popen_factory) if popen_factory is not None else {}
    return iter_raw_day_by_code(plan,arrow_threads=4,group_arrow_pages=True,
        telemetry_sink=lambda row:telemetry.append(asdict(row)),**options)


def stock_transport(preflight):
    prepared = preflight.get('resources',{}).get('prepared_mysql')
    if prepared is None:
        return {}
    from snapshot.native_doris_prepared import prepared_mysql_factory
    return dict(popen_factory=prepared_mysql_factory(prepared['path'],expected_sha256=prepared['sha256']))


def stock_plan(day, codes, *, priority_codes=()):
    return QueryPlan.for_research(day,codes,tables=tuple(FIELDS),columns_by_table=FIELDS,
        data_time_upper_bound=day+' 09:35:00',range_priority_codes=priority_codes)


@dataclass(frozen=True)
class ProductionStockInput(CodeDayInput):
    phase: object = None
    compute_bytes: int = 0
    post_quote_projection: bool = False


def consume_production_stock(item):
    return ConsumerOutput(payload=observed_score_stock(item,item.phase))


def stock_stream_reservation(resources, input_rows):
    stream=resources.get('native_stock_pair_stream')
    return stream['memory_reservation_bytes'] if stream is not None and input_rows<=stream['max_input_rows'] else 0


def collect_stock_rows(preflight, shared, day, codes, phases, clock, queries, tail, *, stock_inputs=None):
    """共享深市堆回填、大任务许可和有界逐股消费，不改变沪市评分输入。"""
    from algobench.formal_model328_sources import resource_settings
    resources=preflight['resources']
    settings=resource_settings(resources)
    settings=replace(settings,streaming_priority_lookahead=settings.compute_queue_depth)
    priority=sorted(codes,key=lambda code:(-clock.get('stock_rows',{}).get(code,0),code))[:16]
    from build_sse_admission_inventory import read_day as read_admission_day,validate_stock
    descriptor=read_admission_day(preflight,day)
    described={row['code']:row for row in descriptor['stocks']} if descriptor else {}
    cached=[]
    transport=stock_transport(preflight)
    def loader(plan, **kwargs):
        if stock_inputs is None:
            items = recovered_inputs(read_stocks(day,codes,queries,priority_codes=priority,**transport),preflight)
        else:
            rest = sorted(set(codes)-set(priority),key=lambda code:(-stock_inputs[code].input_rows,code))
            items = (stock_inputs.pop(code) for code in (*priority,*rest))
        for item in items:
            if descriptor:validate_stock(item,phases[item.code],described[item.code])
            restored=accepted_stock_result(preflight,item,phases[item.code])
            if restored is not None:
                cached.append(restored)
            elif not item.input_rows:
                cached.append(dict(date=day,code=item.code,input_rows=0,values=np.full(340,np.nan),
                    status='excluded' if phases[item.code].excluded else 'no_evidence',
                    wall_seconds=0.,cpu_seconds=0.,audit=None))
            else:
                yield item
    def prepare(item):
        size=max(64*1024**2,item.input_rows*settings.streaming_memory_bytes_per_input_row)
        known=((preflight.get('tail_inventory') or {}).get('stocks') or {}).get(day+'/'+item.code)
        if descriptor:known=described[item.code]
        if known:
            size=max(size,known.get('reserved_peak_bytes',0),
                item.input_rows*settings.streaming_memory_bytes_per_input_row+
                40*known.get('f40_maximum_side_edges',0)+4*1024**3)
        size += stock_stream_reservation(resources,item.input_rows)
        return ProductionStockInput(date=item.date,code=item.code,order=item.order,trade=item.trade,
            cancel=item.cancel,channel_closure_evidence=getattr(item,'channel_closure_evidence',None),
            phase=phases[item.code],compute_bytes=size,post_quote_projection=resources.get('post_quote_projection',False))
    scheduler=DailyScheduler(settings,streaming_loader=loader,shared_compute=shared,
        streaming_input_factory=prepare,streaming_memory_estimator=lambda item:item.compute_bytes,
        streaming_buffer_limit_bytes=resources.get('raw_parent_buffer_limit_bytes',256*1024**2))
    scheduler.register('public340',consume_production_stock)
    result=scheduler._consume_code_stream(stock_plan(day,codes,priority_codes=priority),
        compute_executor=shared,admission=shared,on_tail=tail,failure_path=None,progress_path=None)
    records=result.consume.records
    failed=[row for row in records if row.status!='done']
    if failed:
        raise RuntimeError('沪市股票日计算失败：'+str([(row.code,row.status,row.error) for row in failed]))
    rows=cached+[row.payload for row in records]
    measured={key:getattr(result.consume,key) for key in (
        'submitted_stock_frames','completed_stock_frames_released','max_compute_tasks_in_flight',
        'max_busy_workers','raw_day_parent_retained_bytes_peak','raw_day_parent_retained_bytes_current',
        'scheduler_queue_fill_seconds','scheduler_initial_queue_fill_seconds')}
    measured.update(extraction_seconds=result.extraction_seconds,compute_seconds=result.compute_seconds,
        priority_codes=priority,raw_parent_buffer_limit_bytes=scheduler.streaming_buffer_limit_bytes)
    shards=resources.get('production_pair_sharding',{})
    if shards.get('enabled'):
        measured['heavy_stock_workers'] = [dict(code=row.code,input_rows=row.input_rows,
            started_at=row.worker_started_at,finished_at=row.worker_finished_at,queue_wait=row.queue_wait,
            peak_process_rss_bytes=row.peak_rss_bytes)
            for row in records if row.input_rows>=shards['minimum_input_rows']]
    if resources.get('native_stock_pair_stream'):
        measured['native_pair_stream_stocks']=sum(row.get('native_pair_stream_used',False) for row in rows)
    if stock_inputs is not None:
        if stock_inputs:
            raise ValueError('沪市共用行情未完成所有股票的所有权转移')
        measured['retained_stock_input']=clock['retained_stock_input']
    return rows,measured


def accepted_stock_reference(args,preflight,day,code):
    pub = publication()
    root = args.stock_baseline_output/'factor-bank'
    identity = pub.read_json(root/'run_identity.json')
    if (identity.get('runtime_sha256')!=preflight['runtime_sha256']
            or identity.get('scope_sha256')!=preflight['manifest']['scope_sha256']):
        raise ValueError('单股已签收基准与当前沪市参数或范围不一致')
    store = ReceiptStore(root,args.hot/'baseline-reference',identity,preflight['manifest'],publisher=pub)
    store.hot_root.mkdir(parents=True,exist_ok=True)
    receipt = store.load(day,'model328')
    if receipt is None:
        raise ValueError('单股基准缺少完整日签收')
    artifact = next(row for row in receipt['artifacts'] if row['role']=='panel')
    panel = source_panel_frame(store,artifact)
    selected = panel.loc[panel.code.astype(str)==code]
    stocks = [row for row in store.read_json(Path('stock_diagnostics')/(day+'.json'))['stocks'] if row['code']==code]
    if len(selected)!=1 or len(stocks)!=1:
        raise ValueError('单股已签收基准覆盖不唯一')
    names = [row['model_column'] for row in preflight['manifest']['features']]
    return dict(stocks[0],values=selected.iloc[0][names].to_numpy(dtype=np.float64),
        baseline_reused=True,accepted_root=str(args.stock_baseline_output),
        accepted_receipt_sha256=store.receipt_hash(day,'model328'),accepted_panel_sha256=artifact['sha256'])


def stock_probe(args, preflight):
    if len(args.date) != 1 or not args.code or len(args.code)>32:
        raise ValueError('单股验收要求一个日期及一至 32 个明确代码')
    if args.stock_mode=='bbo-diagnostic' and len(args.code)!=1:
        raise ValueError('BBO 首批对照只接受一只明确股票')
    diagnostic_target = getattr(args, 'bbo_diagnostic_target', None)
    diagnostic_rows = getattr(args, 'bbo_diagnostic_rows', None)
    diagnostic_replacements = getattr(args, 'bbo_diagnostic_replacements', None)
    diagnostic_batch_count = getattr(args, 'bbo_diagnostic_batch_count', 1)
    diagnostic_cancel_start = getattr(args, 'bbo_diagnostic_cancel_start_percent', None)
    if args.stock_mode != 'bbo-diagnostic' and any(
            value is not None for value in (diagnostic_target, diagnostic_rows, diagnostic_cancel_start, diagnostic_replacements)):
        raise ValueError('BBO 规格、方向、候选行数和撤单轴位置仅用于单股诊断')
    f40_reservation = (getattr(args,'stock_f40_candidate_memory_mib',None) or 0)*1024**2
    f40_grouped_observation = getattr(args,'stock_f40_grouped_observation',False)
    if f40_grouped_observation and not preflight.get('native_f40_assignment'):
        raise ValueError('F40 分组写图须使用预检绑定的原生指派库')
    f40_parallel_graph = None
    f40_parallel_bytes = 0
    if getattr(args,'stock_f40_parallel_sides',False):
        graph_bytes = 16*1024**3
        graph_lock = args.hot/'f40-side-admission'/args.attempt
        graph_lock.parent.mkdir(parents=True,exist_ok=True)
        f40_parallel_graph = str(graph_lock), graph_bytes
        f40_parallel_bytes = graph_bytes + f40_reservation
    post_quote_projection = getattr(args,'stock_post_quote_projection',False)
    monitor_scorers = getattr(args,'worker_phase_trace',False) and args.stock_mode!='bbo-diagnostic'
    day = args.date[0]
    ensure_clock(args,preflight,day)
    pub = publication()
    phase_options = dict(root=Path(preflight['phase_root'])) if preflight.get('phase_root') else {}
    phases = phase_statuses(read_day(pub,preflight['phases'][day],scratch=args.hot,**phase_options),preflight['members'][day])
    ledger = ResourceLedger(str(args.hot/'probe-ledger'/args.attempt),args.workers,80*1024**3)
    native_probe, native_probe_bytes = None, 0
    threads = getattr(args, 'stock_pair_threads', None)
    if threads is not None:
        from algobench.formal_sse_pair_dispatch import stock_probe_settings
        native_probe, native_probe_bytes = stock_probe_settings(
            preflight['resources'].get('native_stock_pair_stream'), threads, ledger)
    original_shards=preflight['resources']['production_pair_sharding']
    shard_config = dict(original_shards,max_shards=min(original_shards.get('max_shards',15),args.workers-1))
    if getattr(args, 'stock_bbo_side_partitions', False):
        shard_config['bbo_side_partition_minimum_pairs'] = 1
    if getattr(args,'bbo_native_build',None) is not None:
        shard_config['bbo_native_build_manifest'] = str(args.bbo_native_build)
    if args.stock_mode == 'bbo-diagnostic':
        shard_config.update(bbo_side_partition_minimum_pairs=1,bbo_first_batch_diagnostic=True,
            bbo_diagnostic_backend=getattr(args,'bbo_diagnostic_backend','range_index'),
            bbo_diagnostic_target=diagnostic_target,bbo_diagnostic_rows=diagnostic_rows,
            bbo_diagnostic_replacements=diagnostic_replacements,
            bbo_diagnostic_batch_count=diagnostic_batch_count,
            bbo_diagnostic_cancel_start_percent=diagnostic_cancel_start)
        if getattr(args,'bbo_action_coverage_library',None) is not None:
            library = args.bbo_action_coverage_library.resolve(strict=True)
            shard_config['bbo_action_coverage'] = dict(path=str(library),sha256=sha(library))
    initialize_worker(preflight['runtime_path'],preflight['sources'],clock_root(args),ledger,shard_config,
        preflight['resources']['f40_candidate_memory_mib']*1024**2,preflight['resources'].get('f40_cache_roots',()),
        preflight['resources'].get('worker_reclaim_threshold_mib',1536)*1024**2,
        preflight.get('additional_stock_metadata'),(preflight.get('native_f40_assignment') or {}).get('path'),
        (preflight.get('native_exact_object') or {}).get('path'),
        interval_probe=bool(preflight.get('interval_calibration')),
        fixed_interval_upstream=preflight.get('interval_calibration',{}).get('fixed_upstream_sha256'),
        cancel_phase_library=preflight.get('native_cancel_phase'),
        native_stock_stream=preflight['resources'].get('native_stock_pair_stream'),
        native_arrays=preflight.get('native_arrays'),
        f40_grouped_assignment=preflight['resources'].get('f40_grouped_assignment', False))
    records,queries = [],[]
    diagnostic = None
    items = recovered_inputs(read_stocks(day,sorted(args.code),queries,**stock_transport(preflight)),preflight)
    from build_sse_admission_inventory import read_day as read_admission_day,validate_stock
    descriptor=read_admission_day(preflight,day)
    described={row['code']:row for row in descriptor['stocks']} if descriptor else {}
    for item in items:
        if descriptor:validate_stock(item,phases[item.code],described[item.code])
        if not item.input_rows:
            raise ValueError('单股验收输入为空')
        stream_bytes = native_probe_bytes or stock_stream_reservation(preflight['resources'], item.input_rows)
        lease = ledger.acquire(1,max(64*1024**2,item.input_rows*20000)+f40_reservation+f40_parallel_bytes+stream_bytes,
            label='probe-parent')
        if lease is None:
            raise ValueError('单股父进程资源准入失败')
        with lease:
            if getattr(args,'stock_baseline_output',None) is not None:
                if args.stock_mode=='bbo-diagnostic':
                    raise ValueError('首批诊断使用同输入完整图对照')
                reference = accepted_stock_reference(args,preflight,day,item.code)
            else:
                reference = (score_stock(item,phases[item.code],shards={**shard_config,'enabled':False},
                    use_native_exact_object=False,use_native_cancel_phase=False,use_native_stock_stream=False,
                    use_native_arrays=False,profile_scorers=monitor_scorers)
                    if args.stock_mode=='compare' else None)
            from algobench.formal_bbo_side_execution import BboBatchDiagnostic
            try:
                candidate = score_stock(item,phases[item.code],f40_candidate_reservation_bytes=f40_reservation,
                    post_quote_projection=post_quote_projection,profile_scorers=monitor_scorers,
                    f40_grouped_observation=f40_grouped_observation,
                    **({'f40_parallel_graph': f40_parallel_graph} if f40_parallel_graph else {}),
                    **({'native_stock_probe': native_probe} if native_probe is not None else {}))
            except BboBatchDiagnostic as error:
                if args.stock_mode != 'bbo-diagnostic':
                    raise
                diagnostic = dict(code=item.code,input_rows=item.input_rows,diagnostic=error.record,
                    factor_production_accepted=False)
                break
            if args.stock_mode == 'bbo-diagnostic':
                raise ValueError('BBO 首批诊断没有执行；不发布生产结果')
        if getattr(args,'require_bbo_reuse',False):
            sides=candidate.get('shards',{}).get('production_pair_bbo_side_records',[])
            if len(sides)!=4 or not all(row.get('checkpoint_reused') for row in sides):
                raise ValueError('指定的四侧 BBO 断点没有全部实际复用')
        if f40_parallel_graph and candidate['f40_matching_cache'].get('matching_side_workers') != 2:
            raise ValueError('F40 双侧对照未实际借到额外工位')
        if reference is not None:
            left,right = reference['values'],candidate['values']
            equal = (left.view(np.uint64)==right.view(np.uint64)) | (np.isnan(left)&np.isnan(right))
            keys = ('status','reason','input_rows','events','orders','audit','special_positive_gap_edges','censoring')
            pair_counts = [dict(row.get('pair_counts') or {}) for row in (reference,candidate)]
            if candidate.get('native_pair_stream_used'):
                for counts in pair_counts:
                    counts.pop('pair_reduction_accepted_batch_count',None)
            if not equal.all() or pair_counts[0]!=pair_counts[1] or any(reference.get(key)!=candidate.get(key) for key in keys):
                raise ValueError('沪市股内分片改变正式输出或完整审计身份')
        paired = reference is not None and not reference.get('baseline_reused',False)
        if paired:
            candidate['paired_reference_verified']=True
            candidate['paired_reference_factor_values_sha256']=reference['factor_values_sha256']
        if getattr(args,'save_stock_result',False):
            save_stock_result(args,preflight,item,phases[item.code],candidate)
        records.append(dict(code=item.code,input_rows=item.input_rows,passed=True,
            bitwise_baseline_checked=reference is not None,
            timing_comparison_paired=paired,
            baseline={k:v for k,v in reference.items() if k!='values'} if reference else None,
            candidate={k:v for k,v in candidate.items() if k!='values'}))
        print(json.dumps(dict(event='sse_stock_probe',code=item.code,serial=reference['wall_seconds'] if paired else None,
            candidate=candidate['wall_seconds'],shards=candidate.get('shards'))),flush=True)
    if diagnostic is not None:
        for unexpected in items:
            raise ValueError('单股首批诊断存在额外股票输入：'+unexpected.code)
        return save(args,Path('bbo_diagnostics')/(args.attempt+'.json'),
            dict(diagnostic,queries=queries,query_telemetry_complete=True))
    result=dict(records=records,queries=queries,ledger=ledger.snapshot())
    if native_probe is not None:
        from algobench.formal_factor_native_execution import native_pair_metadata
        result['native_pair_probe'] = native_pair_metadata(native_probe)
        result['native_pair_probe']['parent_memory_bytes'] = native_probe_bytes
    if f40_reservation:
        result['f40_candidate_reservation_bytes']=f40_reservation
    if f40_parallel_graph:
        result['f40_parallel_graph_memory_bytes']=f40_parallel_graph[1]
    if f40_grouped_observation:
        result['f40_grouped_observation_requested']=True
    if post_quote_projection:
        result['post_quote_projection']=True
    if preflight.get('interval_calibration'):
        result.update(interval_calibration=preflight['interval_calibration'],runtime_sha256=preflight['runtime_sha256'],
                      formal_production=False)
    return save(args,Path('probes')/(args.attempt+'.json'),result)


def stock_input_identity(item,phase):
    from algobench.formal_exactness import frame_exactness_identity
    value=dict(date=item.date,code=item.code,phase=asdict(phase),
        frames={name:frame_exactness_identity(getattr(item,name)) for name in FIELDS})
    marker=item.trade.attrs.get('sse_trade_side_recovery')
    if marker is not None:value['input_recovery']=marker
    return content_hash(value)


def scoring_sources_identity():
    files=subprocess.check_output(['git','-c','core.quotepath=false','ls-files','因子/algobench/src','lv2_snapshot_workspace/src',
        'PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml'],cwd=ROOT,text=True,encoding='utf-8').splitlines()
    return content_hash({path:sha(ROOT/path) for path in files if (ROOT/path).is_file()})


def execution_business_code():
    return dict(scoring_sources_sha256=scoring_sources_identity(),entry_sha256=sha(__file__))


def revision_scoring_sources_identity(revision):
    import io
    import tarfile
    if len(revision)!=40 or any(c not in '0123456789abcdef' for c in revision):
        raise ValueError('历史评分版本必须为完整Git SHA')
    payload=subprocess.check_output(['git','archive',revision,'因子/algobench/src',
        'lv2_snapshot_workspace/src','PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml'],cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(payload)) as archive:
        return content_hash({member.name:hashlib.sha256(archive.extractfile(member).read()).hexdigest()
            for member in archive if member.isfile()})


def validate_execution_compatibility(preflight, *, source_resources=None, source_revision=None,
                                   source_scoring_sha256=None):
    from algobench.formal_factor_execution_compatibility import validate_compatibility,execution_resource_change
    reference=preflight.get('execution_compatibility')
    if reference is None:
        raise ValueError('跨执行版本复用需要完整逐位对照凭证')
    pub=publication()
    def read(reference):
        value,digest=pub.read_json(Path(reference['path']),with_sha256=True)
        if digest!=reference['sha256']:
            raise ValueError('执行兼容凭证或样本原始字节改变')
        return value
    document=read(reference)
    validate_compatibility(document,source_revision=document['source_revision'],
        target_revision=preflight['revision'],target_business_code=execution_business_code(),
        scientific_identity=dict(exchange='XSHG',runtime_sha256=preflight['runtime_sha256'],
            scope_sha256=preflight['manifest']['scope_sha256']),
        resources=preflight['resource_profile'],source_sample_sha256=document['source_sample']['sha256'],
        read_reference=read,columns=[row['model_column'] for row in preflight['manifest']['features']])
    source_hash=document['source_business_code']['scoring_sources_sha256']
    if source_revision is not None and revision_scoring_sources_identity(source_revision)!=source_hash:
        raise ValueError('原运行版本不属于已逐位验收的评分来源')
    if source_scoring_sha256 is not None and source_scoring_sha256!=source_hash:
        raise ValueError('原单股签收不属于已逐位验收的评分来源')
    if source_resources is not None:
        execution_resource_change(source_resources,preflight['resources'])
    return document


def save_stock_result(args,preflight,item,phase,result):
    value=cleaned(dict(schema_version='sse-accepted-stock-result-v1',date=item.date,code=item.code,
        runtime_sha256=preflight['runtime_sha256'],scope_sha256=preflight['manifest']['scope_sha256'],
        scoring_sources_sha256=scoring_sources_identity(),input_sha256=stock_input_identity(item,phase),
        result={**result,'values':result['values'].tolist()},revision=args.expected_revision))
    marker=getattr(getattr(item,'trade',None),'attrs',{}).get('sse_trade_side_recovery')
    if marker is not None:value['input_recovery']=marker
    value['content_sha256']=content_hash(value)
    ref=save(args,Path('stock_results')/(item.date+'-'+item.code+'.json'),value)
    index_path=args.output/'stock_results/index.json'
    index=publication().read_json(index_path,optional=True) or dict(stocks={})
    index['stocks'][item.date+'/'+item.code]=ref
    save(args,Path('stock_results/index.json'),index)


def accepted_stock_result(preflight,item,phase):
    reference=preflight.get('stock_results',{}).get(item.date+'/'+item.code)
    if reference is None:return None
    value,digest=publication().read_json(Path(reference['path']),with_sha256=True)
    if (digest!=reference['sha256'] or value['content_sha256']!=content_hash({k:v for k,v in value.items() if k!='content_sha256'})
            or value['runtime_sha256']!=preflight['runtime_sha256']
            or value['scope_sha256']!=preflight['manifest']['scope_sha256']
            or value['input_sha256']!=stock_input_identity(item,phase)):
        raise ValueError('已签收单股的代码、输入、参数或内容身份改变')
    if value['scoring_sources_sha256']!=scoring_sources_identity():
        validate_execution_compatibility(preflight,source_scoring_sha256=value['scoring_sources_sha256'])
    result=value['result']
    result['values']=np.array([np.nan if x is None else x for x in result['values']],dtype=np.float64)
    if (len(result['values'])!=340 or hashlib.sha256(result['values'].astype('<f8',copy=False).tobytes()).hexdigest()!=result['factor_values_sha256']):
        raise ValueError('已签收单股的 340 列原始浮点位发生变化')
    return result


def release_clock_hot_files(args,day):
    """核验全部持久保留源后释放本任务的时钟热副本。"""
    root=args.hot/'clocks'/day
    released=[]
    if (args.hot.is_symlink() or root.parent.is_symlink() or root.is_symlink()
            or not root.resolve().is_relative_to(args.hot.resolve())):
        raise ValueError('时钟热释放目录不能是链接或越出任务根')
    if root.exists():
        files=sorted(root.iterdir())
        for path in files:
            if path.is_symlink() or not path.is_file() or path.stat().st_uid!=os.getuid():
                raise ValueError('日时钟热路径类型或属主改变')
            digest=sha(path)
            if publication().readback_sha256(args.output/'clocks'/day/path.name)!=digest:
                raise ValueError('日时钟的持久保留源改变')
            released.append(dict(name=path.name,bytes=path.stat().st_size,sha256=digest))
        for path in files:path.unlink()
        root.rmdir()
    return released


def release_day_hot(args,day,store):
    """最后日消费者结束后，完整核验已发布时钟再释放热字节。"""
    if store.load(day,'model328') is None:raise ValueError('未签收日不能释放时钟')
    released=release_clock_hot_files(args,day)
    save(args,Path('hot_release')/(day+'.json'),dict(date=day,files=released,
        released_logical_bytes=sum(row['bytes'] for row in released),persistent_source=str(args.output/'clocks'/day)))


def method_audit(day,codes,rows):
    from algobench.formal_production_audit import daily_production_audit
    available=[row for row in rows if row['status']=='computed']
    value=daily_production_audit(dict(date=day,expected_codes=codes,
        available_codes=[row['code'] for row in available],
        no_evidence_codes=[row['code'] for row in rows if row['status']!='computed'],
        stock_proxy_bank_telemetry=[dict(code=row['code'],aggressive_censoring=row['censoring'],
            special_positive_gap_edges=row['special_positive_gap_edges']) for row in available]),market='XSHG')
    if not value['special_gap_passed']:raise ValueError('沪市日科学收据发现特殊通道正 gap')
    return value


def collect_day(args, preflight, store, shared, day, tail):
    first = counter()
    started = business_clock()
    existing = store.load(day,'model328')
    if existing is not None:
        tail()
        return dict(day=day,started=started,first=first,existing=existing)
    accepted_sources = {source for source in SOURCES if store.load(day, source) is not None}
    if len(accepted_sources) == len(SOURCES):
        tail()
        return dict(day=day,started=started,first=first,existing=None,recovered_sources=True)
    stock_inputs = {} if preflight['resources'].get('shared_day_input_limit_bytes') else None
    codes = preflight['members'][day]
    phase_options = dict(root=Path(preflight['phase_root'])) if preflight.get('phase_root') else {}
    queries=[]

    def collect_stocks(clock):
        phase = read_day(publication(),preflight['phases'][day],scratch=args.hot,**phase_options)
        phases = phase_statuses(phase,codes)
        return collect_stock_rows(preflight,shared,day,codes,phases,clock,queries,tail,stock_inputs=stock_inputs or None)

    if preflight['resources'].get('overlap_clock_publication'):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=1) as executor:
            stocks = None

            def start_stocks(clock):
                nonlocal stocks
                stocks = executor.submit(collect_stocks, clock)

            clock = ensure_clock(args,preflight,day,shared,stock_inputs=stock_inputs,on_local_clock=start_stocks)
            rows,dispatch = stocks.result() if stocks is not None else collect_stocks(clock)
    else:
        clock = ensure_clock(args,preflight,day,shared,stock_inputs=stock_inputs)
        rows,dispatch = collect_stocks(clock)
    rows.sort(key=lambda row:row['code'])
    if [row['code'] for row in rows] != codes:
        raise ValueError('沪市股票日消费覆盖不完整')
    values = np.stack([row.pop('values') for row in rows])
    manifest = store.manifest
    names = [feature['model_column'] for feature in manifest['features']]
    frame = pd.DataFrame(values,columns=names)
    frame.insert(0,'code',codes); frame.insert(0,'date',day)
    audits = pd.DataFrame(dict(date=day,code=codes,status=[row['status'] for row in rows],
        verification_sha256=[row['audit']['content_sha256'] if row['audit'] else None for row in rows]))
    audit_day = preflight.get('daily_method_audit') or getattr(args,'formal_production',False)
    scientific=method_audit(day,codes,rows) if audit_day else None
    measured = dict(queries=queries,worker_cpu_seconds=sum(row['cpu_seconds'] for row in rows),
        worker_wall_seconds=sum(row['wall_seconds'] for row in rows),resources=shared.snapshot(),
        clock=clock['measurement'],clock_cpu_seconds=clock.get('coordinator_cpu_seconds'),
        input_rows=sum(row['input_rows'] for row in rows),priority_codes=dispatch['priority_codes'],dispatch=dispatch)
    workers = preflight['resources'].get('source_publication_workers', 1)
    source_resources = {**preflight['resources'],
        'scheduler':{**preflight['resources']['scheduler'], 'derived_publication_workers':workers}}
    publication_started = business_clock()
    sources = {}
    with shared.publication(workers):
        for source in SOURCES:
            if source in accepted_sources:
                continue
            source_started = business_clock()
            features = [feature for feature in manifest['features'] if feature['source']==source]
            mapping = {feature['model_column']:feature['original_column'] for feature in features}
            panel = frame[['date','code',*mapping]].rename(columns=mapping)
            receipt = publish_source(store,day,source,args.attempt,panel,audits,
                dict(passed=True,scope_sha256=manifest['scope_sha256'],stock_days=len(codes),
                    **(dict(production_audits=[scientific]) if source=='old' and scientific else {})),
                measured,source_resources,prepare_mounted_parent=False,
                keep_staged_panel=not accepted_sources)
            store.accept(receipt)
            sources[source] = business_clock() - source_started
        measured['source_publication'] = dict(workers=workers, sources=sources,
            accepted_sources_seconds=business_clock()-publication_started)
        if getattr(args,'formal_production',False):
            local=args.hot/'stock_diagnostics'/(day+'.json.gz')
            local.parent.mkdir(parents=True,exist_ok=True)
            with gzip.open(local,'wt',encoding='utf-8') as stream:
                json.dump(cleaned(dict(stocks=rows,measurement=measured)),stream,allow_nan=False)
            publish_file(local,store.root/'stock_diagnostics'/local.name,object_publication=publication(),
                prepare_parent=False,remove_source=True)
        else:
            store.write_json(Path('stock_diagnostics')/(day+'.json'),dict(stocks=rows,measurement=measured))
    return dict(day=day,started=started,first=first,existing=None,measured=measured,
        use_staged_panels=not accepted_sources)


def resumed_production_journal(store,preflight,selected):
    from types import SimpleNamespace
    from algobench.formal_production_audit import ProductionAuditJournal
    prefix=[day for day in preflight['dates'] if selected and day<selected[0]
        and day[:7]==selected[0][:7] and store.load(day,'model328') is not None]
    view=SimpleNamespace(manifest={'content_sha256':preflight['manifest']['scope_sha256']},
        root=store.root,publisher=store.publisher,identity={**store.identity,'canonical_dates':prefix+selected},
        identity_hash=store.identity_hash,load=store.load,write_json=store.write_json)
    journal=ProductionAuditJournal(view)
    if journal.market!='XSHG':raise ValueError('沪市科学范围未登记在公共方法审计')
    for day in prefix:journal.record(day)
    return journal


def capacity_inventory_dates(canonical):
    return set(canonical[:5]) | set(canonical[4::5])


def preserve_execution_preflight(args,preflight):
    if not preflight.get('incremental_inputs'):return None
    import gzip
    from algobench.durable_control import durable_bytes
    raw=(args.control/'preflight.json').read_bytes()
    if json.loads(raw)!=preflight:raise ValueError('执行预检原字节与已加载身份不一致')
    digest=hashlib.sha256(raw).hexdigest()
    relative=Path('execution-preflights')/(digest+'.json.gz')
    path=args.control/relative
    durable_bytes(path,gzip.compress(raw,mtime=0))
    compressed=publish_file(path,args.output/relative,object_publication=publication(),prepare_parent=False)
    reference=dict(path=str(args.output/relative),sha256=compressed,raw_sha256=digest,
        content_sha256=preflight['content_sha256'],revision=preflight['revision'])
    save(args,Path('execution-attempts')/(args.attempt+'.json'),dict(attempt=args.attempt,
        dates=list(selected_dates(args)),preflight=reference))
    return reference


def run(args,preflight):
    if preflight.get('incremental_inputs') and getattr(args,'formal_production',False) and not preflight.get('admission_inventory'):
        raise ValueError('新增期正式生产须先完成全期候选准入')
    if args.workers != 16:
        raise ValueError('三日正式配置验收固定总 16 核')
    selected = list(selected_dates(args))
    if not set(selected) <= set(preflight['dates']):
        raise ValueError('运行日期超出 preflight')
    preserve_execution_preflight(args,preflight)
    resources = preflight['resources']
    canonical=preflight['dates'] if getattr(args,'formal_production',False) else selected
    capacity_dates=capacity_inventory_dates(canonical)
    skip=getattr(args,'skip_date',None) or []
    if not set(skip)<=set(selected):raise ValueError('跳过日期超出本轮日期清单')
    selected=[day for day in selected if day not in skip]
    identity = dict(schema_version='sse-public340-run-v1',revision=args.expected_revision,
        canonical_dates=canonical,priority_dates=[],performance_policy='record_only',
        stock_keys_sha256={day:content_hash(preflight['members'][day]) for day in canonical},
        runtime_sha256=preflight['runtime_sha256'],scope_sha256=preflight['manifest']['scope_sha256'],
        preflight_sha256=preflight['content_sha256'],resources=resources)
    if preflight.get('incremental_inputs'):
        identity['incremental_inputs']=preflight['incremental_inputs']
        identity['additional_stock_metadata_sha256']=content_hash(preflight['additional_stock_metadata'])
    if preflight.get('trade_side_recovery'):
        identity['trade_side_recovery']=preflight['trade_side_recovery']
    if preflight.get('daily_method_audit'):
        identity['daily_method_audit']=True
    if preflight.get('native_exact_object'):
        identity['native_exact_object']=preflight['native_exact_object']['identity']
    if preflight.get('native_arrays'):
        identity['native_arrays']=preflight['native_arrays']
    if preflight.get('native_cancel_phase'):
        identity['native_cancel_phase']=preflight['native_cancel_phase']['binary_sha256']
    prior=publication().read_json(args.output/'factor-bank/run_identity.json',optional=True)
    if prior is not None:
        stable=lambda value:{key:value[key] for key in value if key not in ('revision','preflight_sha256','resources')}
        if stable(prior)!=stable(identity):raise ValueError('续跑科学身份或资源合同改变')
        if prior['resources']!=resources:
            validate_execution_compatibility(preflight,source_resources=prior['resources'],
                source_revision=prior['revision'])
        identity=prior
    store = ReceiptStore(args.output/'factor-bank',args.hot/'factor-bank',identity,preflight['manifest'],publisher=publication())
    store.write_json('run_identity.json',identity)
    concurrent_days = 2
    retained_day_input = resources.get('shared_day_input_limit_bytes', 0)
    compute_memory = 80*1024**3 - min(concurrent_days, len(selected)) * retained_day_input
    ledger = ResourceLedger(str(args.hot/'run-ledger'/args.attempt),16,compute_memory)
    context = multiprocessing.get_context('forkserver')
    context.set_forkserver_preload(['algobench.formal_sse_worker_startup'])
    first = counter()
    accepted = []
    failures=[]
    failure_lock=threading.Lock()
    journal=None
    if preflight.get('daily_method_audit') or getattr(args,'formal_production',False):
        journal=resumed_production_journal(store,preflight,selected)
    pool_days=resources.get('bounded_pool_days',2)
    if type(pool_days) is not int or not 2 <= pool_days <= 8:
        raise ValueError('沪市工作池日期上限必须为2至8日')
    worker_pools=[]
    for offset in range(0,len(selected),pool_days):
        batch=selected[offset:offset+pool_days]
        pipeline = CanonicalFactorPipeline(max_days=concurrent_days,unsigned_backlog=resources.get('source_unsigned_backlog_days',2))
        trace_root=args.control/'worker_context'/args.attempt
        trace_root.mkdir(parents=True,exist_ok=True)
        with ProcessPoolExecutor(max_workers=16,mp_context=context,
                initializer=partial(initialize_observed_worker,native_arrays=preflight.get('native_arrays'),
                    f40_grouped_assignment=resources.get('f40_grouped_assignment', False)),
                initargs=(trace_root,getattr(args,'worker_phase_trace',False),
                    preflight.get('native_cancel_phase'),
                    resources.get('native_stock_pair_stream'),
                    preflight['runtime_path'],preflight['sources'],args.hot/'clocks',ledger,
                    resources['production_pair_sharding'],resources['f40_candidate_memory_mib']*1024**2,
                    resources.get('f40_cache_roots',()),
                    resources.get('worker_reclaim_threshold_mib',1536)*1024**2,
                    preflight.get('additional_stock_metadata'),(preflight.get('native_f40_assignment') or {}).get('path'),
                    (preflight.get('native_exact_object') or {}).get('path'))) as executor:
            shards=resources['production_pair_sharding']
            large_bytes=(shards['minimum_input_rows']*resources['scheduler']['streaming_memory_bytes_per_input_row']
                if shards.get('enabled') and shards.get('serialize_heavy_stocks') else 0)
            shared = SharedCompute(executor,workers=16,memory_bytes=compute_memory,resource_ledger=ledger,
                large_task_bytes=large_bytes)
            pipeline.admission = shared
            def capture_failure(day,error,stage):
                with failure_lock:
                    if not failures:
                        first_cause=dict(attempt=args.attempt,date=day,stage=stage,error_type=type(error).__name__,
                            message=str(error),traceback=traceback.format_exc(),epoch=time.time(),
                            revision=args.expected_revision,scope=observe_scope_resources(),
                            preflight_sha256=preflight['content_sha256'],
                            **worker_failure_context(executor,trace_root))
                        failures.append(first_cause)
                        local=args.control/'failures'/(args.attempt+'.json')
                        durable_json(local,first_cause)
                        try:save(args,Path('failures')/(args.attempt+'.json'),first_cause)
                        except Exception:pass
            def collect(day,tail):
                try:return collect_day(args,preflight,store,shared,day,tail)
                except BaseException as error:
                    capture_failure(day,error,'stock_collection')
                    raise
            current_day=None;stage='pipeline_wait'
            try:
                for result in pipeline.map(batch,collect):
                    if result.error is not None:
                        raise result.error
                    value = result.value
                    day = value['day']
                    current_day=day;stage='day_finalization'
                    if value['existing'] is None:
                        with shared.publication(1):
                            receipt = merge_factor_sources(store,day,args.attempt,codes=preflight['members'][day],
                                started=value['started'],prepare_parent=False,
                                use_staged_panels=value.get('use_staged_panels',False))
                            store.accept_completed_day(receipt,started=value['started'],
                                fresh_sources=not value.get('recovered_sources',False))
                    receipt = store.load(day,'model328')
                    if journal is not None:journal.record(day)
                    record = dict(date=day,receipt_sha256=store.receipt_hash(day,'model328'),
                        execution_revision=args.expected_revision,execution_resources_sha256=content_hash(resources),
                        execution_compatibility=preflight.get('execution_compatibility'),
                        dispatch=value['first'],
                        completion_timing=receipt['completion_timing'],measurement=delta(value['first']),
                        worker=value.get('measured'),reused=value['existing'] is not None)
                    accepted.append(record)
                    save(args,Path('days')/(day+'.json'),record)
                    if getattr(args,'formal_production',False):
                        release_day_hot(args,day,store)
                    save(args,Path('progress.json'),dict(batch=getattr(args,'batch','assessment'),
                        accepted_dates=[row['date'] for row in accepted],gaps=skip,attempt=args.attempt,
                        scope=observe_scope_resources(),updated_epoch=time.time(),next_step='continue_remaining_dates'))
                    print(json.dumps(dict(event='sse_day_accepted',date=day,**record['measurement'])),flush=True)
                    if not getattr(args,'formal_production',False) or day in capacity_dates:
                        stage='capacity_inventory'
                        check_storage(args)
                    current_day=None;stage='pipeline_wait'
            except BaseException as error:
                capture_failure(current_day,error,stage)
                raise
            finally:
                try:
                    save(args,Path('pools')/(args.attempt+f'-{offset//pool_days:03}.json'),dict(dispatched=pipeline.dispatched,delivered=pipeline.delivered,
                        unsigned=pipeline.unaccepted,compute=shared.snapshot()))
                except Exception as error:
                    if not failures:raise
                    print(json.dumps(dict(event='sse_secondary_evidence_error',error_type=type(error).__name__,
                        message=str(error))),flush=True)
        worker_pools.append(dict(dates=batch,scope_after_worker_shutdown=observe_scope_resources(),
            compute=shared.snapshot()))
    return save(args,Path('complete.json'),dict(passed=True,dates=selected,accepted=accepted,
        gaps=skip,expected_dates=canonical,measurement=delta(first),revision=args.expected_revision,
        formal_601_started=getattr(args,'formal_production',False) and not bool(preflight.get('incremental_inputs')),
        formal_production_started=getattr(args,'formal_production',False),
        formal_calendar_dates=len(canonical),worker_pools=worker_pools))


def parser(*, commands=('prepare','stock','run','interval-stock')):
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument('command',choices=commands)
    result.add_argument('--date',action='append')
    result.add_argument('--date-file',type=Path,help='已签收输入日历内的显式 ISO 日期 JSON 列表')
    result.add_argument('--interval-complete',type=Path,help='区间定参 COMPLETE.json 的已发布路径')
    result.add_argument('--interval-complete-sha256',help='完整回读该文件的 SHA-256')
    result.add_argument('--incremental-inputs',type=Path,help='独立增量输入的INPUTS_COMPLETE.json')
    result.add_argument('--trade-side-recovery',type=Path,help='两个指定日期的正常日逐笔等价恢复凭证')
    result.add_argument('--admission-inventory',type=Path,help='完整候选描述符及尾部清单')
    result.add_argument('--formal-production',action='store_true')
    result.add_argument('--batch',choices=('A','B','assessment'),default='assessment')
    result.add_argument('--daily-method-audit',action='store_true',
        help='将全池逐日生产方法审计及月内累计发布计入有界验收')
    result.add_argument('--skip-date',action='append',help='已按失败规则登记的日缺口；日历身份仍完整保留')
    result.add_argument('--code',action='append')
    result.add_argument('--expected-revision',required=True)
    result.add_argument('--control',type=Path,default=DEFAULT_CONTROL)
    result.add_argument('--hot',type=Path,default=DEFAULT_HOT)
    result.add_argument('--output',type=Path,default=DEFAULT_OUTPUT)
    result.add_argument('--resource-config',type=Path,default=ROOT/'因子/algobench/configs/sse_public340_resources_v1.json')
    result.add_argument('--execution-compatibility',type=Path,help='已完整回读的跨版本逐位对照凭证')
    result.add_argument('--attempt',default='h4-r01')
    result.add_argument('--workers',type=int,choices=(4,8,16),default=16)
    result.add_argument('--stock-mode',choices=('compare','candidate','bbo-diagnostic'),default='compare')
    result.add_argument('--stock-bbo-side-partitions',action='store_true',
        help='单股对照时强制验证完整买卖侧 BBO 匹配路径')
    result.add_argument('--stock-pair-threads', type=int, choices=(1, 4, 8, 16),
        help='以指定工位数为一只已签收股票完成原生配对对照')
    result.add_argument('--stock-f40-candidate-memory-mib',type=int,choices=(1024,2048,3072,4096),
        help='为单股 F40 一次构图和逐边复用预留内存')
    result.add_argument('--stock-f40-parallel-sides', action='store_true',
        help='使用已签收的单股基准对照 F40 买卖侧并行')
    result.add_argument('--stock-f40-grouped-observation',action='store_true',
        help='在有同参签收基准的单股生产对照中复用 F40 分组有序图')
    result.add_argument('--stock-post-quote-projection',action='store_true',
        help='单股验收只物化正式因子读取的盘口后态列')
    result.add_argument('--production-post-quote-projection',action='store_true',
        help='全池入口只物化正式因子读取的盘口后态列')
    result.add_argument('--stock-baseline-output',type=Path,help='复用已签收的同参数完整日基准')
    result.add_argument('--bbo-native-build',type=Path,help='冻结并使用已核验的 BBO 原生图构建')
    result.add_argument('--bbo-shared-assignment',action='store_true',help='完整侧稀疏组件复用已核验的 F40 指派构建')
    result.add_argument('--f40-assignment-build',type=Path,help='冻结并使用已核验的 F40 原生稀疏指派构建')
    result.add_argument('--exact-object-build',type=Path,help='冻结并使用已核验的对象规范化与哈希构建')
    result.add_argument('--prepared-mysql',type=Path,help='用已核验的 Doris 预处理客户端读取股票页')
    result.add_argument('--clock-finalize-workers',type=int,choices=(1,2,4),default=1,
                        help='频道时钟压缩和发布使用的有界工位数')
    result.add_argument('--clock-stock-batch-size', type=int, choices=range(1, 17), default=1,
                        help='一次建钟派发最多包含的股票数，重股可单独提交')
    result.add_argument('--source-publication-workers',type=int,choices=(1,2,4),default=1,
                        help='每组正式因子来源的独立持久对象发布工位数')
    result.add_argument('--cancel-phase-library',type=Path,help='冻结并使用已核验的撤单相位原生归约库')
    result.add_argument('--native-stock-pair-build',type=Path,help='在有界因子运行中使用冻结的普通股原生配对流')
    result.add_argument('--share-day-clock-input',action='store_true',help='有界全池评分按日共用频道时钟首次取数的行情')
    result.add_argument('--overlap-clock-publication',action='store_true',help='本地频道时钟就绪后先评分，远端验签完成后才发布因子')
    result.add_argument('--f40-cache-root',type=Path,action='append',help='复用完整依赖身份一致的 F40 已选匹配边')
    result.add_argument('--bbo-side-checkpoints',action='store_true',help='为完整 BBO 买卖侧匹配保存有身份校验的断点')
    result.add_argument('--bbo-checkpoint-root',type=Path,help='复用同一数学身份的完整侧断点目录，保留各次运行的独立 preflight')
    result.add_argument('--save-stock-result',action='store_true',help='持久签收单股 340 列，供整日输入核验后复用')
    result.add_argument('--stock-result-root',type=Path,action='append')
    result.add_argument('--tail-inventory',type=Path,help='已签收全期尾部名单，供实际图规模内存准入')
    result.add_argument('--require-bbo-reuse',action='store_true',help='单股恢复验收必须实际命中全部四侧断点；缺失即拒绝计算')
    result.add_argument('--worker-phase-trace',action='store_true',
                        help='全池保存工位阶段，单股对照保留各评分规格耗时')
    result.add_argument('--clock-root',type=Path,help='单股准备和评分复用同一任务已验收的完整频道时钟')
    result.add_argument('--bbo-diagnostic-backend', choices=BBO_DIAGNOSTIC_BACKENDS, default='range_index')
    result.add_argument('--bbo-diagnostic-replacements', type=int,
        help='按首批配对次数选定替换委托，后续各批使用同一批委托')
    result.add_argument('--bbo-action-coverage-library',type=Path,help='用原生内核核对同动作候选的覆盖条件')
    result.add_argument('--bbo-diagnostic-target', choices=('own-buy', 'own-sell', 'opposite-buy', 'opposite-sell'),
        help='只对指定规格和方向的第一个候选批次做完整结果对照')
    result.add_argument('--bbo-diagnostic-rows', type=int, help='按原顺序比较首批候选的指定行数')
    result.add_argument('--bbo-diagnostic-batch-count',type=int,choices=(1,2,3),default=1,
        help='区间图在同一份归约状态上比较指定批数的原序候选前缀')
    result.add_argument('--bbo-diagnostic-cancel-start-percent',type=int,
                        help='从指定买卖侧撤单原序的分位位置开始生成首批候选')
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    if args.bbo_diagnostic_cancel_start_percent is not None and (args.command!='stock'
            or args.stock_mode!='bbo-diagnostic' or args.bbo_diagnostic_target is None
            or not 0 <= args.bbo_diagnostic_cancel_start_percent < 100):
        raise ValueError('BBO 撤单轴位置要求单股诊断、明确的规格方向和 0 至 99 的整数百分比')
    if args.bbo_action_coverage_library is not None and (args.command!='stock' or args.stock_mode!='bbo-diagnostic'
            or args.bbo_diagnostic_backend not in ('replacement_overlap','coverage_graph')):
        raise ValueError('同动作报价覆盖库只用于有界候选覆盖诊断')
    if args.bbo_diagnostic_backend=='packed_slots' and (args.command!='stock' or args.stock_mode!='bbo-diagnostic'
            or args.bbo_native_build is None):
        raise ValueError('BBO 哈希槽对照要求绑定原生构建并使用单股首批诊断')
    if args.bbo_diagnostic_backend in BBO_BOUNDED_BATCH_BACKENDS and (args.command!='stock'
            or args.stock_mode!='bbo-diagnostic'):
        raise ValueError('BBO 区间对照要求使用指定交易侧的单股诊断')
    if args.bbo_diagnostic_backend in BBO_INTERVAL_BACKENDS and args.bbo_native_build is None:
        raise ValueError('BBO 区间图对照要求绑定原生构建')
    if args.bbo_diagnostic_backend in ('interval_csr', 'interval_striped') and (not args.bbo_shared_assignment
            or args.f40_assignment_build is None):
        raise ValueError('BBO 区间 CSR 对照要求绑定已核验的 F40 稀疏求解器')
    if args.bbo_diagnostic_batch_count > 1 and args.bbo_diagnostic_backend not in BBO_BOUNDED_BATCH_BACKENDS:
        raise ValueError('BBO 多批累积对照限定区间图诊断')
    if args.bbo_diagnostic_replacements is not None and (args.bbo_diagnostic_backend not in BBO_INTERVAL_BACKENDS
            or args.bbo_diagnostic_rows is None or not 1 <= args.bbo_diagnostic_replacements <= args.bbo_diagnostic_rows):
        raise ValueError('BBO 替换委托样本要求区间图诊断且不得超过候选行上限')
    if args.stock_f40_candidate_memory_mib and (args.command!='stock' or args.stock_mode!='candidate'
            or len(args.code or ())!=1 or args.formal_production):
        raise ValueError('F40 候选复用内存试算要求单只股票及 candidate 入口')
    if args.stock_f40_parallel_sides and (not args.stock_f40_candidate_memory_mib
            or args.stock_baseline_output is None or args.f40_cache_root or args.save_stock_result):
        raise ValueError('F40 双侧对照要求单股候选内存预约、额外工位和同参已签收基准')
    if args.stock_f40_grouped_observation and (args.command!='stock' or args.stock_mode!='candidate'
            or len(args.code or ())!=1 or args.formal_production or args.stock_baseline_output is None
            or args.f40_cache_root or args.save_stock_result):
        raise ValueError('F40 分组写图要求单股候选对照和同参已签收基准')
    if args.stock_pair_threads is not None and (args.command != 'stock' or args.stock_mode != 'candidate'
            or len(args.code or ()) != 1 or args.formal_production or args.stock_baseline_output is None
            or args.save_stock_result or args.stock_bbo_side_partitions or args.require_bbo_reuse
            or args.stock_pair_threads > args.workers):
        raise ValueError('重股原生配对要求单股候选、足额核数及同参已签收基准')
    if args.stock_post_quote_projection and (args.command!='stock' or args.stock_mode not in ('candidate','compare')
            or args.formal_production):
        raise ValueError('盘口后态列投影须通过有界单股评分入口验收')
    if args.production_post_quote_projection and args.command not in ('prepare','run'):
        raise ValueError('全池后态列投影须在准备和运行时同时登记')
    if args.source_publication_workers != 1 and args.command not in ('prepare','run'):
        raise ValueError('全池来源发布工位须在准备和运行时同时登记')
    if args.native_stock_pair_build is not None and (args.formal_production or args.stock_mode=='bbo-diagnostic'):
        raise ValueError('原生逐股配对试算要求有界正常评分入口')
    args.date=list(selected_dates(args))
    if args.share_day_clock_input and (args.formal_production or args.command not in ('prepare','run')):
        raise ValueError('共用日行情要求有界全池运行')
    if args.overlap_clock_publication and not args.share_day_clock_input:
        raise ValueError('时钟发布并行仅用于共用日行情的有界全池运行')
    if args.clock_stock_batch_size != 1 and (args.formal_production or args.command not in ('prepare', 'run')):
        raise ValueError('逐股建钟批大小须在有界全池准备和运行时同时登记')
    args.date_file=None
    revision(args.expected_revision)
    if args.command=='interval-stock':
        if (args.formal_production or args.incremental_inputs or args.save_stock_result
                or not args.interval_complete or not args.interval_complete_sha256
                or len(args.date)!=1 or not args.code or len(args.code)>32
                or args.stock_mode not in ('candidate','compare')):
            raise ValueError('区间核对要求定参凭证及哈希、一个日期和一至 32 只股票')
        probe_roots=((args.output,MOUNT/'outputs/sirui/sse-cpp-calibration-20261122/factor-probes'),
                     (args.control,Path('/home/wenjie/.local/state/sirui/sse-cpp-calibration-20261122/factor-probes')),
                     (args.hot,Path('/tmp/wenjie-sse-cpp-calibration-20261122/factor-probes')))
        if not all(root in path.parents and '..' not in path.parts for path,root in probe_roots):
            raise ValueError('区间核对须使用独立的因子试算目录')
        return stock_probe(args,prepare(args))
    if args.interval_complete or args.interval_complete_sha256:
        raise ValueError('interval-stock 接受区间参数凭证')
    if args.command == 'prepare':
        return prepare(args)
    preflight = load_preflight(args)
    if preflight.get('native_arrays') and (args.formal_production or args.stock_mode=='bbo-diagnostic'):
        raise ValueError('共用原生数组要求有界正常评分入口')
    if preflight['resources'].get('native_stock_pair_stream') and (args.formal_production or args.stock_mode=='bbo-diagnostic'):
        raise ValueError('原生逐股配对试算要求有界正常评分入口')
    if preflight['resources'].get('shared_day_input_limit_bytes') and (
            args.formal_production or args.command!='run'):
        raise ValueError('共用日行情要求有界全池运行')
    if args.command=='stock':
        with require_bbo_reuse(args.require_bbo_reuse):return stock_probe(args,preflight)
    return run(args,preflight)


if __name__=='__main__':
    main()
