"""Channel clocks from pre-cutoff (data_time, seq) curves, without SQL counts."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from .sse_order_flow import ClockProfile

DEFAULT_BUCKET_SECONDS = 1.0
CLOCK_SCHEMA = "sse-channel-clock-v1"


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
        result[int(channel)] = dict(rates=rate, default=mean, covered_seconds=covered)
    return result


def calibrate_clock_profiles(szse, sse, *, day, bucket_seconds=DEFAULT_BUCKET_SECONDS, target_message_rates=None):
    reference = channel_rates(szse, day=day, bucket_seconds=bucket_seconds)
    target = channel_rates(sse, day=day, bucket_seconds=bucket_seconds)
    if target_message_rates is not None:
        if set(target_message_rates) != set(target):
            raise ValueError('message clock channels differ from sequence observations')
        for channel, rates in target_message_rates.items():
            rates=np.asarray(rates,float)
            if rates.shape != target[channel]['rates'].shape or not np.isfinite(rates).all() or (rates < 0).any() or rates.mean() <= 0:
                raise ValueError('invalid complete-market message clock rates')
            target[channel]={**target[channel], 'rates':rates, 'default':float(rates.mean()),
                             'covered_seconds':np.full(len(rates),bucket_seconds)}
    stack = np.stack([v['rates'] for v in reference.values()])
    valid = np.isfinite(stack) & (stack > 0)
    ref_default = float(np.median([v['default'] for v in reference.values()]))
    ref = np.array([np.median(column[mask]) if mask.any() else ref_default
                    for column, mask in zip(stack.T, valid.T)])
    profiles, evidence = {}, {}
    for channel, value in target.items():
        good = np.isfinite(value['rates']) & (value['rates'] > 0)
        default = ref_default/value['default']
        scales = np.full(len(ref), default)
        scales[good] = ref[good]/value['rates'][good]
        profiles[channel] = ClockProfile('09:30:00', bucket_seconds, tuple(scales), default)
        evidence[channel] = dict(sse_rate=value['default'], reference_rate=ref_default,
                                 fallback_buckets=np.flatnonzero(~good).tolist(),
                                 covered_seconds=value['covered_seconds'].tolist())
    return profiles, dict(day=day, cutoff_exclusive=f"{day} 09:35:00",
                         estimator='sequence-reference-complete-target-messages' if target_message_rates is not None else 'sequence-curve-linear-boundaries',
                         reference_channels=list(reference), target_channels=evidence,
                         target_rate_basis='messages' if target_message_rates is not None else 'sequence')


def fetch_clock_profiles(day, *, reference_codes, sse_codes, bucket_seconds=DEFAULT_BUCKET_SECONDS, telemetry_sink=None):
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
                    points.append(frame.groupby(['channel_no', 'data_time'], as_index=False, sort=False)['seq'].max())
        if not points:
            raise ValueError("clock pool returned no pre-cutoff sequence points")
        frames.append(pd.concat(points, ignore_index=True))
    profiles, evidence = calibrate_clock_profiles(*frames, day=day, bucket_seconds=bucket_seconds)
    evidence.update(reference_codes=list(reference_codes), sse_codes=list(sse_codes))
    return profiles, evidence


def save_clock_profiles(path, profiles, evidence):
    document = dict(schema_version=CLOCK_SCHEMA, evidence=evidence,
                    channels={str(k):dict(start=p.start, bucket_seconds=p.bucket_seconds,
                                          scales=p.scales, default=p.default) for k,p in profiles.items()})
    Path(path).write_text(json.dumps(document, allow_nan=False, indent=2)+'\n', encoding='utf-8')


def load_clock_profiles(path, *, day):
    document = json.loads(Path(path).read_text(encoding='utf-8'))
    if document.get('schema_version') != CLOCK_SCHEMA or document['evidence']['day'] != day:
        raise ValueError("clock profile schema/date differs from the stock-day")
    if document['evidence'].get('cutoff_exclusive') != f"{day} 09:35:00":
        raise ValueError("clock profile must exclude data at and after 09:35")
    profiles = {int(k):ClockProfile(p['start'], p['bucket_seconds'], tuple(p['scales']), p['default'])
                for k,p in document['channels'].items()}
    if not profiles:
        raise ValueError("clock profiles must include SSE channels")
    return profiles
