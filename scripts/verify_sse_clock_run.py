"""Compare a daily automatic clock with existing one-second density evidence."""
import argparse
import hashlib
import json
from pathlib import Path
import numpy as np
import pandas as pd


def quantiles(x):
    x=np.asarray(x,float)
    x=x[np.isfinite(x)]
    return dict(zip(('p50','p95','p99','max'),map(float,np.quantile(x,[.5,.95,.99,1.]))))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--clock-root',type=Path,required=True)
    p.add_argument('--validation-root',type=Path,required=True)
    a=p.parse_args()
    root=Path(__file__).resolve().parents[1]
    document=json.loads((a.clock_root/'clock.json').read_text())
    day=document['evidence']['day']
    counts={int(k):np.array(v) for k,v in json.loads((a.clock_root/'target-message-rates.json').read_text()).items()}
    truth_path=root/f'reports/2026-10/2026-10-08-sse-adapter-roundtrip-evidence/results/channel-density-seconds-{day}.tsv'
    truth=pd.read_csv(truth_path,sep='\t')
    ref=truth.loc[truth.market.eq('sz')].groupby('bucket').messages.median()
    rows=[]
    mismatched=0
    for ch,rates in counts.items():
        exact=truth.loc[truth.market.eq('sh')&truth.channel_no.eq(ch)].set_index('bucket').messages.reindex(range(300),fill_value=0)
        mismatched+=int((rates!=exact.to_numpy()).sum())
        scales=document['channels'][str(ch)]['scales']
        for i,scale in enumerate(scales):
            expected=ref[i]/exact[i] if exact[i]>0 else np.nan
            rows.append(dict(channel=ch,second=i,messages=int(exact[i]),scale=scale,expected=expected,
                relative_error=scale/expected-1 if np.isfinite(expected) else np.nan))
    f=pd.DataFrame(rows)
    f.to_csv(a.clock_root/'message-clock-errors.csv',index=False)
    measured=pd.read_csv(a.validation_root/'rate-errors.csv')
    baseline=measured.loc[measured.pool.eq('sz-all')].pivot(index='second',columns='channel',values='seq_rate').median(axis=1)
    sampled=measured.loc[measured.pool.eq('sz-3')].pivot(index='second',columns='channel',values='seq_rate').median(axis=1)
    selected=json.loads((a.validation_root/'validation.json').read_text())['selected_codes']['sz-3']
    result=dict(day=day,pool_rule=document['evidence']['identity']['pool_rule'],target_rate_basis='messages',
        target_message_count_mismatch_cells=mismatched,total_message_count=int(sum(v.sum() for v in counts.values())),
        abs_relative_error=quantiles(abs(f.relative_error)),first10_abs_relative_error=quantiles(abs(f.loc[f.second.lt(10),'relative_error'])),
        zero_message_buckets=int(f.messages.eq(0).sum()),
        fallback_buckets=sum(len(v['fallback_buckets']) for v in document['evidence']['target_channels'].values()),
        reference_top3_vs_full_sequence_error=quantiles(abs(sampled/baseline-1)),
        reference_codes_identical=selected==document['evidence']['reference_codes'],
        clock_sha256=hashlib.sha256((a.clock_root/'clock.json').read_bytes()).hexdigest(),
        truth_sha256=hashlib.sha256(truth_path.read_bytes()).hexdigest(),
        stages=document['evidence']['stage_seconds'],query_telemetry=document['evidence']['query_telemetry'])
    (a.clock_root/'message-clock-validation.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({k:v for k,v in result.items() if k!='query_telemetry'}),flush=True)
    return 0 if mismatched==0 and result['reference_codes_identical'] else 1


if __name__=='__main__': raise SystemExit(main())
