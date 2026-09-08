#!/usr/bin/env python3
"""Validate declared label sources or build missing same-day VWAP labels."""
import argparse
from pathlib import Path
import sys
import time
import os

ROOT=Path(__file__).resolve().parents[1]
for source in ('scripts','因子/algobench/src','因子/lowlat/src','lv2_snapshot_workspace/src'):
    sys.path.insert(0,str(ROOT/source))
from algobench.depth_match_run import exact_checkout,validate_run,read_json,atomic_json,file_hash
from algobench.depth_match_registry import stable_hash
from build_open5m_intraday_labels import load_spec,validate_label,build_labels,LABEL


def project_verified_label(shard,*,day,codes,spec):
    meta=read_json(Path(shard).with_suffix('.manifest.json'))
    source_codes=tuple(meta['expected_codes'])
    source,meta=validate_label(shard,day=day,codes=source_codes,spec=spec)
    revision=meta.get('business_revision')
    if not revision or len(revision)!=40:raise ValueError('label source business revision missing')
    if not set(codes).issubset(source_codes):raise ValueError('label source missing target keys')
    target=source.set_index('code').loc[list(codes)].reset_index()
    return target,dict(source=str(Path(shard).resolve()),source_hash=file_hash(shard),
        source_manifest_hash=file_hash(Path(shard).with_suffix('.manifest.json')),
        source_revision=revision,source_codes_hash=stable_hash(source_codes),target_codes_hash=stable_hash(codes))


def discover_candidates(search_root,exclude_root,spec):
    """Discover declared label libraries; each selected daily shard is still verified."""
    search_root=Path(search_root).resolve();exclude_root=Path(exclude_root).resolve()
    candidates=[];inventory=[]
    for path in sorted(search_root.rglob('label_result.json')):
        if path.resolve().is_relative_to(exclude_root):continue
        try:
            meta=read_json(path)
            if meta.get('status')!='complete' or meta.get('label_spec_hash')!=spec.spec_hash:continue
            shards=Path(meta['shard_root']).resolve()
            if not shards.is_relative_to(search_root):raise ValueError('label library is outside the approved account output root')
            candidates.append((shards,tuple(meta['dates'])))
            inventory.append(dict(manifest=str(path),sha256=file_hash(path),shard_root=str(shards),dates=meta['dates']))
        except (ValueError,KeyError,OSError) as exc:
            inventory.append(dict(manifest=str(path),rejected_reason=str(exc)))
    return candidates,inventory


def build(args):
    exact_checkout(args.expected_revision)
    root=args.run_root;panel=validate_run(root/'panel',args.expected_revision)
    if panel['benchmark']:raise ValueError('full-history approval required for labels')
    output=root/'labels'
    if (output/'label_inventory.json').exists():raise FileExistsError('immutable label inventory exists')
    spec=load_spec();sources={};discovery=[];candidates=[]
    if args.reuse_inventory:
        supplied=read_json(args.reuse_inventory)
        for row in supplied['sources']:
            if row['date'] in sources:raise ValueError('duplicate reuse date')
            sources[row['date']]=row['path']
    else:
        candidates,discovery=discover_candidates(os.environ['SIRUI_OUTPUT_ROOT'],root,spec)
    files={};entries=[];started=time.perf_counter();compute_wall=0.
    for day in panel['dates']:
        codes=read_json(root/'panel/days'/day/'manifest.json')['identity']['codes']
        prepared=None
        if day not in sources:
            for shards,dates in candidates:
                if day not in dates:continue
                source=shards/f'date={day}.parquet'
                try:
                    prepared=project_verified_label(source,day=day,codes=codes,spec=spec)
                    sources[day]=str(source);break
                except (ValueError,OSError,AssertionError) as exc:
                    discovery.append(dict(date=day,source=str(source),rejected_reason=str(exc)))
        reused=day in sources
        if not reused:
            begin=time.perf_counter()
            generated=build_labels(root/'panel',output/'generated',revision=args.expected_revision,only_date=day,
                hot_root=args.hot_root,parser_threads=1,preserve_workdir=True)
            compute_wall+=time.perf_counter()-begin
            from algobench.paths import intraday_label_shard_path
            source=intraday_label_shard_path(output/'generated',spec.family_id,day)
        else:source=Path(sources[day])
        frame,identity=prepared if prepared is not None else project_verified_label(source,day=day,codes=codes,spec=spec)
        path=output/'days'/f'{day}.parquet';path.parent.mkdir(parents=True,exist_ok=True)
        if path.exists():raise FileExistsError(path)
        frame.to_parquet(path,index=False)
        target_hash=file_hash(path);files[path.relative_to(root).as_posix()]=target_hash
        entries.append(dict(date=day,reused=reused,target_hash=target_hash,target_path=path.relative_to(root).as_posix(),
            valid_labels=int(frame[LABEL].notna().sum()),empty_labels=int(frame[LABEL].isna().sum()),**identity))
        print(f'label date={day} reused={reused} rows={len(frame)}',flush=True)
    inventory=dict(status='complete',revision=args.expected_revision,label=LABEL,label_spec_hash=spec.spec_hash,
        contract='VWAP([09:44,09:45)) / last valid trade price(<09:35) - 1; same exchange date',
        files=files,days=entries,source_discovery=discovery,reused_days=sum(e['reused'] for e in entries),
        computed_days=sum(not e['reused'] for e in entries),total_wall_seconds=time.perf_counter()-started,
        new_label_build_wall_seconds=compute_wall,panel_manifest_hash=file_hash(root/'panel/run_manifest.json'))
    atomic_json(output/'label_inventory.json',inventory)
    return inventory


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('run-root','hot-root'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--expected-revision',required=True);p.add_argument('--reuse-inventory',type=Path)
    build(p.parse_args())
