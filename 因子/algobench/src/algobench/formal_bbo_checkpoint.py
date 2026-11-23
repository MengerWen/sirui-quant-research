"""完整 BBO 侧匹配的有界断点；只保存已选边和响应支持。"""
from collections.abc import Mapping
from dataclasses import asdict, fields, is_dataclass
from datetime import date, datetime, time
import hashlib
import json
import os
from pathlib import Path
import time as timing

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from .artifact_io import ObjectPublication, publish_file
from .ml.artifacts import atomic_write_json, sha256_file

SCHEMA='bbo-complete-side-checkpoint-v1'
MAX_SIDE_BYTES=128*1024**2


def identity_value(value):
    if isinstance(value,pd.DataFrame):
        from .formal_exactness import frame_exactness_identity
        frame=pd.DataFrame(value,copy=False)
        return dict(frame=frame_exactness_identity(frame),
            index=frame_exactness_identity(frame.index.to_frame(index=False)))
    if isinstance(value,np.ndarray):
        if value.dtype.hasobject:
            return dict(dtype=value.dtype.str,shape=list(value.shape),values=identity_value(value.tolist()))
        array=np.ascontiguousarray(value)
        return dict(dtype=array.dtype.str,shape=list(array.shape),sha256=hashlib.sha256(memoryview(array).cast('B')).hexdigest())
    if isinstance(value,np.generic):return identity_value(value.item())
    if is_dataclass(value):
        return dict(type=type(value).__module__+'.'+type(value).__qualname__,
            fields={field.name:identity_value(getattr(value,field.name)) for field in fields(value)})
    if isinstance(value,Mapping):
        return sorted([(json.dumps(identity_value(k),sort_keys=True),identity_value(v)) for k,v in value.items()])
    if isinstance(value,(tuple,list)):return [identity_value(v) for v in value]
    if isinstance(value,Path):return str(value)
    if isinstance(value,(date,datetime,time)):return value.isoformat()
    if value is None or isinstance(value,(str,int,float,bool)):return value
    raise TypeError('BBO checkpoint cannot seal dependency '+str(type(value)))


def source_identity(source,contract):
    context=source['context']
    code_root=Path(__file__).parent
    import snapshot
    roots={'algobench':code_root,'snapshot':Path(snapshot.__file__).parent}
    # 身份覆盖 BBO 计算依赖；F40、整股输出和断点封存各有独立契约。
    independent={'formal_sse_production.py','formal_bbo_checkpoint.py'}
    code={package+'/'+path.relative_to(root).as_posix():sha256_file(path)
        for package,root in roots.items() for path in sorted(root.rglob('*.py'))
        if not (package=='algobench' and (path.name.startswith('formal_f40') or path.name in independent))}
    value=dict(schema_version=SCHEMA,contract=contract,code=code,
        lifecycle=identity_value(source['lifecycle']),prestate=identity_value(source['prestate']),
        kwargs=identity_value(source['kwargs']),specs=identity_value(source['bbo_specs']),
        context={name:identity_value(getattr(context,name,None)) for name in
            ('date','code','lifecycle','event_prestate','market_impacts','input_options','quote_tick_metadata')})
    if source.get('bbo_native_build_manifest'):
        from .formal_pair_native import NativePairLibrary
        value['native_identity']=NativePairLibrary(source['bbo_native_build_manifest']).identity
    if source.get('bbo_shared_assignment') is not None:
        value['shared_sparse_assignment']=source['bbo_shared_assignment']
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def _paths(source,task):
    key=hashlib.sha256(json.dumps([SCHEMA,source['bbo_checkpoint_identity'],*task]).encode()).hexdigest()
    return key,Path(source['bbo_checkpoint_root'])/key,Path(source['bbo_checkpoint_scratch'])/key


def load_side(source,task):
    if not source.get('bbo_checkpoint_root'):return None
    started,cpu=timing.perf_counter(),timing.process_time()
    key,target,local=_paths(source,task)
    pub=ObjectPublication.for_path(target)
    if pub:
        record=pub.read_json(target/'receipt.json',optional=True)
    else:
        path=target/'receipt.json'
        record=json.loads(path.read_text()) if path.exists() else None
    if record is None:return None
    if record['key']!=key or record['source_identity']!=source['bbo_checkpoint_identity'] or record['schema_version']!=SCHEMA:
        raise ValueError('BBO side checkpoint dependency identity differs')
    if sum(row['bytes'] for row in record['members'].values())>MAX_SIDE_BYTES:
        raise ValueError('BBO side checkpoint exceeds its bounded size')
    local.mkdir(parents=True,exist_ok=True)
    for name,row in record['members'].items():
        path=local/name
        if not path.exists():
            if pub:pub.stage_verified(target/name,path,expected_sha256=row['sha256'],maximum_bytes=MAX_SIDE_BYTES)
            else:
                import shutil
                if path!=target/name:shutil.copyfile(target/name,path)
        if sha256_file(path)!=row['sha256'] or path.stat().st_size!=row['bytes']:
            raise ValueError('BBO side checkpoint member differs')
    from .formal_pairing import PairCandidateBuildStats
    result=dict(record['record'],stats=PairCandidateBuildStats(**record['stats']),
        matches=pq.ParquetFile(local/'matches.parquet').read().to_pandas(),
        best_positive=np.load(local/'best.npy',allow_pickle=False))
    if identity_value(result['matches'])!=record['matches_identity'] or identity_value(result['best_positive'])!=record['best_identity']:
        raise ValueError('BBO side checkpoint mathematical result differs')
    result['telemetry']={**result['telemetry'],'response_seconds':0.,'matching_seconds':0.}
    result.update(pid=os.getpid(),checkpoint_reused=True,checkpoint_key=key,
        historical_cost={name:record['record'][name] for name in ('wall_seconds','cpu_seconds','response_seconds','matching_seconds')},
        wall_seconds=timing.perf_counter()-started,cpu_seconds=timing.process_time()-cpu,
        response_seconds=0.,matching_seconds=0.)
    return result


def save_side(source,task,row):
    if not source.get('bbo_checkpoint_root'):return
    key,target,local=_paths(source,task)
    local.mkdir(parents=True,exist_ok=True)
    pd.DataFrame(row['matches'],copy=False).to_parquet(local/'matches.parquet',index=True,compression='zstd')
    np.save(local/'best.npy',row['best_positive'],allow_pickle=False)
    paths=[local/'matches.parquet',local/'best.npy']
    if sum(path.stat().st_size for path in paths)>MAX_SIDE_BYTES:
        raise ValueError('BBO complete side result exceeds its checkpoint budget')
    pub=ObjectPublication.for_path(target)
    members={path.name:dict(bytes=path.stat().st_size,
        sha256=publish_file(path,target/path.name,object_publication=pub,prepare_parent=pub is None)) for path in paths}
    record=dict(schema_version=SCHEMA,key=key,source_identity=source['bbo_checkpoint_identity'],members=members,
        stats=asdict(row['stats']),matches_identity=identity_value(row['matches']),best_identity=identity_value(row['best_positive']),
        record={name:value for name,value in row.items() if name not in ('stats','matches','best_positive')})
    atomic_write_json(local/'receipt.json',record)
    publish_file(local/'receipt.json',target/'receipt.json',object_publication=pub,prepare_parent=pub is None)
    restored=load_side(source,task)
    pd.testing.assert_frame_equal(row['matches'],restored['matches'],check_exact=True)
    np.testing.assert_array_equal(row['best_positive'].view(np.uint64),restored['best_positive'].view(np.uint64))
    row.update(checkpoint_reused=False,checkpoint_key=key)
