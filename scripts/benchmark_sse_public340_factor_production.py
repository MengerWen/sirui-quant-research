"""复用三日生产收据，独立核验 P75 样本并外推全期工期。"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from copy import copy
import json
import multiprocessing
import os
from pathlib import Path
import subprocess

import _bootstrap
import numpy as np
import pandas as pd

import run_sse_public340_factor_production as production
from algobench.artifact_io import publish_file
from algobench.formal_factor_run_schedule import ReceiptStore
from algobench.formal_model328_sources import source_panel_frame
from algobench.formal_sse_production import initialize_worker, score_stock
from algobench.sse_phase import phase_statuses
from snapshot.day_pipeline import SharedCompute
from snapshot.resource_ledger import ResourceLedger


_ALGOBENCH = '因子/algobench/src/algobench/'
_REVIEWED_STORAGE_BLOBS = {
    'scripts/calibrate_open5m_f40_stages.py': ('7715248b25bd100226913ab842a966cf6a8ba6da','d58f936b2e5b0fb1dde161037ba224f8adad1708'),
    'scripts/retire_large_s3_artifacts.py': (None,'819708bd0a2b66e7dd7212b158f005745da94521'),
    'scripts/tests/test_large_s3_artifact_retention.py': (None,'a72c32e504796bd05e8bbe635791aff2b3933202'),
    'scripts/close_large_s3_cleanup.py': (None,'d45760ecc94ee15719a3e9a140f700044b646bf9'),
    'scripts/tests/test_close_large_s3_cleanup.py': (None,'5d65c07bd2b9763fcbffcdc5fd84e7c55bcbc20a'),
    'scripts/sse_original_v2_cancel_ids.py': ('7e72e91a6e458bd21a94a978d35e44980cd19898','24d66ae2b98b3b339f40a488d3e3207c93c1c0d9'),
    'scripts/sse_original_v2_inputs.py': ('a13d6784f67f68105aaaa021149b2caf7e14c16a','3d499bcd9301889aaf6b121bbd86f1f0133616e2'),
    'scripts/sse_original_v2_models.py': ('e5639c4fed10a164cb02c9e264329982ca3ada73','f175eeac20f1ef6733c5ee0475ded10e19c67037'),
    'scripts/sse_original_v2_replay.py': ('3d913540f6cde5384c0eca9a07ed4c841fbda02d','e4433fdf6d86f7c5d544a4dddc80a2fd6d93f3d9'),
    _ALGOBENCH+'audits/server_inputs.py': ('18abfacac26c8d3eaacf8153fa285b3a291ca774','3c4348055100a36b282b402e2d8c053bd6b1fdc6'),
    _ALGOBENCH+'artifact_io.py': ('59cd7b51f66e5f3f98d9294d66733d492e6c28c3','32c84d76185fee422cc618e01333ab71a374e395'),
    _ALGOBENCH+'formal_accepted_detail_retention.py': ('39c896a84b061e95057cb69013bbe47c33c6babc','b249458c7e808eef2500ee3ff42922f184da03a9'),
    _ALGOBENCH+'formal_artifact_retirement.py': ('5468531972b8a624e6ee11b96cea2498f08ba498','716f5514bae3cd6c92536076d3e4b92fbcdf145e'),
    _ALGOBENCH+'formal_f40_stages.py': ('a38392e6ffca3b5d892f74bef569374046e4c023','cc7bc07b9add8735cefdf981153e361a81e73669'),
    _ALGOBENCH+'formal_large_artifact_retention.py': (None,'b8895b745f713aad535ac7819f65fd6078a73003'),
}


def select_samples(stocks):
    eligible = [row for row in stocks if row['status']=='computed']
    selected = set()
    for star in (False,True):
        board = sorted((row for row in eligible if row['code'].startswith(('688','689'))==star),
            key=lambda row:(row['events'],row['code']))
        if len(board)<12:
            raise ValueError('P75 分板独立样本不足')
        selected.update(row['code'] for row in board[-2:])
        selected.update(board[int(index)]['code'] for index in np.linspace(0,len(board)-3,10))
    heavy = [row['code'] for row in sorted(eligible,key=lambda row:(-row['events'],row['code']))[:7]]
    if len(selected)!=24 or len(heavy)!=7:
        raise ValueError('P75 样本数量改变')
    return sorted(selected),heavy


def exact_values(actual, expected):
    left,right = np.asarray(actual,dtype=np.float64),np.asarray(expected,dtype=np.float64)
    return bool(left.shape==right.shape and np.all((left.view(np.uint64)==right.view(np.uint64))
        |(np.isnan(left)&np.isnan(right))))


def independent_stock_with_pid(item,phase):
    return dict(score_stock(item,phase),worker_pid=os.getpid())


def compare_baseline(args, preflight):
    if args.baseline_output is None:
        return None
    pub = production.publication()
    stores = []
    for root in (args.baseline_output,args.output):
        identity = pub.read_json(root/'factor-bank/run_identity.json')
        if identity['canonical_dates']!=preflight['dates'] or identity['runtime_sha256']!=preflight['runtime_sha256']:
            raise ValueError('三日对照的范围或冻结参数改变')
        stores.append(ReceiptStore(root/'factor-bank',args.hot/'comparison',identity,preflight['manifest'],publisher=pub))
    args.hot.joinpath('comparison').mkdir(exist_ok=True)
    compared = []
    for day in preflight['dates']:
        panels,stocks = [],[]
        for store in stores:
            receipt = store.load(day,'model328')
            if receipt is None:
                raise ValueError('三日对照存在未签收日期')
            panels.append(source_panel_frame(store,next(row for row in receipt['artifacts'] if row['role']=='panel')))
            stocks.append(store.read_json(Path('stock_diagnostics')/(day+'.json'))['stocks'])
        pd.testing.assert_frame_equal(*panels,check_exact=True)
        scientific = lambda rows:[{key:row.get(key) for key in
            ('code','status','reason','input_rows','events','orders','audit','pair_counts','special_positive_gap_edges','censoring')}
            for row in rows]
        if scientific(stocks[0])!=scientific(stocks[1]):
            raise ValueError('并行建钟改变逐股科学身份或候选计数')
        compared.append(dict(date=day,rows=len(panels[0]),columns=340,values_exact=True,order_audits_exact=True))
    return dict(baseline_output=str(args.baseline_output),compared=compared,passed=True)


def independent_acceptance(args, preflight):
    day = '2024-10-29'
    if day not in preflight['dates']:
        raise ValueError('H4 正确性必须包含冻结的 P75 日')
    pub = production.publication()
    identity = pub.read_json(args.output/'factor-bank/run_identity.json')
    store = ReceiptStore(args.output/'factor-bank',args.hot/'factor-bank',identity,preflight['manifest'],publisher=pub)
    receipt = store.load(day,'model328')
    if receipt is None:
        raise ValueError('P75 完整日尚未签收')
    panel = source_panel_frame(store,next(row for row in receipt['artifacts'] if row['role']=='panel'))
    names = [row['model_column'] for row in preflight['manifest']['features']]
    expected = {str(row['code']):row[names].to_numpy(dtype=np.float64) for _,row in panel.iterrows()}
    stocks = store.read_json(Path('stock_diagnostics')/(day+'.json'))['stocks']
    original = {row['code']:row for row in stocks}
    selected,heavy = select_samples(stocks)
    phases = phase_statuses(production.read_day(pub,preflight['phases'][day],scratch=args.hot),preflight['members'][day])
    ledger = ResourceLedger(str(args.hot/'independent-ledger'/args.attempt),16,80*1024**3)
    settings = preflight['resources']['production_pair_sharding']
    initargs = (preflight['runtime_path'],preflight['sources'],args.hot/'clocks',ledger,settings,
        preflight['resources']['f40_candidate_memory_mib']*1024**2)
    initialize_worker(*initargs)
    references,queries,artifacts = [],[],[]
    first = production.counter()
    baseline = compare_baseline(args,preflight)
    audit_root = args.hot/'independent-order-audits'
    for item in production.read_stocks(day,selected,queries):
        lease = ledger.acquire(1,max(64*1024**2,item.input_rows*20000),label='independent-reference')
        if lease is None:
            raise ValueError('独立重算资源准入失败')
        with lease:
            row = score_stock(item,phases[item.code],reference=True,audit_root=audit_root)
        if not exact_values(row.pop('values'),expected[item.code]) or row['audit']!=original[item.code]['audit']:
            raise ValueError('沪市独立评分、NaN、订单身份或完整审计不一致：'+item.code)
        for fragment in row.pop('audit_fragments'):
            local = Path(fragment['path'])
            target = args.output/'independent-order-audits'/local.relative_to(audit_root)
            size = local.stat().st_size
            if size>128*1024**2:
                raise ValueError('单股派生审计超过有界预算')
            digest = publish_file(local,target,object_publication=pub,prepare_parent=False)
            artifacts.append({**fragment,'path':str(target),'sha256':digest,'bytes':size})
        references.append(row)
        production.check_storage(args)
        print(json.dumps(dict(event='sse_independent_stock',code=item.code,passed=True,
            seconds=row['wall_seconds'])),flush=True)
    if sorted(row['code'] for row in references)!=selected:
        raise ValueError('独立重算覆盖不足')
    reverse_queries = []
    context = multiprocessing.get_context('forkserver')
    reverse_settings = dict(settings,max_shards=3)
    reverse_initargs = (*initargs[:4],reverse_settings,initargs[5])
    with ProcessPoolExecutor(max_workers=4,mp_context=context,initializer=initialize_worker,initargs=reverse_initargs) as pool:
        shared = SharedCompute(pool,workers=16,memory_bytes=80*1024**3,resource_ledger=ledger)
        tasks = []
        with shared.extraction(4):
            for item in production.read_stocks(day,sorted(heavy),reverse_queries,priority_codes=list(reversed(heavy))):
                while shared.snapshot()['active_tasks']>=4:
                    shared.wait_change()
                while True:
                    task = shared.try_submit(max(64*1024**2,item.input_rows*20000),independent_stock_with_pid,item,phases[item.code])
                    if task is not None:
                        tasks.append(task)
                        break
                    shared.wait_change()
        reversed_rows = [task.result() for task in tasks]
    for row in reversed_rows:
        if not exact_values(row.pop('values'),expected[row['code']]) or row['audit']!=original[row['code']]['audit']:
            raise ValueError('沪市四进程倒序重算不一致：'+row['code'])
    if set(row['code'] for row in reversed_rows)!=set(heavy):
        raise ValueError('重股倒序覆盖不足')
    return production.save(args,Path('independent-acceptance.json'),dict(passed=True,date=day,
        independent_codes=selected,heavy_codes=heavy,reference_mode='reference',compared_columns=340,
        values_exact=True,nan_positions_exact=True,order_audits_exact=True,
        production_worker_limit=16,reverse_worker_limit=4,reversed_priority=list(reversed(heavy)),
        reverse_dispatch_order=[row['code'] for row in reversed_rows],
        reverse_worker_pids=sorted({row['worker_pid'] for row in reversed_rows}),
        baseline_comparison=baseline,
        references=references,reversed_stocks=reversed_rows,audit_artifacts=artifacts,
        queries=queries,reverse_queries=reverse_queries,measurement=production.delta(first)))


def project(preflight, complete):
    accepted = complete['accepted']
    if len(accepted)!=3 or any(row['reused'] for row in accepted):
        raise ValueError('工期外推要求三个全新完整生产日')
    work = preflight['workload']['days']
    if isinstance(work,dict):
        work = [dict(date=day,**row) for day,row in work.items()]
    by_day = {row['date']:row for row in work}
    if len(by_day)!=601:
        raise ValueError('全期代理量缺少日期')
    proxies = np.array([by_day[row['date']]['proxy'] for row in accepted],dtype=float)
    rows = np.array([row['worker']['input_rows'] for row in accepted],dtype=float)
    workers = np.array([row['worker']['worker_cpu_seconds'] for row in accepted],dtype=float)
    batch = complete['measurement']
    overhead = batch['cpu_seconds']-float(workers.sum())
    if overhead<0:
        raise ValueError('父子 CPU 计量超过 scope 总量')
    cpu = workers+overhead*rows/rows.sum()
    rates = cpu/proxies
    full_proxy = sum(row['proxy'] for row in by_day.values())
    full_cpu = float(cpu.sum()/proxies.sum()*full_proxy)
    first,last = accepted[1]['dispatch'],accepted[2]['dispatch']
    cycle_wall = last['clock']-first['clock']
    cycle_cpu = last['cpu_seconds']-first['cpu_seconds']
    if cycle_wall<=0 or cycle_cpu<=0:
        raise ValueError('缺少完整日派发周期')
    cycle_cores = cycle_cpu/cycle_wall
    batch_cores = batch['effective_cores']
    if not 0<cycle_cores<=16.2 or not 0<batch_cores<=16.2:
        raise ValueError('实际有效核计量异常')
    effective = min(16.,cycle_cores)
    fill_drain = max(0.,batch['wall_seconds']-batch['cpu_seconds']/effective)
    estimates = [full_cpu/effective+fill_drain,
        float(rates.min()*full_proxy/max(batch_cores,cycle_cores))+fill_drain,
        float(rates.max()*full_proxy/min(batch_cores,cycle_cores))+fill_drain]
    loo = []
    for index in range(3):
        others = np.arange(3)!=index
        predicted = cpu[others].sum()/proxies[others].sum()*proxies[index]
        loo.append(float((predicted-cpu[index])/cpu[index]))
    return dict(schema_version='sse-public340-601day-projection-v1',dates=[row['date'] for row in accepted],
        full_days=601,full_stock_days=1370521,full_proxy=full_proxy,proxy_name=preflight['workload'].get('proxy'),
        samples=[dict(date=row['date'],proxy=float(p),cpu_seconds=float(c),worker_cpu_seconds=float(w))
            for row,p,c,w in zip(accepted,proxies,cpu,workers)],
        scope_measurement=batch,coordinator_cpu_seconds=overhead,
        correlation=float(np.corrcoef(proxies,cpu)[0,1]),leave_one_out_relative_errors=loo,
        complete_dispatch_cycle=dict(wall_seconds=cycle_wall,cpu_seconds=cycle_cpu,effective_cores=cycle_cores),
        full_cpu_seconds=full_cpu,ideal_16core_seconds=full_cpu/16,fill_drain_seconds=fill_drain,
        point_hours=estimates[0]/3600,scenario_hours=[min(estimates)/3600,max(estimates)/3600],
        scenario_interpretation='实测单位代理成本和完整周期有效核包络；不是统计置信区间或极端长尾上界',
        trading_freeze_seconds_included=0,formal_601_started=False,
        limitations=['三日样本尚不能约束全期极端候选分布、长期缓存和故障恢复',
            '取数含建钟与正式评分两遍；数据库冷缓存状态无法由客户端证明',
            '工期为计算业务时间，按实际启动日期另计交易冻结和外部等待'])


def cold_read_scenario(args,preflight,complete):
    path = production.MOUNT/'outputs/sirui/sse-h2-h3-speed-20261027/sql-grade-workload-r11-shared-b100-current-3.json'
    source,digest = production.publication().read_json(path,with_sha256=True)
    if (digest!='096d43afea99bb3c796711bc33caabdb43d12b0feacd7b0c62e0fd7403999a42'
            or source['configuration']['limit']!=3 or source['page_workload_target']!=1.
            or {table['parser_threads_per_query'] for row in source['records'] for table in row['telemetry']['tables']}!={4}):
        raise ValueError('历史冷供给的来源、账户额度或解析线程不匹配')
    throughput = sum(row['rows'] for row in source['records'])/sum(row['seconds'] for row in source['records'])
    proxy = {row['date']:row['proxy'] for row in preflight['workload']['days']}
    samples = []
    for row in complete['accepted']:
        day = row['date']
        clock = json.loads((args.hot/'clocks'/day/'clock.json').read_text(encoding='utf-8'))
        samples.append(dict(date=day,clock_rows=sum(query['read_rows'] for query in clock['queries']),
            scoring_rows=sum(query['read_rows'] for query in row['worker']['queries'])))
    scale = sum(proxy.values())/sum(proxy[row['date']] for row in samples)
    full_rows = sum(row['clock_rows']+row['scoring_rows'] for row in samples)*scale
    return dict(source_path=str(path),source_sha256=digest,dates=[row['date'] for row in source['records']],
        sql_limit=3,parser_threads=4,measured_rows_per_second=throughput,samples=samples,
        extrapolated_read_rows=full_rows,whole_period_supply_hours=full_rows/throughput/3600,
        interpretation='历史首次读取吞吐下的两遍供给情景；已测并发吞吐，不再除以三；非物理下限',
        narrower_clock_projection_included=True,server_cache_state_unverified=True)


def verify_recovery(args,preflight):
    pub = production.publication()
    identity = pub.read_json(args.output/'factor-bank/run_identity.json')
    store = ReceiptStore(args.output/'factor-bank',args.hot/'factor-bank',identity,preflight['manifest'],publisher=pub)
    store.hot_root.mkdir(parents=True,exist_ok=True)
    first = production.counter()
    records,pending = [],[]
    class NoCompute:
        def __getattr__(self,name):
            raise ValueError('已签收日恢复不应访问取数或计算资源：'+name)
    for day in preflight['dates']:
        if store.load(day,'model328') is None:
            sources = {source:store.load(day,source) for source in production.SOURCES}
            if not all(sources.values()):
                pending.append(dict(date=day,accepted_sources=[source for source,row in sources.items() if row],
                    status='requires_missing_source_computation'))
                continue
            started = production.business_clock()
            receipt = production.merge_factor_sources(store,day,args.attempt,codes=preflight['members'][day],
                started=started,prepare_parent=False)
            store.accept_completed_day(receipt,started=started,fresh_sources=False)
            records.append(dict(date=day,receipt_sha256=store.receipt_hash(day,'model328'),
                reused=True,merged_accepted_sources=True,complete_business_timing=False,
                recovery_wall_seconds=production.business_clock()-started))
            continue
        called = []
        result = production.collect_day(args,preflight,store,NoCompute(),day,lambda:called.append(day))
        if result['existing'] is None or called!=[day]:
            raise ValueError('已签收日未从正式恢复分支复用')
        records.append(dict(date=day,receipt_sha256=store.receipt_hash(day,'model328'),
            reused=True,measurement=production.delta(result['first'])))
    return production.save(args,Path('recovery')/(args.attempt+'.json'),dict(passed=True,
        records=records,measurement=production.delta(first),raw_queries=0,stock_recomputations=0,
        pending_dates=pending,complete_coverage=not pending,
        scope='真实完整日恢复与完整已签收来源合并；缺少来源的日期保持待计算；未代替 601 日恢复规模测量'))


def postcheck_changes_compatible(changed):
    allowed = {'scripts/benchmark_sse_public340_factor_production.py',
        'scripts/tests/test_benchmark_sse_public340_factor_production.py'}
    return all(name in allowed or name.startswith('reports/')
        or (name.endswith('.md') and name.startswith(('PLAN/','docs/','research/')))
        or (name.startswith('research/factor-candidates/') and Path(name).suffix in ('.yaml','.json'))
        for name in changed)


def storage_reader_compatibility(args,preflight,changed):
    qualified = []
    for name in changed:
        if name not in _REVIEWED_STORAGE_BLOBS:
            continue
        observed = []
        for revision in (preflight['revision'],args.expected_revision):
            result = subprocess.run(['git','rev-parse',revision+':'+name],cwd=production.ROOT,
                capture_output=True,text=True)
            observed.append(result.stdout.strip() if result.returncode==0 else None)
        if tuple(observed)!=_REVIEWED_STORAGE_BLOBS[name]:
            raise ValueError('历史存储读取的已审指纹改变：'+name)
        qualified.append(dict(path=name,source_blob=observed[0],postcheck_blob=observed[1]))
    if not qualified:
        return dict(files=[],input_paths=[])
    from algobench.formal_large_artifact_retention import split_path
    runtime = json.loads(Path(preflight['runtime_path']).read_text(encoding='utf-8'))
    paths = [str(production.RUNTIME_ROOT/'runtime_parameters.json'),str(production.PHASE_ROOT/'catalog.json'),
        str(args.output/'factor-bank/run_identity.json'),
        str(production.MOUNT/'outputs/sirui/sse-h2-h3-speed-20261027/sql-grade-workload-r11-shared-b100-current-3.json'),
        *(row['path'] for row in runtime['source_files'].values()),
        *(row['path'] for row in preflight['phases'].values())]
    if args.baseline_output is not None:
        paths.append(str(args.baseline_output/'factor-bank/run_identity.json'))
    for path in paths:
        try:
            split_path(path)
        except ValueError:
            continue
        raise ValueError('后验输入进入已迁移的历史对象类别：'+path)
    return dict(files=qualified,input_paths=paths,all_inputs_outside_retention_categories=True,
        reason='逐函数评核确认仅扩展历史迁移读取；原数值引擎、公开输入、评分和矩阵归约文件保持相同字节')


def measurement_preflight(args):
    value = json.loads((args.control/'preflight.json').read_text(encoding='utf-8'))
    source = value['revision']
    changed = subprocess.check_output(['git','diff','--name-only','-z',source,args.expected_revision],
        cwd=production.ROOT).decode('utf-8').strip('\0').split('\0')
    changed = [name for name in changed if name]
    frozen = copy(args)
    frozen.expected_revision = source
    preflight = production.load_preflight(frozen)
    storage = storage_reader_compatibility(args,preflight,changed)
    storage_paths = {row['path'] for row in storage['files']}
    if not postcheck_changes_compatible([name for name in changed if name not in storage_paths]):
        raise ValueError('三日生产之后的计算依赖改变，不能直接沿用测速收据')
    production.save(args,Path('postcheck-code-compatibility')/(args.attempt+'.json'),
        dict(production_revision=source,postcheck_revision=args.expected_revision,
            changed_files=changed,numeric_compute_dependencies_unchanged=True,
            storage_reader_compatibility=storage))
    return preflight


def main(argv=None):
    parser = production.parser(commands=('accept','project','recover'))
    parser.add_argument('--baseline-output',type=Path)
    args = parser.parse_args(argv)
    production.revision(args.expected_revision)
    preflight = measurement_preflight(args)
    if args.command=='accept':
        return independent_acceptance(args,preflight)
    if args.command=='recover':
        return verify_recovery(args,preflight)
    complete = production.publication().read_json(args.output/'complete.json')
    value = project(preflight,complete)
    value['cold_read_scenario'] = cold_read_scenario(args,preflight,complete)
    value['point_hours'] = max(value['point_hours'],value['cold_read_scenario']['whole_period_supply_hours'])
    value['storage'] = production.check_storage(args)
    return production.save(args,Path('projection.json'),value)


if __name__=='__main__':
    main()
