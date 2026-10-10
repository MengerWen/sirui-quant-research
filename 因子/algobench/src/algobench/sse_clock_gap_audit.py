"""Timestamp-adjacent v2/v3 distance audit with the fixed six-day gates."""
import numpy as np
import pandas as pd
from .sse_clock import calibrate_clock_profiles
from .sse_clock_gaps import compact_observations,reference_clocks,cumulative_reference
from .sse_clock_audit import distribution

SPANS=('same_second','span_1_10_seconds','span_over_10_seconds')
PERIODS=('seconds_0_3','seconds_3_10','seconds_10_60','seconds_60_300')


def acceptance(channels):
    failures={'v2':[],'v3':[]}
    def failure(mapping,ch,gate,cell,row,tolerance):
        ratio=row['comparisons'][mapping+'_R100']['weighted_ratio']
        if ratio is None or abs(ratio-1)>tolerance+1e-12:
            failures[mapping].append(dict(channel=ch,gate=gate,cell=cell,ratio=ratio,tolerance=tolerance))
    for ch,c in channels.items():
        for mapping in ('v2','v3'):
            failure(mapping,ch,'a','full_window',c['groups']['full_window'],.02)
            for span in SPANS:
                row=c['after10_spans'][span]
                if row['pairs']>=1000:failure(mapping,ch,'b','after10/'+span,row,.02)
            failure(mapping,ch,'c','seconds_3_10',c['periods']['seconds_3_10'],.03)
        row=c['periods']['seconds_0_3'];r2=row['comparisons']['v2_R100']['weighted_ratio'];r3=row['comparisons']['v3_R100']['weighted_ratio']
        if r2 is not None and r3 is not None and abs(r3-1)>abs(r2-1)+1e-12:
            failures['v3'].append(dict(channel=ch,gate='d',cell='seconds_0_3',v2=r2,v3=r3))
        cells={p:c['periods'][p] for p in PERIODS[1:]}
        cells.update({p+'/'+s:c['period_spans'][p][s] for p in PERIODS[1:] for s in SPANS})
        for cell,row in cells.items():
            r2=row['comparisons']['v2_R100']['weighted_ratio'];r3=row['comparisons']['v3_R100']['weighted_ratio']
            if r2 is not None and r3 is not None and abs(r3-1)>abs(r2-1)+.005+1e-12:
                failures['v3'].append(dict(channel=ch,gate='e',cell=cell,v2=r2,v3=r3,maximum_deviation_increase=.005))
    return dict(v2_abc_passed=not failures['v2'],v3_abcde_passed=not failures['v3'],failures=failures)


def audit_gap_maps(target,reference,*,day,gap_seconds=.3,sample_per_channel=10000,seed=20261010):
    target=compact_observations(target,day)
    profiles={};proofs={}
    for mapping in ('v2','v3'):
        profiles[mapping],proofs[mapping]=calibrate_clock_profiles(reference,target,day=day,mapping=mapping,gap_seconds=gap_seconds)
    clock=reference_clocks(reference,day);begin=pd.Timestamp(day+' 09:30:00');channels={}
    target=target.loc[target.data_time.ge(begin)&target.data_time.lt(day+' 09:35:00')]
    for channel,part in target.groupby('channel_no',sort=True):
        ch=int(channel)
        f=part.groupby(['code','data_time'],as_index=False).seq.max().sort_values(['code','data_time'],kind='stable')
        seq=f.seq.to_numpy('int64');times=(f.data_time-begin).dt.total_seconds().to_numpy();codes=f.code.to_numpy()
        same=codes[1:]==codes[:-1];delta=np.diff(seq);dt=np.diff(times)
        if np.any(same&((dt<=0)|(delta<=0))):raise ValueError(f'channel {ch} timestamp-adjacent sequences must increase')
        i=np.flatnonzero(same);a,b=times[i],times[i+1]
        references={kind:cumulative_reference(b,clock,kind)-cumulative_reference(a,clock,kind) for kind in ('R100','R1s')}
        distances={mapping:p[ch].map_sequence(seq[i+1])-p[ch].map_sequence(seq[i]) for mapping,p in profiles.items()}
        span=b.astype(int)-a.astype(int);spans=dict(same_second=span==0,span_1_10_seconds=(span>=1)&(span<=10),span_over_10_seconds=span>10)
        periods=dict(seconds_0_3=b<3,seconds_3_10=(b>=3)&(b<10),seconds_10_60=(b>=10)&(b<60),seconds_60_300=b>=60)
        rng=np.random.default_rng(seed+ch);chosen=rng.choice(len(i),min(len(i),sample_per_channel),replace=False)
        def summary(mask):
            comparisons={}
            for mapping,distance in distances.items():
                for kind,denominator in references.items():
                    z=float(denominator[mask].sum());d=float(distance[mask].sum())
                    ratio=np.divide(distance[chosen],denominator[chosen],out=np.full(len(chosen),np.nan),where=denominator[chosen]>0)
                    comparisons[mapping+'_'+kind]=dict(distance_sum=d,reference_sum=z,
                        weighted_ratio=d/z if z>0 else None,residual_sum=d-z,
                        ratio_quantiles=distribution(ratio[mask[chosen]]))
            return dict(pairs=int(mask.sum()),comparisons=comparisons)
        groups={**spans,'full_window':np.ones(len(i),bool),'first10_seconds':b<10}
        channels[str(ch)]=dict(view='timestamp_adjacent',groups={name:summary(mask) for name,mask in groups.items()},
            periods={name:summary(mask) for name,mask in periods.items()},
            period_spans={p:{s:summary(pm&sm) for s,sm in spans.items()} for p,pm in periods.items()},
            after10_spans={s:summary(mask&(b>=10)) for s,mask in spans.items()},
            per_second={str(k):summary(b.astype(int)==k) for k in range(10)},
            gap_nodes=proofs['v3']['target_channels'][ch]['gap_nodes'])
    return dict(date=day,gap_seconds=gap_seconds,channels=channels,acceptance=acceptance(channels),
        reference_integer_boundary_mass=clock['R1s'].tolist(),reference_zero_shape_seconds=clock['zero_shape_seconds'],
        sample_per_channel=sample_per_channel,sample_seed=seed,
        span_convention='crossed one-second boundaries; 0, 1..10, >10',period_endpoint='right endpoint')
