"""Compare event distances with an integrated reference clock on retained L2."""
from decimal import Decimal
import numpy as np
import pandas as pd

from .sse_clock import channel_rates, calibrate_clock_profiles
from .sse_clock_runtime import message_buckets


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
    """Retain true three-table multiplicity; sample only finite-time event pairs.

    Raw adjacent messages with the same timestamp have zero integrated clock
    distance. Their count is reported separately. The timestamp-pair view uses
    the final native event at each stock timestamp and includes those sequence
    gaps in the next observable interval.
    """
    begin, end = pd.Timestamp(f'{day} 09:30:00'), pd.Timestamp(f'{day} 09:35:00')
    raw = raw.loc[raw.data_time.ge(begin) & raw.data_time.lt(end)].copy()
    seq_profiles, _ = calibrate_clock_profiles(reference, raw, day=day)
    counts = message_buckets(raw, day, 1.)
    msg_profiles, _ = calibrate_clock_profiles(reference, raw, day=day, target_message_rates=counts)
    ref_rates = channel_rates(reference, day=day)
    stack = np.stack([v['rates'] for v in ref_rates.values()])
    default = np.median([v['default'] for v in ref_rates.values()])
    ref = np.array([np.median(col[np.isfinite(col) & (col > 0)])
                    if (np.isfinite(col) & (col > 0)).any() else default for col in stack.T])
    result = {}
    for channel, events in raw.groupby('channel_no', sort=True):
        ch = int(channel)
        channel_sequences = np.sort(events.seq.to_numpy('int64'))
        result[str(ch)] = {}
        for mode in ('native_adjacent', 'timestamp_adjacent'):
            if mode == 'timestamp_adjacent':
                f = events.groupby(['code', 'data_time'], as_index=False).seq.max()
            else:
                f = events[['code', 'data_time', 'seq']]
            f = f.sort_values(['code', 'seq'], kind='stable')
            seq = f.seq.to_numpy('int64')
            times = (f.data_time-begin).dt.total_seconds().to_numpy()
            codes = f.code.to_numpy()
            same = codes[1:] == codes[:-1]
            delta = seq[1:]-seq[:-1]
            dt = times[1:]-times[:-1]
            if ((dt < 0) & same).any():
                raise ValueError(f'channel {ch} has backwards native event time')
            valid = same & (delta > 0) & (dt > 0)
            indices = np.flatnonzero(valid)
            a, b = times[indices], times[indices+1]
            denominator = reference_integral(b, ref)-reference_integral(a, ref)
            bucket = np.minimum(b.astype(int), 299)
            distances = {basis: delta[indices]*np.asarray(profiles[ch].scales)[bucket]
                         for basis, profiles in [('sequence', seq_profiles), ('messages', msg_profiles)]}
            true_messages = (np.searchsorted(channel_sequences, seq[indices+1], side='right')
                             - np.searchsorted(channel_sequences, seq[indices], side='right'))
            rng = np.random.default_rng(seed+ch)
            chosen = rng.choice(len(indices), min(sample_per_channel, len(indices)), replace=False)
            opening = b < 10
            summary = dict(positive_time_pairs=int(valid.sum()), zero_time_pairs=int((same & (delta > 0) & (dt == 0)).sum()),
                           duplicate_sequence_pairs=int((same & (delta == 0)).sum()), sampled_pairs=len(chosen),
                           sequence_gap_over_true_messages=distribution(delta[indices][chosen]/true_messages[chosen]),
                           same_second_pairs=int((a.astype(int) == b.astype(int)).sum()))
            for basis, distance in distances.items():
                summary[basis] = dict(ratio=distribution(distance[chosen]/denominator[chosen]),
                    integral_weighted_ratio=float(distance.sum()/denominator.sum()),
                    first10_ratio=distribution(distance[opening]/denominator[opening]),
                    first10_integral_weighted_ratio=float(distance[opening].sum()/denominator[opening].sum()) if opening.any() else None,
                    rounded_ratio=distribution(np.maximum(1, np.rint(distance[chosen]))/denominator[chosen]))
            summary['messages_over_sequence'] = distribution(distances['messages'][chosen]/distances['sequence'][chosen])
            result[str(ch)][mode] = summary
    return dict(date=day, reference='median of positive SZSE channel sequence rates; integrated over each event interval',
                endpoint_convention='(native sequence left, native sequence right]; three-table rows retain duplicates',
                sample_seed=seed, channels=result)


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
