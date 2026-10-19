"""Real-stock forward throughput including verified inputs and durable readback."""
from __future__ import annotations
import argparse
import ast
import cProfile
import hashlib
import json
import os
from pathlib import Path
import pstats
import subprocess
import types
from functools import lru_cache
from time import perf_counter
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import sha, write
from sse_original_v2_inputs import ROOT,save_payload
import sse_original_v2_forward as current

REFERENCE='57e5a2207761828a976e5f8b6b50259b41c7f5d9'
BASE=Path('/tmp/wenjie-sse-original-v2-20261013')


@lru_cache(maxsize=1)
def reference_runner():
    repo=Path(current.__file__).parents[1]
    validation=types.ModuleType('_sse_forward_validation_reference')
    source=subprocess.check_output(['git','show',REFERENCE+':因子/algobench/src/algobench/sse_order_validation.py'],cwd=repo)
    validation.__package__='algobench'
    import sys
    sys.modules[validation.__name__]=validation
    exec(compile(source,str(repo/'因子/algobench/src/algobench/sse_order_validation.py'),'exec'),validation.__dict__)
    runner=types.ModuleType('_sse_forward_benchmark_reference')
    runner.__file__=current.__file__
    source=subprocess.check_output(['git','show',REFERENCE+':scripts/sse_original_v2_forward.py'],cwd=repo)
    exec(compile(source,runner.__file__,'exec'),runner.__dict__)
    runner.forward_scenarios=validation.forward_scenarios
    runner.scientific_stock=runner.forward_stock
    return runner


def reference_stock(payload):
    return reference_runner().scientific_stock(payload)


def scope_cpu():
    name=next(row.split(':',2)[2].strip() for row in Path('/proc/self/cgroup').read_text().splitlines() if row.startswith('0:'))
    root=Path('/sys/fs/cgroup')/name.lstrip('/')
    return int(dict(row.split() for row in (root/'cpu.stat').read_text().splitlines())['usage_usec'])/1e6,int((root/'memory.peak').read_text())


def scientific_result(result):
    return {k:v for k,v in result.items() if k not in ('seconds','input_sha256')}


def run(day,workers,backend,stocks,output,*,profile=False):
    if os.environ.get('USER')!='wenjie':raise RuntimeError('real-stock benchmark requires wenjie')
    output=Path(output)
    output.parent.mkdir(parents=True,exist_ok=True)
    work=output.with_suffix('')
    if work.exists():raise ValueError('benchmark output must be fresh to compute every selected stock')
    reference={p.stem:json.loads(p.read_text()) for p in (BASE/'forward'/day).glob('[0-9]*.json')}
    names=sorted(reference)
    if len(names)<stocks:raise ValueError('insufficient complete golden stock results')
    # Even spacing includes both main-board and STAR stocks without choosing fast receipts.
    selected=[names[j*(len(names)-1)//(stocks-1)] for j in range(stocks)] if stocks>1 else names[:1]
    runner=current
    if backend=='reference':
        runner=reference_runner()
        runner.forward_stock=reference_stock
    original_stage=current.stage_inputs
    if backend=='reference':
        source=subprocess.check_output(['git','show',REFERENCE+':scripts/sse_original_v2_replay.py'],cwd=Path(current.__file__).parents[1])
        node=next(f for f in ast.parse(source).body if isinstance(f,ast.FunctionDef) and f.name=='stage_inputs')
        namespace=dict(current.stage_inputs.__globals__)
        exec(compile(ast.Module(body=[node],type_ignores=[]),'<reference-stage>','exec'),namespace)
        original_stage=namespace['stage_inputs']
    def staged(entry,out):
        manifests,codes=original_stage(entry,BASE/'forward'/day)
        if not set(selected)<=set(codes):raise ValueError('benchmark golden coverage differs from source')
        return manifests,selected
    runner.stage_inputs=staged
    def publish(local,target,root):
        return save_payload(local,Path(root)/'forward-performance-benchmark'/work.name/day/Path(target).name,root)
    runner.save_payload=publish
    cpu,_=scope_cpu();started=perf_counter()
    profiler=cProfile.Profile() if profile else None
    if profiler:profiler.enable()
    try:
        summary=runner.run_forward([day],root=ROOT,work=work,workers=workers)
    finally:
        if profiler:
            profiler.disable();profiler.dump_stats(str(output.with_suffix('.pstats')))
            with output.with_suffix('.profile.txt').open('w') as stream:
                pstats.Stats(profiler,stream=stream).strip_dirs().sort_stats('cumulative').print_stats(35)
    elapsed=perf_counter()-started;after,peak=scope_cpu()
    for code in selected:
        actual=json.loads((work/day/(code+'.json')).read_text())
        if scientific_result(actual)!=scientific_result(reference[code]):
            raise AssertionError('forward science differs for '+code)
    record=summary['days'][0]
    result=dict(schema='sse-forward-full-pipeline-benchmark-v1',date=day,backend=backend,workers=workers,profile_enabled=profile,
        stocks=stocks,selected_codes_sha256=hashlib.sha256(json.dumps(selected).encode()).hexdigest(),
        source_results_sha256=hashlib.sha256(json.dumps([scientific_result(reference[c]) for c in selected],sort_keys=True).encode()).hexdigest(),
        exact_equal=True,seconds=elapsed,cpu_seconds=after-cpu,effective_cores=(after-cpu)/elapsed,
        scope_peak_bytes=peak,orders=record['expected_orders'],computed_stocks=record.get('computed_stocks',stocks),
        preparation_seconds=record.get('preparation_seconds'),compute_seconds=record.get('compute_seconds'),
        durable_detail=record['private_details'],reference_revision=REFERENCE,runner_sha256=sha(Path(__file__)))
    write(output,result);print(json.dumps(result),flush=True)
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--date',default='2026-01-05')
    p.add_argument('--workers',type=int,choices=(1,4,8,16),required=True)
    p.add_argument('--backend',choices=('reference','shared-arrow'),required=True)
    p.add_argument('--stocks',type=int,default=128)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--profile',action='store_true')
    a=p.parse_args();run(a.date,a.workers,a.backend,a.stocks,a.output,profile=a.profile)
