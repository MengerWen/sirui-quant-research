"""Channel clocks from pre-cutoff (data_time, seq) curves, without SQL counts."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from .sse_order_flow import ClockProfile

DEFAULT_BUCKET_SECONDS = 1.0
CLOCK_SCHEMA = "sse-sequence-gap-clock-v3"
DEFAULT_GAP_SECONDS = .3


def channel_rates(frame, *, day, start="09:30:00", cutoff="09:35:00", bucket_seconds=DEFAULT_BUCKET_SECONDS):
    """Interpolate cumulative channel sequence at bucket boundaries.

    Sequence gaps include other stocks on the same channel. Repeated timestamps
    use the latest sequence. No payload at or after cutoff enters the estimate.
    Edge buckets use only the observed duration; unobserved buckets remain NaN.
    """
    begin, end = pd.Timestamp(f"{day} {start}"), pd.Timestamp(f"{day} {cutoff}")
    if end > pd.Timestamp(f"{day} 09:35:00") or begin >= end:
        raise ValueError("clock estimate must end at or before 09:35")
    count = (end-begin).total_seconds()/bucket_seconds if bucket_seconds > 0 else 0
    if not np.isfinite(count) or count < 1 or not np.isclose(count, round(count)):
        raise ValueError("clock bucket width must divide the pre-cutoff window")
    frame = frame.copy()
    timestamps = pd.to_datetime(frame['data_time'], errors='raise')
    if isinstance(timestamps.dtype, pd.DatetimeTZDtype):
        timestamps = timestamps.dt.tz_convert('Asia/Shanghai').dt.tz_localize(None)
    selected = timestamps.ge(begin) & timestamps.lt(end)
    frame = frame.loc[selected, ['seq', 'channel_no']].copy()
    frame['data_time'] = timestamps.loc[selected]
    if frame.empty or frame.data_time.isna().any() or not frame.data_time.dt.normalize().eq(begin.normalize()).all():
        raise ValueError("clock estimate requires one nonempty exchange day")
    for name in ('seq', 'channel_no'):
        values = pd.to_numeric(frame[name], errors='raise')
        if values.isna().any() or not values.eq(values.astype('int64')).all():
            raise ValueError(f"invalid clock {name}")
        frame[name] = values.astype('int64')
    edges = np.arange(round(count)+1)*bucket_seconds
    result = {}
    for channel, part in frame.groupby('channel_no', sort=True):
        curve = part.groupby('data_time', sort=True)['seq'].max()
        t = (curve.index-begin).total_seconds().to_numpy()
        seq = curve.to_numpy('int64')
        if len(t) < 2 or np.any(np.diff(seq) < 0):
            raise ValueError(f"channel {channel} needs an increasing sequence curve")
        lo, hi = np.maximum(edges[:-1], t[0]), np.minimum(edges[1:], t[-1])
        covered = np.maximum(0, hi-lo)
        increments = np.maximum(0, np.interp(hi, t, seq)-np.interp(lo, t, seq))
        rate = np.full(round(count), np.nan)
        valid = covered > 0
        rate[valid] = increments[valid]/covered[valid]
        mean = float(increments[valid].sum()/covered[valid].sum()) if valid.any() else 0
        if not np.isfinite(mean) or mean <= 0:
            raise ValueError(f"channel {channel} has no observed positive clock rate")
        boundary_sequences = np.interp(edges, t, seq)
        boundary_sequences[edges < t[0]] = seq[0] + (edges[edges < t[0]]-t[0])*mean
        boundary_sequences[edges > t[-1]] = seq[-1] + (edges[edges > t[-1]]-t[-1])*mean
        result[int(channel)] = dict(rates=rate, default=mean, covered_seconds=covered,
                                    sequence_boundaries=boundary_sequences)
    return result


def calibrate_clock_profiles(szse, sse, *, day, bucket_seconds=DEFAULT_BUCKET_SECONDS, target_message_rates=None,
                             mapping='v3',gap_seconds=DEFAULT_GAP_SECONDS):
    if target_message_rates is not None:
        raise ValueError('messages clock basis is incompatible with the native-sequence adapter unit')
    if mapping not in ('v2','v3') or not np.isfinite(gap_seconds) or gap_seconds<=0:
        raise ValueError('clock requires v2/v3 mapping and a positive finite gap threshold')
    sse=sse.reset_index(drop=True)
    reference = channel_rates(szse, day=day, bucket_seconds=bucket_seconds)
    target = channel_rates(sse, day=day, bucket_seconds=bucket_seconds)
    stack = np.stack([v['rates'] for v in reference.values()])
    valid = np.isfinite(stack) & (stack > 0)
    ref_default = float(np.median([v['default'] for v in reference.values()]))
    ref = np.array([np.median(column[mask]) if mask.any() else ref_default
                    for column, mask in zip(stack.T, valid.T)])
    profiles, evidence = {}, {}
    cumulative = np.r_[0., np.cumsum(ref)*bucket_seconds]
    for channel, value in target.items():
        good = np.isfinite(value['rates']) & (value['rates'] > 0)
        native = value['sequence_boundaries']
        default = float(cumulative[-1]/(native[-1]-native[0]))
        profiles[channel] = ClockProfile('09:30:00', bucket_seconds, tuple(native), tuple(cumulative), default)
        evidence[channel] = dict(sse_rate=value['default'], reference_rate=ref_default,
                                 fallback_buckets=np.flatnonzero(~good).tolist(),
                                 covered_seconds=value['covered_seconds'].tolist())
    if mapping=='v3':
        from .sse_clock_gaps import channel_curve,reference_clocks,cumulative_reference
        begin=pd.Timestamp(f'{day} 09:30:00')
        stamps=pd.to_datetime(sse.data_time)
        if isinstance(stamps.dtype,pd.DatetimeTZDtype):stamps=stamps.dt.tz_convert('Asia/Shanghai').dt.tz_localize(None)
        batches=sse.loc[stamps.ge(begin)&stamps.lt(f'{day} 09:35:00')].copy()
        batches['data_time']=stamps.loc[batches.index]
        for name in ('seq','channel_no'):batches[name]=pd.to_numeric(batches[name],errors='raise').astype('int64')
        minima=pd.to_numeric(batches['seq_min'] if 'seq_min' in batches else batches.seq,errors='raise')
        if minima.isna().any() or not minima.eq(minima.astype('int64')).all():raise ValueError('invalid timestamp minimum sequence')
        batches['seq_min']=minima.astype('int64')
        if batches.seq_min.gt(batches.seq).any():raise ValueError('timestamp minimum sequence exceeds maximum')
        clock=None
        for channel,p in profiles.copy().items():
            curve=channel_curve(batches,day,channel)
            times=(curve.index-begin).total_seconds().to_numpy()
            selected=np.flatnonzero(np.diff(times)>=gap_seconds-1e-12)
            gaps=[]
            if len(selected):
                if clock is None:clock=reference_clocks(szse,day,bucket_seconds)
                edges=np.arange(len(p.native_boundaries))*bucket_seconds
                nodes={float(t):(float(s),float(z)) for t,s,z in zip(edges,p.native_boundaries,p.equivalent_boundaries)}
                for i in selected:
                    left,right=times[i],times[i+1]
                    s1,s2=int(curve.seq.iloc[i]),int(curve.seq_min.iloc[i+1])
                    if s2<=s1:raise ValueError(f'channel {channel} gap endpoint sequences must increase strictly')
                    z1,z2=float(cumulative_reference(left,clock)),float(cumulative_reference(right,clock))
                    # No observations exist inside a publishing gap. Its native
                    # slots bridge the last batch maximum and next batch minimum;
                    # the elapsed reference mass is assigned by this convention.
                    for t in edges[(edges>=left)&(edges<=right)]:
                        nodes[float(t)]=(s1+(t-left)/(right-left)*(s2-s1),float(cumulative_reference(t,clock,'R1s')))
                    nodes[float(left)]=(s1,z1);nodes[float(right)]=(s2,z2)
                    gaps.append(dict(start_seconds=float(left),end_seconds=float(right),
                        sequence_before_max=s1,sequence_after_min=s2,reference_increment=z2-z1))
                values=[nodes[t] for t in sorted(nodes)]
                profiles[channel]=ClockProfile(p.start,p.bucket_seconds,tuple(v[0] for v in values),tuple(v[1] for v in values),p.default)
            evidence[channel]['gap_nodes']=gaps
    return profiles, dict(day=day, cutoff_exclusive=f"{day} 09:35:00",
                         estimator='sequence-gap-node-integral-map' if mapping=='v3' else 'sequence-boundary-integral-map',
                         mapping=mapping,gap_seconds=gap_seconds,within_second_reference='R100',
                         reference_channels=list(reference), target_channels=evidence,
                         target_rate_basis='sequence')


def fetch_clock_profiles(day, *, reference_codes, sse_codes, bucket_seconds=DEFAULT_BUCKET_SECONDS, telemetry_sink=None,
                         mapping='v3',gap_seconds=DEFAULT_GAP_SECONDS):
    """Read bounded single-day pages of only the four clock fields through the gateway."""
    from .paths import ensure_reuse_paths
    ensure_reuse_paths()
    from snapshot.query_plan import QueryPlan, iter_raw_day_by_code
    if (not reference_codes or not sse_codes
            or any(len(str(c)) != 6 or not str(c).isdigit() or not str(c).startswith(('0', '3')) for c in reference_codes)
            or any(len(str(c)) != 6 or not str(c).isdigit() or not str(c).startswith('6') for c in sse_codes)):
        raise ValueError("clock pools require explicit SZSE reference and SSE target codes")
    frames = []
    for codes in (reference_codes, sse_codes):
        tables = ('order', 'trade', 'cancel')
        plan = QueryPlan.for_research(day, codes, tables=tables,
            columns_by_table={t: ('seq', 'channel_no', 'code', 'data_time') for t in tables},
            data_time_upper_bound=f"{day} 09:35:00")
        points = []
        for stock in iter_raw_day_by_code(plan, arrow_threads=4, telemetry_sink=telemetry_sink):
            for table in tables:
                frame = getattr(stock, table)
                if not frame.empty:
                    points.append(frame.groupby(['channel_no', 'data_time'], as_index=False, sort=False).agg(seq=('seq','max'),seq_min=('seq','min')))
        if not points:
            raise ValueError("clock pool returned no pre-cutoff sequence points")
        frames.append(pd.concat(points, ignore_index=True))
    profiles, evidence = calibrate_clock_profiles(*frames, day=day, bucket_seconds=bucket_seconds,mapping=mapping,gap_seconds=gap_seconds)
    evidence.update(reference_codes=list(reference_codes), sse_codes=list(sse_codes))
    return profiles, evidence


def save_clock_profiles(path, profiles, evidence):
    document = dict(schema_version=CLOCK_SCHEMA, evidence=evidence,
                    channels={str(k):dict(start=p.start, bucket_seconds=p.bucket_seconds,
                                          native_boundaries=p.native_boundaries,
                                          equivalent_boundaries=p.equivalent_boundaries,
                                          default=p.default) for k,p in profiles.items()})
    Path(path).write_text(json.dumps(document, allow_nan=False, indent=2)+'\n', encoding='utf-8')


def load_clock_profiles(path, *, day):
    document = json.loads(Path(path).read_text(encoding='utf-8'))
    if document.get('schema_version') != CLOCK_SCHEMA or document['evidence']['day'] != day:
        raise ValueError("clock profile schema/date differs from the stock-day")
    if document['evidence'].get('cutoff_exclusive') != f"{day} 09:35:00":
        raise ValueError("clock profile must exclude data at and after 09:35")
    proof=document['evidence']
    if proof.get('mapping') not in ('v2','v3') or not isinstance(proof.get('gap_seconds'),(int,float)) or not np.isfinite(proof['gap_seconds']) or proof['gap_seconds']<=0:
        raise ValueError('clock profile requires its mapping and gap threshold identity')
    profiles = {int(k):ClockProfile(p['start'], p['bucket_seconds'], tuple(p['native_boundaries']),
                                  tuple(p['equivalent_boundaries']), p['default'])
                for k,p in document['channels'].items()}
    if not profiles:
        raise ValueError("clock profiles must include SSE channels")
    return profiles
