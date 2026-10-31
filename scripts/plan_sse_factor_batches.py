"""用已签收单股测量估计尾部工期、共享内存准入并生成 A/B 清单。"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

import _bootstrap
from algobench.durable_control import durable_json
from algobench.formal_model328_manifest import content_hash
from algobench.artifact_io import publish_file
import run_sse_public340_factor_production as production

GIB=1024**3


def interpolate(points,x):
    points=sorted(points)
    if len(points)<2 or any(a<=0 or b<=0 for a,b in points):
        raise ValueError('尾部估算至少需要两个正值测点')
    pair=next(((a,b) for a,b in zip(points,points[1:]) if a[0]<=x<=b[0]),
        (points[0],points[1]) if x<points[0][0] else (points[-2],points[-1]))
    (x0,y0),(x1,y1)=pair
    return math.exp(math.log(y0)+(math.log(x)-math.log(x0))*math.log(y1/y0)/math.log(x1/x0))


def tier(seconds,*,side_partitions=False,exclusive_f40=False):
    if side_partitions or exclusive_f40 or seconds>=3600:return 'ultra'
    return 'tail' if seconds>=900 else 'regular'


def schedule(inventory,measurements,*,unpartitioned_peak_bytes):
    points=[(14043290,200.729),*[(row['candidate_edges'],row['wall_seconds']) for row in measurements]]
    if len(points)<3 or len({x for x,y in points})!=len(points):
        raise ValueError('尾部排期要求至少两只不同中档股的实测与既有常规参照')
    errors=[]
    for i,(x,y) in enumerate(points):
        others=points[:i]+points[i+1:]
        predicted=interpolate(others,x)
        errors.append(dict(candidate_edges=x,actual_seconds=y,predicted_seconds=predicted,
            relative_error=(predicted-y)/y,
            interpolation=min(point[0] for point in others)<=x<=max(point[0] for point in others)))
    extrapolation_factor=max(max(row['predicted_seconds']/row['actual_seconds'],
        row['actual_seconds']/row['predicted_seconds']) for row in errors)
    internal=[row for row in errors if row['interpolation']]
    error_factor=max(max(row['predicted_seconds']/row['actual_seconds'],
        row['actual_seconds']/row['predicted_seconds']) for row in internal) if internal else extrapolation_factor
    # 常规三日已测 42.762 GiB；另保留既有股内配置的 10 GiB 同时分配余量。
    shared_tail_headroom=(100-42.762-10)*GIB
    base_peak=30.295*GIB
    slope=max(0.,(unpartitioned_peak_bytes-base_peak)/(42389876-14043290))
    rows=[]
    by_key={row['date']+'/'+row['code']:row for row in measurements}
    for source in inventory['tails']:
        row=dict(source)
        x=max(1,row['candidate_edges'] or 1)
        predicted=interpolate(points,x)
        observed=by_key.get(row['date']+'/'+row['code'])
        if observed:predicted=observed['wall_seconds']
        f40_peak=40*row['f40_maximum_side_edges']+4*GIB
        peak=max(base_peak+slope*(x-14043290),f40_peak)
        partitions=peak>shared_tail_headroom
        exclusive=f40_peak>60*GIB
        in_range=min(point[0] for point in points)<=x<=max(point[0] for point in points)
        bound=predicted*(error_factor if in_range else extrapolation_factor)
        row.update(estimated_wall_seconds=predicted,upper_wall_seconds=bound,
            estimated_unpartitioned_peak_bytes=math.ceil(peak),reserved_peak_bytes=math.ceil(peak),
            requires_bbo_side_partitions=partitions,f40_exclusive=exclusive,
            memory_basis='measured unpartitioned BBO peak slope; maximum-side F40 arrays at 40 B/edge plus 4 GiB',
            tier=tier(bound,side_partitions=partitions,exclusive_f40=exclusive))
        if row['date']=='2025-07-16' and row['code']=='600930':
            row.update(tier='ultra',estimated_wall_seconds=496.407,upper_wall_seconds=496.407,
                reuse_existing_bbo_and_f40=True)
        rows.append(row)
    b=sorted({row['date'] for row in rows if row['tier']!='regular' and row['date']!='2025-07-16'})
    a=sorted(set(inventory['dates'])-set(b))
    for row in rows:row['batch']='B' if row['date'] in b else 'A'
    tails=[row for row in rows if row['batch']=='B' and row['tier']!='regular']
    preparation=max(row['guard_wall_seconds']-row['wall_seconds'] for row in measurements)
    b_seconds=len(b)*42.72*3600/601+sum(row['estimated_wall_seconds']+preparation for row in tails)
    b_upper=len(b)*43.772*3600/601+sum(row['upper_wall_seconds']+preparation for row in tails)
    result=dict(schema_version='sse-factor-production-batch-plan-v1',dates=inventory['dates'],stock_days=1370521,
        threshold=inventory['threshold'],a_dates=a,b_dates=b,stocks=rows,tails=rows,
        measurements=measurements,leave_one_out_errors=errors,error_factor=error_factor,
        extrapolation_error_factor=extrapolation_factor,
        shared_tail_headroom_bytes=shared_tail_headroom,
        b_estimated_hours=b_seconds/3600,b_upper_scenario_hours=b_upper/3600,
        estimate_interpretation='piecewise log interpolation; leave-one-out error envelope; serial tail preparation plus ordinary date cycles',
        event_partition_assessment_required=b_seconds>12*3600,
        native_single_side_cost_seconds=8140.460,unpartitioned_peak_bytes=unpartitioned_peak_bytes)
    result['content_sha256']=content_hash(result)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--expected-revision',required=True)
    p.add_argument('--inventory',type=Path,required=True)
    p.add_argument('--probe',type=Path,action='append',required=True)
    p.add_argument('--guard',type=Path,action='append',required=True)
    p.add_argument('--unpartitioned-guard',type=Path,required=True)
    p.add_argument('--control',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args()
    production.revision(args.expected_revision)
    if len(args.probe)!=len(args.guard):raise ValueError('每个测量必须配套其完整 guard')
    pub=production.publication()
    inventory=pub.read_json(args.inventory)
    candidates={(r['date'],r['code']):r['candidate_edges'] for r in inventory['tails']}
    measurements=[]
    for probe,guard in zip(args.probe,args.guard):
        value,probe_sha=pub.read_json(probe,with_sha256=True)
        observed,guard_sha=pub.read_json(guard,with_sha256=True)
        if observed['exit_code']!=0 or len(value['records'])!=1:
            raise ValueError('排期只使用完整签收的单股测量')
        candidate=value['records'][0]['candidate']
        day,code=candidate['date'],candidate['code']
        measurements.append(dict(date=day,code=code,candidate_edges=candidates[(day,code)],
            wall_seconds=candidate['wall_seconds'],cpu_seconds=candidate['cpu_seconds'],
            peak_bytes=observed['resource_usage']['memory_peak_bytes'],
            guard_wall_seconds=observed['resource_usage']['wall_seconds'],phases=candidate['phases'],
            probe=dict(path=str(probe),sha256=probe_sha),guard=dict(path=str(guard),sha256=guard_sha)))
    original=pub.read_json(args.unpartitioned_guard)
    value=schedule(inventory,measurements,unpartitioned_peak_bytes=original['resource_usage']['memory_peak_bytes'])
    value['revision']=args.expected_revision
    value['content_sha256']=content_hash({k:v for k,v in value.items() if k!='content_sha256'})
    args.control.mkdir(parents=True,exist_ok=True)
    path=args.control/'tail-schedule.json';durable_json(path,value)
    publish_file(path,args.output/'tail-schedule.json',object_publication=pub,prepare_parent=False)
    for batch,key in [('A','a_dates'),('B','b_dates')]:
        target=args.control/('dates-'+batch+'.json');durable_json(target,value[key])
        publish_file(target,args.output/target.name,object_publication=pub,prepare_parent=False)
    print({key:value[key] for key in ('b_estimated_hours','b_upper_scenario_hours','event_partition_assessment_required')},flush=True)


if __name__=='__main__':main()
