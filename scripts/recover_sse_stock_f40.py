"""独占执行已封存的沪市单股 F40 匹配，供正式评分精确复用。"""
import argparse
import json
from pathlib import Path

import _bootstrap
import pyarrow.parquet as pq
from algobench.artifact_io import publish_file
from algobench.formal_f40_cache import matching_identity, index_matching_cache, _load
from algobench.formal_f40_execution import F40Execution, f40_execution
from algobench.formal_f40_stages import match_f40_sources
from algobench.formal_structural_calibration import StructuralCalibrationParameters
from algobench.formal_worker_memory import reclaim_worker_memory
import run_sse_public340_factor_production as production


def parser():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--expected-revision',required=True)
    parser.add_argument('--maximum-positive-edges',type=int,required=True)
    parser.add_argument('--control',type=Path,required=True)
    parser.add_argument('--hot',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    return parser


def memory_plan(edges,profile='standard'):
    models={'standard':(40,4*1024**3,1),'inplace_costs':(32,8*1024**3,16)}
    if profile not in models:raise ValueError('未知F40匹配内存模型')
    if type(edges) is not int or edges<1:raise MemoryError('F40匹配需要正整数边数上界')
    per_edge,reserve,workers=models[profile]
    return edges*per_edge+reserve,workers


def recover(args,*,memory_profile='standard',operation_revision=None):
    production.revision(args.expected_revision)
    resources=production.observe_scope_resources()
    if resources['cpu_cores']!=16 or resources['memory_max_bytes']!=100*1024**3:
        raise ValueError('F40 独占恢复要求 16 核、100 GiB guard')
    planned,component_workers=memory_plan(args.maximum_positive_edges,memory_profile)
    if planned>=100*1024**3:
        raise MemoryError('F40 独占匹配超过已测内存准入范围')
    args.hot.mkdir(parents=True,exist_ok=True)
    args.control.mkdir(parents=True,exist_ok=True)
    pub=production.publication()
    manifest,manifest_sha=pub.read_json(args.manifest,with_sha256=True)
    if manifest['schema_version']!='sse-stock-f40-prepared-v1':
        raise ValueError('F40 派生输入格式不符')
    if sum(row['bytes'] for row in manifest['members'].values())>256*1024**2:
        raise ValueError('F40 派生输入超过有界预算')
    frames={}
    for name,row in manifest['members'].items():
        path=args.hot/(name+'.parquet')
        production.stage_parameter(pub,row['path'],path,row['sha256'],maximum_bytes=128*1024**2)
        frames[name]=pq.ParquetFile(path).read().to_pandas()
        if len(frames[name])!=row['rows']:raise ValueError('F40 派生输入行数不符')
    params=StructuralCalibrationParameters(**manifest['parameters'])
    settings=F40Execution(stock=manifest['identity']['stock'],candidate_memory_bytes=1024**3,
        matching_lock=str(args.hot/'matching.lock'),cache_root=str(args.hot/'matches'),
        business_revision=operation_revision or args.expected_revision,
        matching_component_workers=component_workers,
        cache_entries=index_matching_cache([args.hot/'matches']) if (args.hot/'matches').is_dir() else {})
    identity=matching_identity(frames['episodes'],frames['orders'],params,manifest['raw_units_per_tick'],settings)
    if identity!=manifest['identity']:raise ValueError('F40 派生输入的完整匹配身份不符')
    reclaim_worker_memory()
    first=production.counter()
    print(json.dumps(dict(event='f40_exclusive_admitted',planned_peak_bytes=planned,
        scope_before_bytes=Path(resources['scope'],'memory.current').read_text().strip(),identity=identity)),flush=True)
    if int(Path(resources['scope'],'memory.current').read_text())>1024**3:
        raise MemoryError('F40 独占恢复的输入与运行时超过 1 GiB')
    with f40_execution(settings):
        matches,counts=match_f40_sources(frames['episodes'],frames['orders'],params,
            raw_units_per_tick=manifest['raw_units_per_tick'])
    entries=index_matching_cache([settings.cache_root])
    if len(entries)!=1:raise ValueError('F40 独占恢复未生成唯一匹配回执')
    receipt=Path(next(iter(entries.values())))
    restored,restored_counts=_load(receipt,identity)
    import pandas as pd
    pd.testing.assert_frame_equal(matches,restored,check_exact=True)
    if counts!=restored_counts:raise ValueError('F40 匹配统计往返不符')
    members=[]
    for path in (receipt.with_suffix('.parquet'),receipt):
        target=args.output/'matches'/path.relative_to(Path(settings.cache_root))
        digest=publish_file(path,target,object_publication=pub,prepare_parent=False)
        members.append(dict(path=str(target),sha256=digest,bytes=path.stat().st_size))
    production.save(args,Path('complete.json'),dict(schema_version='sse-stock-f40-recovery-v1',
        passed=True,factor_production_accepted=False,identity=identity,prepared_manifest_sha256=manifest_sha,
        revision=args.expected_revision,cache_root=settings.cache_root,members=members,matches=len(matches),
        operation_revision=operation_revision or args.expected_revision,matching_memory_profile=memory_profile,
        matching_component_workers=component_workers,counts=counts,
        planned_peak_bytes=planned,measurement=production.delta(first)))


def main():
    return recover(parser().parse_args())


if __name__=='__main__':main()
