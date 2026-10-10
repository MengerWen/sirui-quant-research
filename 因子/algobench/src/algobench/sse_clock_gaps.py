"""Timestamp batch extrema, opening-gap diagnostics and the R100 reference."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .sse_clock import channel_rates
from .sse_clock_runtime import cutoff_points


def compact_observations(frame, day):
    """Retain both ends of each stock timestamp before the causal cutoff."""
    frame = frame.reset_index(drop=True)
    points = cutoff_points(frame, day)
    if 'seq_min' in frame:
        values=pd.to_numeric(frame.loc[points.index,'seq_min'],errors='raise')
        if values.isna().any() or not values.eq(values.astype('int64')).all():raise ValueError('invalid timestamp minimum sequence')
        points['seq_min']=values.astype('int64')
    else:
        points['seq_min'] = points.seq
    if points.seq_min.gt(points.seq).any():
        raise ValueError('timestamp minimum sequence exceeds maximum')
    return points.groupby(['code', 'channel_no', 'data_time'], sort=False, as_index=False).agg(
        seq=('seq', 'max'), seq_min=('seq_min', 'min'))


def channel_curve(points, day, channel):
    begin, end = pd.Timestamp(f'{day} 09:30:00'), pd.Timestamp(f'{day} 09:35:00')
    part = points.loc[points.channel_no.eq(channel) & points.data_time.ge(begin) & points.data_time.lt(end)]
    curve = part.groupby('data_time', sort=True).agg(seq=('seq', 'max'), seq_min=('seq_min', 'min'))
    if len(curve) < 2 or np.any(np.diff(curve.seq.to_numpy('int64')) < 0):
        raise ValueError(f'channel {channel} requires a monotone continuous-auction curve')
    return curve


def reference_clocks(reference, day, bucket_seconds=1.):
    """R100 preserves v2 second totals and redistributes them within the second.

    Positive native sequence increments, interpolated at 100 ms boundaries,
    determine the median channel shape. A zero-mass second has no measured
    shape and uses ten equal shares of its unchanged v2 total.
    """
    micro_count = round(bucket_seconds/.1)
    if micro_count < 1 or not np.isclose(micro_count*.1,bucket_seconds):
        raise ValueError('R100 clock bucket must be a multiple of 100 ms')
    coarse = channel_rates(reference, day=day,bucket_seconds=bucket_seconds)
    fine = channel_rates(reference, day=day, bucket_seconds=.1)
    stack = np.stack([v['rates'] for v in coarse.values()])
    default = float(np.median([v['default'] for v in coarse.values()]))
    rates = np.array([np.median(c[np.isfinite(c) & (c > 0)])
                      if np.any(np.isfinite(c) & (c > 0)) else default for c in stack.T])
    increments = np.stack([np.maximum(np.diff(v['sequence_boundaries']), 0) for v in fine.values()])
    median = np.array([np.median(c[c > 0]) if np.any(c > 0) else 0. for c in increments.T])
    masses = median.reshape(round(300/bucket_seconds), micro_count)
    totals = masses.sum(axis=1)
    shares = np.divide(masses, totals[:, None], out=np.full_like(masses, 1/micro_count), where=totals[:, None] > 0)
    coarse_prefix = np.r_[0., np.cumsum(rates)*bucket_seconds]
    # Preserve exact stored second anchors rather than accumulating float drift.
    fine_prefix = (coarse_prefix[:-1, None] + np.cumsum(shares * (rates*bucket_seconds)[:, None], axis=1)).ravel()
    fine_prefix = np.r_[0., fine_prefix]
    fine_prefix[::micro_count] = coarse_prefix
    return dict(rates=rates, R1s=coarse_prefix, R100=fine_prefix,bucket_seconds=bucket_seconds,
                zero_shape_seconds=np.flatnonzero(totals == 0).tolist(), reference_channels=list(coarse))


def cumulative_reference(seconds, clock, kind='R100'):
    seconds = np.asarray(seconds, dtype=float)
    if np.any(~np.isfinite(seconds)) or np.any(seconds < 0) or np.any(seconds > 300):
        raise ValueError('reference time outside the causal five-minute window')
    width = .1 if kind == 'R100' else clock.get('bucket_seconds',1.) if kind == 'R1s' else None
    if width is None:
        raise ValueError('unknown reference clock')
    return np.interp(seconds, np.arange(len(clock[kind])) * width, clock[kind])


def diagnose_gaps(points, reference, *, day, minimum_report_gap=.3):
    points = compact_observations(points, day)
    clock = reference_clocks(reference, day)
    begin = pd.Timestamp(f'{day} 09:30:00')
    channels = {}
    for channel in sorted(points.channel_no.unique()):
        curve = channel_curve(points, day, channel)
        times = (curve.index - begin).total_seconds().to_numpy()
        gaps = np.diff(times)
        selected = np.flatnonzero(gaps >= minimum_report_gap - 1e-12)
        entries = []
        for i in selected:
            entries.append(dict(start=str(curve.index[i]), end=str(curve.index[i+1]),
                start_seconds=float(times[i]), end_seconds=float(times[i+1]), seconds=float(gaps[i]),
                sequence_before_max=int(curve.seq.iloc[i]), sequence_after_min=int(curve.seq_min.iloc[i+1]),
                sequence_jump=int(curve.seq_min.iloc[i+1]-curve.seq.iloc[i]),
                R100=float(cumulative_reference(times[i+1],clock)-cumulative_reference(times[i],clock)),
                R1s=float(cumulative_reference(times[i+1],clock,'R1s')-cumulative_reference(times[i],clock,'R1s'))))
        later = gaps[times[1:] >= 10]
        channels[str(int(channel))] = dict(timestamp_count=len(curve), gap_count=len(gaps),
            p50=float(np.quantile(gaps,.5)),p90=float(np.quantile(gaps,.9)),p99=float(np.quantile(gaps,.99)),
            maximum=float(gaps.max()), maximum_after10=float(later.max()) if len(later) else None,
            gaps=entries)
    return dict(date=day, view='channel-adjacent distinct timestamps', minimum_report_gap=minimum_report_gap,
                channels=channels,reference_zero_shape_seconds=clock['zero_shape_seconds'])
