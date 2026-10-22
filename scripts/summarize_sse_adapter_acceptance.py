"""汇总沪市适配器验收，只保留有界证据；精确退役本任务的临时输入。"""
from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess

ROOT = Path('/home/wenjie/hdd-store/outputs/sirui/sse-adapter-20261023')


def read(path):
    path = Path(path)
    return json.loads(gzip.decompress(path.read_bytes()) if path.suffix == '.gz' else path.read_bytes())


def sha(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write(path, value):
    raw = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode()
    if len(raw) > 4*1024**2:
        raise ValueError('summary exceeds four MiB')
    path.write_bytes(raw)
    if read(path) != value:
        raise ValueError('summary readback differs')


def phase_summary(records):
    grouped = defaultdict(list)
    for row in records:
        phases = dict(row.get('phases', row.get('adapter_phases', {})))
        if 'engine' in row:
            phases['engine'] = row['engine']
        for name, measurement in phases.items():
            if isinstance(measurement, dict) and 'cpu_seconds' in measurement:
                grouped[name].append(measurement)
    result = {}
    for name, rows in grouped.items():
        intervals = sorted((r['started_monotonic'], r['ended_monotonic']) for r in rows
            if 'started_monotonic' in r and 'ended_monotonic' in r)
        union, end = 0., None
        for left, right in intervals:
            union += max(0., right-max(left, end if end is not None else left))
            end = max(right, end if end is not None else right)
        result[name] = dict(tasks=len(rows), cpu_seconds=sum(r['cpu_seconds'] for r in rows),
            summed_worker_wall_seconds=sum(r['wall_seconds'] for r in rows),
            wall_union_seconds=union if intervals else None,
            wall_span_seconds=max(r for _,r in intervals)-min(l for l,_ in intervals) if intervals else None)
    return result


def summary():
    result = dict(created_utc=datetime.now(timezone.utc).isoformat(), task_root=str(ROOT))
    prepare = read(ROOT/'prepare.json')
    result['prepare'] = {k:prepare[k] for k in ('revision','phase_comparison','phase_timing','clock_timing')}
    query = prepare['phase_query']
    result['phase_query'] = dict(source=query['source'], date=query['date'], pages=len(query['pages']),
        rows=sum(p['rows'] for p in query['pages']), bytes=sum(p['bytes_read'] for p in query['pages']))
    runpy.run_path(str(Path(__file__).with_name('_bootstrap.py')))
    from algobench.sse_channel_sequence import ChannelSequenceIndex, EQUITY_CLOCK, descriptive_kappas
    indices = []
    for item in prepare['indices']:
        if sha(item['path']) != item['sha256']:
            raise ValueError('STOP_CACHE_SHA256: '+item['path'])
        indices.append(ChannelSequenceIndex.load(item['path'],expected_clock=EQUITY_CLOCK))
    result['clock'] = dict(kappa_enabled=False, descriptive_kappas=descriptive_kappas(indices),
        channels=[dict(channel=i.channel_no, completeness=i.completeness, identity=i.identity) for i in indices])
    loop_path = ROOT/'loop-inputs.json.gz'
    if loop_path.exists():
        loop = read(loop_path)
        rows = loop['records']
        result['loop'] = dict(revision=loop['revision'], stocks=len(rows),
            statuses=dict(Counter(r['status'] for r in rows)), sample=loop['sample'],
            pure_birth_sequence_differences=sum(r.get('pure_birth_sequence_differences',0) for r in rows),
            publication_totals=loop['publication_totals'], phases=phase_summary(rows),
            timing={k:loop[k] for k in ('publication_timing','clock_timing','input_timing')},
            errors=[{k:v for k,v in r.items() if k in ('code','error','traceback')} for r in rows if r['status']=='error'][:30])
        result['loop']['columns'] = len(loop['identity']['columns'])
        result['loop']['compared_rows'] = {k:sum(r['truth'][k]['rows'][0] for r in rows if 'truth' in r)
            for k in ('events','lifecycle','event_prestate','poststate')}
        result['loop']['event_row_differences'] = [dict(code=r['code'],
            delta=r['truth']['events']['rows'][0]-r['truth']['events']['rows'][1],
            zero_fill_market=r['publication']['zero_fill_market'], own_best_unrested=r['publication']['own_best_unrested'])
            for r in rows if 'truth' in r and r['truth']['events']['rows'][0]!=r['truth']['events']['rows'][1]]
        substitution = Path(__file__).resolve().parents[1]/'因子/algobench/src/algobench/sse_visible_input.py'
        tree = ast.parse(substitution.read_text())
        function = next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='substitute_public_input')
        loads = [n for n in ast.walk(function) if isinstance(n,ast.Name) and n.id=='variant' and isinstance(n.ctx,ast.Load)]
        options = [n for n in ast.walk(function) if isinstance(n,ast.keyword) and n.arg=='response_variant' and n.value in loads]
        if len(loads)!=1 or len(options)!=1:
            raise ValueError('variant equivalence requires renewed validation')
        result['loop']['variant_equivalence'] = dict(variants=['px','act'], source_sha256=sha(substitution),
            verified='variant 仅写入 FactorInputOptions.response_variant；两版本四张表、attrs、dtype、缺失位和后态共用已计算的全市场指纹；引擎两版本分别实际运行')
        comparisons = {}
        for clock in ('truth','equity'):
            tables = {}
            for name in ('events','lifecycle','event_prestate','poststate'):
                parts = [r[clock][name] for r in rows if clock in r]
                tables[name] = dict(compared=len(parts), unequal=sum(not p['equal'] for p in parts),
                    index_unequal=sum(not p['index_equal'] for p in parts),
                    column_order_unequal=sum(not p['column_order'] for p in parts),
                    row_count_unequal=sum(p['rows'][0]!=p['rows'][1] for p in parts),
                    changed_columns=dict(Counter(c for p in parts for c in p['changed_columns'])),
                    dtype_differences=dict(Counter(c for p in parts for c in p['dtype_differences'])),
                    attrs_changed=dict(Counter(c for p in parts for c in p['attrs_changed'])))
            comparisons[clock] = tables
        result['loop']['comparisons'] = comparisons
    engines_path = ROOT/'loop-engines.json.gz'
    if engines_path.exists():
        import csv
        engines = read(engines_path)
        columns = list(csv.DictReader((ROOT/'loop-engine-columns.csv').open()))
        result['engines'] = dict(revision=engines['revision'], timing=engines['timing'],
            statuses=dict(Counter(r['status'] for r in engines['records'])), failures=engines['failures'][:30],
            columns={v+'/'+c:dict(compared=sum(r['variant']==v and r['clock']==c for r in columns),
                unequal=sum(int(r['changed'])>0 for r in columns if r['variant']==v and r['clock']==c),
                maximum_affected_fraction=max((float(r['affected_fraction']) for r in columns if r['variant']==v and r['clock']==c),default=0.))
                for v in ('px','act') for c in ('H_truth','H_equity')})
    smoke_path = ROOT/'smoke.json.gz'
    if smoke_path.exists():
        smoke = read(smoke_path)
        result['smoke'] = dict(revision=smoke['revision'], label=smoke['label'],
            status_counts=smoke['status_counts'], timing=smoke['timing'],
            phases=phase_summary(smoke['records']), inventory=smoke['inventory'],
            exclusions=[dict(code=r['code'],variant=r['variant'],reason=r['reason']) for r in smoke['records'] if r['status']=='excluded'],
            failures=[{k:v for k,v in r.items() if k in ('code','variant','error','traceback','reproduction')} for r in smoke['records'] if r['status']=='error'][:30],
            full_vectors_persisted=smoke['full_vectors_persisted'])
    if (ROOT/'regression.json.gz').exists():
        regression = read(ROOT/'regression.json.gz')
        result['regression'] = {k:regression[k] for k in ('revision','reference','depth_reference','timing','records','default_replay')}
    guards = []
    for pointer in sorted([*ROOT.glob('*.pointer'), *ROOT.glob('*-guard.json')]):
        path = Path(pointer.read_text().strip())
        value = read(path)
        guards.append(dict(pointer=str(pointer), manifest=str(path), sha256=sha(path),
            **{k:value.get(k) for k in ('name','git_revision','start_ts','end_ts','exit_code','cpu_quota','memory_max',
                'memory_high','memory_swap_max','termination_reason','resource_usage','scope','trading_window')}))
    result['guards'] = guards
    result['guard_wall_seconds'] = sum((datetime.fromisoformat(g['end_ts'])-datetime.fromisoformat(g['start_ts'])).total_seconds()
        for g in guards if g.get('end_ts') and g.get('start_ts'))
    for name in ('default-resolution-audit','loop-batch-budget-snapshot'):
        path = ROOT/(name+'.json')
        if path.exists():
            result[name] = read(path)
    write(ROOT/'summary.json', result)
    print(json.dumps({k:result.get(k) for k in ('loop','engines')},ensure_ascii=False)[:2500])


def retirement_plan():
    summary_path = ROOT/'summary.json'
    summary_value = read(summary_path)
    if 'smoke' not in summary_value or 'regression' not in summary_value:
        raise ValueError('smoke and regression summaries must be durable before retirement')
    admission = read(ROOT/'prepare.json')
    targets = [dict(path=str(ROOT/'phases.parquet'), sha256=admission['phases_sha256']), *admission['indices']]
    for item in targets:
        path = Path(item['path'])
        if ROOT.resolve() not in path.resolve().parents or path.is_symlink() or path.stat().st_uid != os.getuid():
            raise ValueError('retirement boundary/owner/link differs: '+str(path))
        if sha(path) != item['sha256']:
            raise ValueError('STOP_CACHE_SHA256: '+str(path))
        item.update(bytes=path.stat().st_size, device=path.stat().st_dev, owner=path.stat().st_uid)
    write(ROOT/'retirement-plan.json',dict(summary_sha256=sha(summary_path), targets=targets,
        restore='prepare.json 的逐片 SHA 来源、认证 Q1 和 build_channel_index；重新构建，不保存相同字节恢复副本',
        ability_lost='不再从本任务暂存直接重跑冒烟；摘要、逐股哈希、计数、异常和资源证据仍有效'))


def retire():
    plan = read(ROOT/'retirement-plan.json')
    if sha(ROOT/'summary.json') != plan['summary_sha256']:
        raise ValueError('retained summary changed')
    for item in plan['targets']:
        path = Path(item['path'])
        if path.exists():
            if path.is_symlink() or path.stat().st_uid != item['owner'] or path.stat().st_dev != item['device'] or sha(path) != item['sha256']:
                raise ValueError('retirement identity differs: '+str(path))
            path.unlink()
        if path.exists():
            raise ValueError('target remains: '+str(path))
    print(json.dumps(dict(deleted=len(plan['targets']), absent=True)))


def closeout():
    plan = read(ROOT/'retirement-plan.json')
    if any(Path(i['path']).exists() for i in plan['targets']):
        raise ValueError('retired input remains')
    if sha(ROOT/'summary.json') != plan['summary_sha256']:
        raise ValueError('retained summary changed')
    write(ROOT/'storage-closeout.json',dict(state='retired_inputs', targets=plan['targets'],
        summary_sha256=sha(ROOT/'summary.json'), deleted_logical_bytes=sum(i['bytes'] for i in plan['targets']),
        absent=True, restore=plan['restore'], ability_lost=plan['ability_lost']))


def final_state():
    """收尾只读已签收摘要；临时输入退役后也可核对。"""
    close = read(ROOT/'storage-closeout.json')
    if sha(ROOT/'summary.json')!=close['summary_sha256'] or any(Path(t['path']).exists() for t in close['targets']):
        raise ValueError('retained summary or retired input state differs')
    hot = Path('/tmp/wenjie-sse-adapter-20261023')
    if hot.exists():
        raise ValueError('task hot root remains')
    guards = []
    for pointer in sorted([*ROOT.glob('*.pointer'),*ROOT.glob('*-guard.json')]):
        path = Path(pointer.read_text().strip())
        value = read(path)
        wall = (datetime.fromisoformat(value['end_ts'])-datetime.fromisoformat(value['start_ts'])).total_seconds()
        guards.append(dict(pointer=str(pointer),manifest=str(path),sha256=sha(path),wall_seconds=wall,
            **{k:value.get(k) for k in ('name','git_revision','exit_code','resource_usage','scope','memory_max',
                'memory_high','memory_swap_max','cpu_quota','termination_reason','trading_window')}))
    a6 = {'sse-adapter-loop-probe','sse-adapter-diagnose','sse-adapter-diagnose-final','sse-adapter-engine-probe',
        'sse-adapter-loop-full','sse-adapter-publication-check','sse-adapter-publication-check2',
        'sse-adapter-loop-batch','sse-adapter-loop-completion'}
    cleanup = []
    for path in (ROOT/'cleanup/2026-06-30.json',ROOT/'cleanup-evidence/smoke-probe/cleanup/2026-06-30.json',ROOT/'cleanup-evidence/smoke/cleanup/2026-06-30.json'):
        value = read(path)
        if not value['root_absent']:
            raise ValueError('stage hot cleanup incomplete')
        cleanup.append(dict(path=str(path),sha256=sha(path),**value))
    inventory = []
    for path in sorted(ROOT.rglob('*')):
        if not path.is_file() or path.name.startswith('final-state'):
            continue
        if path.suffix not in ('.json','.gz','.log','.pointer','.csv','.txt'):
            raise ValueError('unexpected retained payload: '+str(path))
        inventory.append(dict(path=str(path.relative_to(ROOT)),bytes=path.stat().st_size,sha256=sha(path)))
    value = dict(created_utc=datetime.now(timezone.utc).isoformat(),
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        branch=subprocess.check_output(['git','branch','--show-current'],text=True).strip(),
        worktree_clean=not subprocess.check_output(['git','status','--porcelain'],text=True).strip(),
        retained_summary_sha256=sha(ROOT/'summary.json'),retired_inputs=close,
        hot_root_absent=True,hot_cleanup=cleanup,guards=guards,
        guard_wall_seconds=sum(g['wall_seconds'] for g in guards),
        a6_guard_wall_seconds=sum(g['wall_seconds'] for g in guards if g['name'] in a6),
        retained_logical_bytes_before_this_receipt=sum(i['bytes'] for i in inventory),
        inventory=inventory,inventory_excludes='final-state* 导出自身；其日志由 guard 单独签收',
        input_retirement_reader='retired-reader.log: explicit retired-input error before any cache load',
        scope='本任务前缀的逻辑字节；非全桶可用容量；原缓存、r3 Q1、参考与其他任务未删除')
    write(ROOT/'final-state.json',value)
    print(json.dumps({k:value[k] for k in ('revision','guard_wall_seconds','a6_guard_wall_seconds','retained_logical_bytes_before_this_receipt')}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode',choices=('summary','retirement-plan','retire','closeout','final-state'))
    args = parser.parse_args()
    if os.name != 'posix' or os.environ.get('USER') != 'wenjie':
        parser.error('只能在 wenjie 执行')
    {'summary':summary,'retirement-plan':retirement_plan,'retire':retire,'closeout':closeout,'final-state':final_state}[args.mode]()


if __name__ == '__main__':
    main()
