"""Compare admitted parallel reductions with the existing serial SSE reducers."""
import argparse
import json
import os
import subprocess
import time
import _bootstrap
from algobench.artifact_io import ObjectPublication
from algobench.formal_sse_calibration_records import read_day_receipt
from algobench.formal_sse_structural_reduction import parallel_support_quantiles,reduce_support
from benchmark_sse_h2_h3_speed import OUTPUT,HOT,persist,same_bits
from run_sse_public340_calibration import check_signed,signed
from run_sse_adapter_acceptance import scope_sample


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--source',required=True)
    parser.add_argument('--with-depth',action='store_true')
    args=parser.parse_args();assert os.getuid()==1005
    pub=ObjectPublication('/home/wenjie/hdd-store','quota/wenjie');root=OUTPUT/args.source
    complete=check_signed(pub.read_json(root/'COMPLETE.json'))
    rows=[]
    for day in complete['dates']:
        ref=read_day_receipt(pub,root,'structural',day)['artifacts']['supports']
        rows.append(dict(date=day,pack_path=ref['path'],sha256=ref['sha256']))
    names=('f16.queue_improvement_ratio','f16.price_priority_ticks','f31.bottleneck_quality',
        'lambda42.best_R','f85.two_sided_best_depth','lambda_RV.v32','p03.depletion','lambda42_px','lambda42_act')
    start=time.monotonic();before=scope_sample()['cpu_seconds']
    if args.with_depth:
        prior_quantiles,prior_quality,_=parallel_support_quantiles(rows,names,
            ledger_root=HOT/'structural-benchmark-ledger'/str(time.monotonic_ns()))
        reference_depth=reduce_support((rows,'__depth__',0,None))[2]
    else:
        serial=[reduce_support((rows,name,0,None)) for name in names]
        prior_quantiles={name:q for name,q,_,_ in serial}
        prior_quality={name:q for name,_,q,_ in serial}
    baseline_time=dict(seconds=time.monotonic()-start,cpu_seconds=scope_sample()['cpu_seconds']-before)
    start=time.monotonic();before=scope_sample()['cpu_seconds']
    output=parallel_support_quantiles(rows,names,
        ledger_root=HOT/'structural-benchmark-ledger'/str(time.monotonic_ns()),with_depth=args.with_depth)
    quantiles,quality,timing=output[:3]
    parallel_time=dict(seconds=time.monotonic()-start,cpu_seconds=scope_sample()['cpu_seconds']-before)
    assert same_bits(prior_quantiles,quantiles)
    assert same_bits(prior_quality,quality)
    if args.with_depth:assert same_bits(reference_depth,output[3])
    result=signed(dict(source=args.source,source_complete_sha256=complete['content_sha256'],
        revision=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        baseline=baseline_time,baseline_mode='nine_support_pool_then_main_depth' if args.with_depth else 'serial_supports',
        parallel=parallel_time,resource_timing=timing,with_depth=args.with_depth,bitwise_passed=True))
    persist(args.source+'-structural-reduction'+('-depth-schedule' if args.with_depth else '')+'-comparison.json',result)
    print(json.dumps(result),flush=True)


if __name__=='__main__':main()
