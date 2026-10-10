"""Causal daily clock preparation and hash-bound run-local input reuse."""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import time
import numpy as np

import pandas as pd
from .sse_clock import CLOCK_SCHEMA, DEFAULT_GAP_SECONDS, calibrate_clock_profiles, save_clock_profiles, load_clock_profiles
from .paths import ensure_reuse_paths

FIELDS = ('seq', 'channel_no', 'code', 'data_time')
OBSERVATION_FIELDS = (*FIELDS,'seq_min')
TABLES = ('order', 'trade', 'cancel')
DEFAULT_REFERENCE_STOCKS_PER_CHANNEL = 3
POOL_RULE = 'sse-formal-pit-szse-pre0930-top3-per-channel-v3'


def sse_code_domain():
    return [f'{c:06d}' for lo,hi in ((600000,605999),(688000,689999)) for c in range(lo,hi+1)]


def preopen_pool(frame, day, n=DEFAULT_REFERENCE_STOCKS_PER_CHANNEL):
    before=frame.loc[pd.to_datetime(frame.data_time).lt(f'{day} 09:30:00')]
    ranks=before.groupby(['channel_no','code'],as_index=False).size()
    return sorted(ranks.sort_values(['channel_no','size','code'],ascending=[True,False,True],kind='stable')
        .groupby('channel_no',sort=True).head(n).code.unique())


def cutoff_points(frame, day):
    stamps=pd.to_datetime(frame.data_time)
    if isinstance(stamps.dtype,pd.DatetimeTZDtype):
        stamps=stamps.dt.tz_convert('Asia/Shanghai').dt.tz_localize(None)
    f=frame.loc[stamps.lt(f'{day} 09:35:00'),list(FIELDS)].copy()
    f['data_time']=stamps.loc[stamps.lt(f'{day} 09:35:00')].to_numpy()
    f['seq']=pd.to_numeric(f.seq,errors='raise').astype('int64')
    f['channel_no']=pd.to_numeric(f.channel_no,errors='raise').astype('int64')
    f['code']=f.code.astype('string')
    return f


def frame_hash(frame, day):
    from .sse_clock_gaps import compact_observations
    f=compact_observations(frame,day).sort_values(list(OBSERVATION_FIELDS),kind='stable').reset_index(drop=True)
    return hashlib.sha256(pd.util.hash_pandas_object(f,index=False).values.tobytes()).hexdigest()


def message_buckets(frame, day, bucket_seconds):
    """Use integer time boundaries so decimal segment widths remain exact."""
    width=pd.Timedelta(seconds=bucket_seconds).value
    window=pd.Timedelta(minutes=5).value
    if width<=0 or window%width:
        raise ValueError('clock width must divide the five-minute window')
    during=frame.loc[frame.data_time.ge(f'{day} 09:30:00') & frame.data_time.lt(f'{day} 09:35:00')].copy()
    during['bucket']=(during.data_time-pd.Timestamp(f'{day} 09:30:00')).astype('timedelta64[ns]').astype('int64')//width
    return {int(ch):np.bincount(g.bucket,minlength=window//width)/bucket_seconds
            for ch,g in during.groupby('channel_no')}


def base_identity(day, revision, bucket_seconds, rate_basis='sequence',mapping='v2',gap_seconds=DEFAULT_GAP_SECONDS):
    if rate_basis != 'sequence':
        raise ValueError('messages clock basis is incompatible with the native-sequence adapter unit')
    if mapping not in ('v2','v3') or not np.isfinite(gap_seconds) or gap_seconds<=0:
        raise ValueError('clock requires v2/v3 mapping and a positive finite gap threshold')
    return dict(schema_version=CLOCK_SCHEMA,date=day,pool_rule=POOL_RULE,segment_seconds=bucket_seconds,code_revision=revision,
        cutoff_exclusive=f'{day} 09:35:00',fields=list(OBSERVATION_FIELDS),target_rate_basis=rate_basis,
        mapping=mapping,gap_seconds=gap_seconds,within_second_reference='R100-100ms-positive-sequence-channel-median-v1')


def bind_clock(path, reference, target, *, day, revision, bucket_seconds=1., resume=False, evidence=None, target_message_rates=None,target_pool_identity=None,
               mapping='v2',gap_seconds=DEFAULT_GAP_SECONDS):
    """Compare causal input identities before accepting an existing profile."""
    path=Path(path)
    if target_message_rates is not None:
        raise ValueError('messages clock basis is incompatible with the native-sequence adapter unit')
    identity={**base_identity(day,revision,bucket_seconds,mapping=mapping,gap_seconds=gap_seconds),
        'input_hashes':dict(reference=frame_hash(reference,day),target=frame_hash(target,day))}
    if target_pool_identity is not None: identity['target_pool_identity']=target_pool_identity
    receipt=path.with_suffix('.identity.json')
    if path.exists() or receipt.exists():
        if not resume:
            raise ValueError('existing clock requires resume')
        stored=json.loads(receipt.read_text())
        if stored['identity']!=identity or stored['profile_sha256']!=hashlib.sha256(path.read_bytes()).hexdigest():
            raise ValueError('clock cache identity or profile hash differs')
        return load_clock_profiles(path,day=day),identity,True
    if resume:
        raise ValueError('clock resume requires an existing identity')
    profiles,proof=calibrate_clock_profiles(reference,target,day=day,bucket_seconds=bucket_seconds,target_message_rates=target_message_rates,
        mapping=mapping,gap_seconds=gap_seconds)
    path.parent.mkdir(parents=True,exist_ok=True)
    save_clock_profiles(path,profiles,{**proof,**(evidence or {}),'identity':identity})
    receipt.write_text(json.dumps(dict(identity=identity,profile_sha256=hashlib.sha256(path.read_bytes()).hexdigest()),indent=2)+'\n')
    return profiles,identity,False


def research_stream(day, codes, *, upper='09:35:00', columns=None, intervals=None, telemetry_sink=None):
    ensure_reuse_paths()
    from snapshot.query_plan import QueryPlan,iter_raw_day_by_code
    plan=QueryPlan.for_research(day,codes,tables=TABLES,
        columns_by_table=columns or {t:FIELDS for t in TABLES},
        **(dict(data_time_intervals_by_table=intervals) if intervals is not None else dict(data_time_upper_bound=f'{day} {upper}')))
    return iter_raw_day_by_code(plan,arrow_threads=4,telemetry_sink=telemetry_sink)


def prepare_daily_clock(day, *, sse_codes, szse_codes, root, revision, bucket_seconds=1., resume=False,
        target_stream=None, raw_spool=None, reader=research_stream, target_telemetry=None, rate_basis='sequence',target_pool_identity=None,
        mapping='v2',gap_seconds=DEFAULT_GAP_SECONDS):
    """Drain SSE once before scoring; retain formal inputs in a local stock spool.

    The persisted compact observations are company-server inputs. Resume verifies
    their hashes; a scoring resume also checks newly read SSE against that identity.
    """
    from .sse_clock_gaps import compact_observations
    base_identity(day,revision,bucket_seconds,rate_basis,mapping,gap_seconds)
    root=Path(root)
    path=root/'clock.json'
    receipt=path.with_suffix('.identity.json')
    if (path.exists() or receipt.exists()) and not resume:
        raise ValueError('existing clock requires resume')
    if receipt.exists():
        saved=json.loads(receipt.read_text())
        base=base_identity(day,revision,bucket_seconds,rate_basis,mapping,gap_seconds)
        if target_pool_identity is not None: base['target_pool_identity']=target_pool_identity
        if {k:saved['identity'].get(k) for k in base}!=base:
            raise ValueError('clock cache identity differs from requested date/rule/width/code')
    root.mkdir(parents=True,exist_ok=True)
    reference_path,target_path=root/'reference.parquet',root/'target.parquet'
    telemetry=[]
    capture=lambda row:telemetry.append(asdict(row))
    started=time.perf_counter()
    if resume:
        reference=pd.read_parquet(reference_path)
        target=pd.read_parquet(target_path)
        # Check persisted observations and profile before opening a data stream.
        profiles,identity,_=bind_clock(path,reference,target,day=day,revision=revision,
            bucket_seconds=bucket_seconds,resume=True,target_pool_identity=target_pool_identity,mapping=mapping,gap_seconds=gap_seconds)
        if target_stream is None:
            return profiles,dict(identity=identity,reused=True,query_telemetry=[],seconds=time.perf_counter()-started)
    parts=[]
    count=300/bucket_seconds if bucket_seconds>0 else 0
    if not np.isfinite(count) or count<1 or not np.isclose(count,round(count)):
        raise ValueError('invalid clock width or rate basis')
    stream=target_stream if target_stream is not None else reader(day,sse_codes,telemetry_sink=capture)
    raw_rows=0
    for stock in stream:
        for table in TABLES:
            frame=getattr(stock,table)
            raw_rows+=len(frame)
            if not frame.empty:
                parts.append(compact_observations(frame,day))
            if raw_spool is not None:
                raw_spool=Path(raw_spool)
                raw_spool.mkdir(parents=True,exist_ok=True)
                frame.loc[pd.to_datetime(frame.data_time).lt(f'{day} 09:35:00')].to_parquet(raw_spool/f'{stock.code}-{table}.parquet',index=False)
    target=compact_observations(pd.concat(parts,ignore_index=True),day)
    sse_seconds=time.perf_counter()-started
    if not resume:
        # Ranking uses raw row counts, before any equal-timestamp reduction.
        ranking=[]
        for stock in reader(day,szse_codes,upper='09:30:00',telemetry_sink=capture):
            for table in TABLES:
                f=getattr(stock,table)
                if not f.empty:
                    ranking.append(f[list(FIELDS)])
        preopen=pd.concat(ranking,ignore_index=True)
        selected=preopen_pool(preopen,day)
        reference_parts=[]
        for stock in reader(day,selected,telemetry_sink=capture):
            for table in TABLES:
                f=getattr(stock,table)
                if not f.empty:
                    reference_parts.append(compact_observations(f,day))
        reference=compact_observations(pd.concat(reference_parts,ignore_index=True),day)
        reference.to_parquet(reference_path,index=False)
        target.to_parquet(target_path,index=False)
    else:
        selected=json.loads(path.read_text())['evidence']['reference_codes']
    telemetry=list(target_telemetry or [])+telemetry
    evidence=dict(reference_codes=selected,sse_codes=list(sse_codes),query_telemetry=telemetry,
        stage_seconds=dict(sse=sse_seconds,reference=time.perf_counter()-started-sse_seconds),target_raw_rows=raw_rows)
    profiles,identity,reused=bind_clock(path,reference,target,day=day,revision=revision,
        bucket_seconds=bucket_seconds,resume=resume,evidence=evidence,target_pool_identity=target_pool_identity,mapping=mapping,gap_seconds=gap_seconds)
    result=dict(identity=identity,reused=reused,query_telemetry=telemetry,seconds=time.perf_counter()-started)
    (root/'stage.json').write_text(json.dumps(result,indent=2)+'\n')
    return profiles,result


def prepare_saved_daily_clock(day, *, raw_root, reference_path, root, revision,
                             bucket_seconds=1., resume=False, rate_basis='sequence',target_codes=None,target_pool_identity=None,
                             mapping='v2',gap_seconds=DEFAULT_GAP_SECONDS):
    """Clock-only from retained company-server observations, with no reader."""
    from .sse_clock_gaps import compact_observations
    base_identity(day,revision,bucket_seconds,rate_basis,mapping,gap_seconds)
    started=time.perf_counter()
    reference=pd.read_parquet(reference_path)
    parts=[]
    inputs=[]
    for path in [Path(reference_path),*(Path(raw_root)/f'{t}.parquet' for t in TABLES)]:
        digest=hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda:stream.read(1024*1024),b''):
                digest.update(chunk)
        inputs.append(dict(path=str(path),sha256=digest.hexdigest(),bytes=path.stat().st_size))
        if path != Path(reference_path):
            f=pd.read_parquet(path,columns=list(FIELDS))
            if target_codes is not None:f=f.loc[f.code.astype(str).isin(target_codes)]
            parts.append(compact_observations(f,day))
    target=compact_observations(pd.concat(parts,ignore_index=True),day)
    output=Path(root)
    profiles,identity,reused=bind_clock(output/'clock.json',reference,target,day=day,revision=revision,
        bucket_seconds=bucket_seconds,resume=resume,target_pool_identity=target_pool_identity,mapping=mapping,gap_seconds=gap_seconds,
        evidence=dict(input_files=inputs,query_telemetry=[],
            reference_codes=sorted(reference.code.unique().tolist()),
            sse_codes=sorted(target_codes if target_codes is not None else target.code.unique().tolist()),
            source_mode='retained-company-server-observations'))
    if not reused:
        reference.to_parquet(output/'reference.parquet',index=False)
        target.to_parquet(output/'target.parquet',index=False)
    result=dict(identity=identity,reused=reused,query_telemetry=[],query_count=0,input_files=inputs,
                seconds=time.perf_counter()-started)
    (output/'stage.json').write_text(json.dumps(result,indent=2)+'\n')
    return profiles,result


def spool_scheduler_factory(factory, raw_spool, day, clock_telemetry):
    """Serve already drained formal SSE input without another Doris read."""
    def create(settings, **kwargs):
        scheduler=factory(settings,**kwargs)
        def stream(plan, **options):
            from snapshot.query_plan import RawCodeFrames,QueryTelemetry
            from snapshot.io import DataTimeInterval
            if plan.date!=day or any(not c.startswith('6') for c in plan.codes):
                raise ValueError('SSE input spool differs from requested stock-day')
            sink=options.get('telemetry_sink')
            if sink:
                for record in clock_telemetry:
                    r=dict(record)
                    r['data_time_intervals']=tuple(DataTimeInterval(**x) for x in r.get('data_time_intervals',()))
                    sink(QueryTelemetry(**r))
            for code in plan.codes:
                yield RawCodeFrames(day,code,*(pd.read_parquet(Path(raw_spool)/f'{code}-{t}.parquet') for t in TABLES))
        scheduler.streaming_loader=stream
        return scheduler
    return create
