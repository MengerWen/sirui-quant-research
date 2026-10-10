"""Compare event distances with an integrated reference clock on retained L2."""
from decimal import Decimal
import numpy as np
import pandas as pd

from .sse_clock import channel_rates, calibrate_clock_profiles


def distribution(values):
    values = np.asarray(values, float)
    values = values[np.isfinite(values)]
    return {f'p{int(q*100):02d}': float(np.quantile(values, q)) if len(values) else None
            for q in (.01, .05, .25, .5, .75, .95, .99)}


def reference_integral(seconds, rates, width=1.):
    """Integral of a piecewise constant sequence rate from the window start."""
    seconds = np.asarray(seconds, float)
    if (seconds < 0).any() or (seconds > len(rates)*width).any():
        raise ValueError('reference integral outside causal window')
    bins = np.minimum((seconds/width).astype(int), len(rates)-1)
    prefix = np.r_[0., np.cumsum(rates)*width]
    return prefix[bins]+(seconds-bins*width)*np.asarray(rates)[bins]


def audit_event_distances(raw, reference, *, day, sample_per_channel=10000, seed=20261010):
    """Compare endpoint maps on timestamp-adjacent stock events only.

    Each timestamp retains its final sequence, including the batch's sequence
    mass. Span bins count crossed second boundaries, so subsecond pairs crossing
    a boundary belong to 1--10 seconds and every pair has exactly one span bin.
    """
    begin, end = pd.Timestamp(f'{day} 09:30:00'), pd.Timestamp(f'{day} 09:35:00')
    raw = raw.loc[raw.data_time.ge(begin) & raw.data_time.lt(end)].copy()
    seq_profiles, _ = calibrate_clock_profiles(reference, raw, day=day,mapping='v2')
    target_rates = channel_rates(raw, day=day)
    ref_rates = channel_rates(reference, day=day)
    stack = np.stack([v['rates'] for v in ref_rates.values()])
    default = np.median([v['default'] for v in ref_rates.values()])
    ref = np.array([np.median(col[np.isfinite(col) & (col > 0)])
                    if (np.isfinite(col) & (col > 0)).any() else default for col in stack.T])
    result = {}
    for channel, events in raw.groupby('channel_no', sort=True):
        ch = int(channel)
        f = events.groupby(['code', 'data_time'], as_index=False).seq.max()
        f = f.sort_values(['code', 'seq'], kind='stable')
        seq = f.seq.to_numpy('int64')
        times = (f.data_time-begin).dt.total_seconds().to_numpy()
        codes = f.code.to_numpy()
        same = codes[1:] == codes[:-1]
        delta = seq[1:]-seq[:-1]
        dt = times[1:]-times[:-1]
        if ((dt < 0) & same).any():
            raise ValueError(f'channel {ch} has backwards native event time')
        indices = np.flatnonzero(same & (delta > 0) & (dt > 0))
        a, b = times[indices], times[indices+1]
        denominator = reference_integral(b, ref)-reference_integral(a, ref)
        # The comparison preserves the published v1 right-end coefficient,
        # including its partial-edge and unobserved-bucket fallback rules.
        value = target_rates[ch]
        good = np.isfinite(value['rates']) & (value['rates'] > 0)
        old_scales = np.full(300, default/value['default'])
        old_scales[good] = ref[good]/value['rates'][good]
        distances = dict(
            old_right_endpoint=delta[indices]*old_scales[np.minimum(b.astype(int),299)],
            sequence_map=seq_profiles[ch].map_sequence(seq[indices+1])-seq_profiles[ch].map_sequence(seq[indices]))
        span = b.astype(int)-a.astype(int)
        groups = dict(full_window=np.ones(len(a),bool),same_second=span==0,
                      span_1_10_seconds=(span>=1)&(span<=10),span_over_10_seconds=span>10,
                      first10_seconds=b<10)
        periods = dict(opening_0_10=b<10,seconds_10_60=(b>=10)&(b<60),seconds_60_300=b>=60)
        rng = np.random.default_rng(seed+ch)
        chosen = rng.choice(len(indices),min(sample_per_channel,len(indices)),replace=False)
        def summary(mask):
            reference_sum=float(denominator[mask].sum())
            return dict(pairs=int(mask.sum()),reference_integral_sum=reference_sum,
                elapsed_seconds=distribution((b-a)[mask]),
                **{name:dict(distance_sum=float(distance[mask].sum()),
                    weighted_ratio=float(distance[mask].sum()/reference_sum) if reference_sum else None,
                    residual_sum=float((distance[mask]-denominator[mask]).sum()),
                    ratio_quantiles=distribution((distance/denominator)[chosen][mask[chosen]]))
                   for name,distance in distances.items()})
        result[str(ch)] = dict(view='timestamp_adjacent',groups={k:summary(v) for k,v in groups.items()},
            periods={k:summary(v) for k,v in periods.items()},
            span_periods={k:{p:summary(mask&pmask) for p,pmask in periods.items()} for k,mask in groups.items()},
            per_second={str(k):summary(b.astype(int)==k) for k in range(300)})
    hard_groups=('full_window','same_second','span_1_10_seconds','span_over_10_seconds')
    failures=[dict(channel=ch,group=g,ratio=row['groups'][g]['sequence_map']['weighted_ratio'])
              for ch,row in result.items() for g in hard_groups
              if row['groups'][g]['sequence_map']['weighted_ratio'] is not None
              and abs(row['groups'][g]['sequence_map']['weighted_ratio']-1)>0.02]
    return dict(date=day, reference='median of positive SZSE channel sequence rates; integrated over each event interval',
                endpoint_convention='final sequence per stock timestamp; mapped endpoint difference',
                span_convention='number of crossed one-second boundaries; bins are exhaustive',
                sample_seed=seed,channels=result,acceptance=dict(hard_tolerance=.02,passed=not failures,
                    failures=failures,opening_tolerance_desired=.03))


def quote_grid_counts(frame, *, raw_per_tick=100, source_unit='raw', price_scale=10000):
    prices = pd.to_numeric(frame.price, errors='raise')
    positive = prices.gt(0)
    if source_unit not in ('yuan', 'raw'):
        raise ValueError('unknown quote source unit')
    multiplier = price_scale if source_unit == 'yuan' else 1
    # Convert unique decimal spellings, without a binary-floating tolerance.
    grid = {v: (Decimal(str(v))*multiplier) % raw_per_tick == 0
            for v in prices.loc[positive].unique()}
    aligned = prices.map(grid).fillna(False).astype(bool)
    return dict(rows=len(frame), positive_prices=int(positive.sum()), zero_prices=int(prices.eq(0).sum()),
                negative_prices=int(prices.lt(0).sum()), missing_prices=int(prices.isna().sum()),
                alignment_failure_count=int((positive & ~aligned).sum()))
