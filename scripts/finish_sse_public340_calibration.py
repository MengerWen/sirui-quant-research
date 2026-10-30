"""Finish signed SSE calibration stages with daily-group depth memory admission."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess

import _bootstrap
from algobench import formal_sse_structural_reduction as reduction
from algobench.formal_sse_calibration_records import read_day_receipt
from run_sse_public340_calibration import (
    Calibration, PhaseSampler, adapter, active_monotonic, check_signed, parse_args, signed,
)

DEPTH = 'f85.two_sided_best_depth'
POLICY = 'sse-daily-merged-depth-support-v1'
NAMES = ('f16.queue_improvement_ratio','f16.price_priority_ticks','f31.bottleneck_quality',
    'lambda42.best_R',DEPTH,'lambda_RV.v32','p03.depletion','lambda42_px','lambda42_act')


def daily_group_admission(descriptors, names, *, include_depth=False, original=None, evidence=None):
    original = original or reduction.support_memory_admission
    counts = dict(stock_items=0, daily_global_items=0, dates=0)
    def checked():
        for entries in descriptors:
            stocks = sum(int(v['length']) for v in entries if v['kind']=='stock' and v['name']==DEPTH)
            global_runs = [int(v['length']) for v in entries if v['kind']=='support' and v['name']==DEPTH]
            if include_depth and (len(global_runs)!=1 or not 0 < global_runs[0] <= stocks):
                raise ValueError('daily depth union must be covered by positive stock supports')
            counts['stock_items'] += stocks
            counts['daily_global_items'] += sum(global_runs)
            counts['dates'] += 1
            yield entries
    prior = original(checked(), names, include_depth=include_depth)
    admitted = dict(prior)
    if include_depth:
        admitted['__depth__'] -= 128*(counts['stock_items']-counts['daily_global_items'])
    if evidence is not None:
        evidence.update(policy=POLICY,counts=counts,original_admitted_bytes=prior,admitted_bytes=admitted)
    return admitted


@contextmanager
def depth_admission(evidence):
    original = reduction.support_memory_admission
    calls = []
    def reserve(descriptors, names, *, include_depth=False):
        if tuple(names)!=NAMES or not include_depth or calls:
            raise ValueError('depth recovery requires one fixed SSE reduction call')
        calls.append(True)
        return daily_group_admission(descriptors,names,include_depth=True,original=original,evidence=evidence)
    reduction.support_memory_admission = reserve
    try:
        yield
        if len(calls)!=1:
            raise ValueError('depth recovery admission was not consumed')
    finally:
        reduction.support_memory_admission = original


def load_receipts(campaign, dates, phase, *, capacity_only=False):
    def read(day):
        receipt = check_signed(read_day_receipt(campaign.pub,campaign.a.output,phase,day))
        if receipt['date']!=day or receipt['identity_sha256']!=campaign.identity['content_sha256']:
            raise ValueError('signed day receipt differs from recovery identity')
        return {key:receipt[key] for key in ('phase','date','artifacts')} if capacity_only else receipt
    with ThreadPoolExecutor(max_workers=16) as pool:
        return list(pool.map(read,dates))


def compare(campaign, receipts):
    from benchmark_sse_h2_h3_speed import same_bits
    selected = [receipts[0],next(r for r in receipts if r['date']=='2025-07-16'),receipts[-1]]
    rows = [dict(date=r['date'],pack_path=r['artifacts']['supports']['path'],
        sha256=r['artifacts']['supports']['sha256']) for r in selected]
    started = active_monotonic()
    baseline = reduction.parallel_support_quantiles(rows,NAMES,
        ledger_root=campaign.a.hot/'depth-reference-ledger',workers=16,with_depth=True)
    evidence = {}
    with depth_admission(evidence):
        candidate = reduction.parallel_support_quantiles(rows,NAMES,
            ledger_root=campaign.a.hot/'depth-candidate-ledger',workers=16,with_depth=True)
    if not all(same_bits(baseline[i],candidate[i]) for i in (0,1,3)):
        raise ValueError('depth admission changed numeric or quality results')
    proof = signed(dict(policy=POLICY,dates=[r['date'] for r in rows],bitwise_passed=True,
        source_rows=rows,admission=evidence,baseline_timing=baseline[2],candidate_timing=candidate[2],
        seconds=active_monotonic()-started))
    return campaign.publish('structural_admission_comparison.json',proof)


def finish(campaign):
    from algobench.formal_factor_resources import observe_scope_resources
    from algobench.formal_structural_binding import validate_kernel_bundle
    from algobench.formal_sse_runtime import build_sse_runtime, verify_sse_resolvers
    from algobench.formal_worker_memory import reclaim_worker_memory,freeze_shared_runtime
    resources = observe_scope_resources()
    revision = subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
    if (os.getuid()!=1005 or resources['cpu_cores']!=16
            or resources['memory_max_bytes']!=100*1024**3 or revision!=campaign.a.expected_revision
            or not campaign.a.formal_run or campaign.a.timing_only):
        raise ValueError('finalization requires published formal SSE source and 16-core/100-GiB guard')
    before,started = adapter.scope_sample(),active_monotonic()
    dates,members,catalog = campaign.references()
    del catalog
    campaign.a.page_workloads = {}
    if campaign.pub.read_json(campaign.a.output/'COMPLETE.json',optional=True) is not None:
        raise ValueError('formal completion already exists')
    receipts = load_receipts(campaign,dates,'structural')
    kernel,kernel_sha = campaign.pub.read_json(campaign.a.output/'FROZEN_KERNEL_SCALE_BUNDLE.json',with_sha256=True)
    values = validate_kernel_bundle(kernel)
    from cleanup_s3_retired_trials import client
    kernel_path = campaign.a.output/'FROZEN_KERNEL_SCALE_BUNDLE.json'
    kernel_head = client('wenjie').head(kernel_path.relative_to('/home/wenjie/hdd-store').as_posix())
    kernel_reference = dict(path=str(kernel_path),sha256=kernel_sha,bytes=kernel_head['bytes'])
    stages = check_signed(campaign.pub.read_json(campaign.a.output/'f40/f40_stages.json'))
    if [stage['stage'] for stage in stages['stages']]!=['episode','anchor','cost','match_1'] or any(
            set(stage['daily_receipt_hashes'])!=set(dates) for stage in stages['stages']):
        raise ValueError('F40 stages do not cover every signed date')
    comparison = compare(campaign,receipts)
    print(json.dumps(dict(stage='structural_admission_comparison_complete',reference=comparison)),flush=True)
    reclaim_worker_memory()
    freeze_shared_runtime()
    if adapter.scope_sample()['memory_bytes']>16*1024**3:
        raise MemoryError('finalization parent exceeds its 16-GiB reserve')
    evidence = {}
    with PhaseSampler() as sampler, depth_admission(evidence):
        structural,structural_reference = campaign.freeze_structural(
            dates,receipts,kernel_reference,stages,members,values)
    evidence_reference = campaign.publish('structural_admission_policy.json',signed(dict(
        revision=revision,source_run_identity_sha256=campaign.identity['content_sha256'],
        script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        comparison=comparison,admission=evidence,scope_samples=sampler.samples)))
    runtime_start,runtime_cpu = active_monotonic(),adapter.scope_sample()['cpu_seconds']
    runtime = build_sse_runtime(kernel,structural,source_files=dict(
        kernel=kernel_reference,structural=structural_reference),timing_only=False)
    acceptance = verify_sse_resolvers(runtime,members,timing_only=False)
    runtime_reference = campaign.publish('runtime_parameters.json',runtime)
    campaign.publish('runtime_timing.json',dict(seconds=active_monotonic()-runtime_start,
        cpu_seconds=adapter.scope_sample()['cpu_seconds']-runtime_cpu))
    kernels = load_receipts(campaign,dates,'kernel',capacity_only=True)
    campaign.f40_inventory_pending = True
    campaign.publish('final_capacity.json',campaign.capacity(completed=len(dates),receipts=kernels+receipts))
    after = adapter.scope_sample()
    result = signed(dict(schema_version='sse-public340-calibration-complete-v1',timing_only=False,
        revision=revision,identity_sha256=campaign.identity['content_sha256'],runtime=runtime_reference,
        acceptance=acceptance,dates=dates,active_wall_seconds=active_monotonic()-started,
        cpu_seconds=after['cpu_seconds']-before['cpu_seconds'],memory_peak_bytes=after['memory_peak_bytes'],
        timings=campaign.timings,engineering_kernel_used_for_second_pass=None,formal_601_days_started=True,
        finalization_recovery=dict(policy=evidence_reference,comparison=comparison)))
    campaign.publish('COMPLETE.json',result)
    return result


def main(argv=None):
    args = parse_args(argv)
    os.environ['SIRUI_F40_TEMP_ROOT'] = str(args.hot/'f40-temp')
    Path(os.environ['SIRUI_F40_TEMP_ROOT']).mkdir(parents=True,exist_ok=True)
    campaign = Calibration(args)
    try:
        print(json.dumps(finish(campaign)),flush=True)
    except Exception as error:
        import traceback
        campaign.publish('STOPPED.json',dict(error=str(error),traceback=traceback.format_exc(),
            stopped_new_dates=True,revision=args.expected_revision))
        raise


if __name__=='__main__':
    main()
