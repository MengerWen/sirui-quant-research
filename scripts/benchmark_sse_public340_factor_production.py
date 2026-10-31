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
    first = production.counter()
    records = []
    class NoCompute:
        def __getattr__(self,name):
            raise ValueError('已签收日恢复不应访问取数或计算资源：'+name)
    for day in preflight['dates']:
        called = []
        result = production.collect_day(args,preflight,store,NoCompute(),day,lambda:called.append(day))
        if result['existing'] is None or called!=[day]:
            raise ValueError('已签收日未从正式恢复分支复用')
        records.append(dict(date=day,receipt_sha256=store.receipt_hash(day,'model328'),
            reused=True,measurement=production.delta(result['first'])))
    return production.save(args,Path('recovery')/(args.attempt+'.json'),dict(passed=True,
        records=records,measurement=production.delta(first),raw_queries=0,stock_recomputations=0,
        scope='三个真实完整日的来源、对象内容、日签收与正式 collect_day 恢复分支；未代替 601 日恢复规模测量'))


def postcheck_changes_compatible(changed):
    allowed = {'scripts/benchmark_sse_public340_factor_production.py',
        'scripts/tests/test_benchmark_sse_public340_factor_production.py'}
    return all(name in allowed or name.startswith('reports/')
        or (name.endswith('.md') and name.startswith(('PLAN/','docs/','research/')))
        or (name.startswith('research/factor-candidates/') and Path(name).suffix in ('.yaml','.json'))
        for name in changed)


def measurement_preflight(args):
    value = json.loads((args.control/'preflight.json').read_text(encoding='utf-8'))
    source = value['revision']
    changed = subprocess.check_output(['git','diff','--name-only',source,args.expected_revision],
        cwd=production.ROOT,text=True).splitlines()
    if not postcheck_changes_compatible(changed):
        raise ValueError('三日生产之后的计算依赖改变，不能直接沿用测速收据')
    frozen = copy(args)
    frozen.expected_revision = source
    preflight = production.load_preflight(frozen)
    production.save(args,Path('postcheck-code-compatibility')/(args.attempt+'.json'),
        dict(production_revision=source,postcheck_revision=args.expected_revision,
            changed_files=changed,compute_dependencies_unchanged=True))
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
