"""Full-panel signed/amplitude diagnostics and deterministic phase checks."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd


def corr(x,y):
    x=x-x.mean();y=y-y.mean()
    d=np.sqrt(x@x*(y@y))
    return float(x@y/d) if d else np.nan


def rank(x):
    return pd.Series(x).rank(method='average').to_numpy(copy=True)


def main():
    p=argparse.ArgumentParser()
    for name in ('raw','assets','src','out'): p.add_argument('--'+name,type=Path,required=True)
    a=p.parse_args()
    manifest=json.loads((a.raw/'input-manifest.json').read_text())
    for f in manifest['files']:
        assert hashlib.sha256((a.raw/f['path']).read_bytes()).hexdigest()==f['sha256']
    report=json.loads((a.assets/'report.json').read_text(encoding='utf-8'))
    label='ret_intraday_vwap_0944_0945_from_d1_0935_last'
    rows=[];groups=[]
    for date in report['dates']:
        x=pd.read_parquet(a.raw/f'panel/days/{date}/factors.parquet')
        y=pd.read_parquet(a.raw/f'labels/intraday_labels/intraday_vwap_0944_0945_from_0935_v1/shards/date={date}.parquet')
        m=x.merge(y[['code','date',label]],on=['code','date'],validate='one_to_one',how='outer',indicator=True)
        assert m['_merge'].eq('both').all()
        for index in (2,10,14,21):
            f=report['factors'][index];xx=m[f['column']].to_numpy();yy=m[label].to_numpy()
            valid=np.isfinite(xx)&np.isfinite(yy);xx=xx[valid];yy=yy[valid];rx=rank(xx)
            targets=dict(return_raw=yy,amplitude=np.abs(yy),amplitude_demeaned=np.abs(yy-yy.mean()),
                         upside=np.maximum(yy,0),downside=np.maximum(-yy,0),positive=(yy>0).astype(float))
            row=dict(date=date,factor=f['id'],n=len(yy))
            for name,target in targets.items(): row['rank_'+name]=corr(rx,rank(target))
            # Covariances, unlike correlations, are additive across r+ and r-.
            covs={name:float((rx-rx.mean())@(target-target.mean())/len(rx)) for name,target in targets.items()}
            assert np.isclose(covs['return_raw'],covs['upside']-covs['downside'],atol=1e-12)
            row.update({'cov_'+k:covs[k] for k in ('return_raw','upside','downside')})
            rows.append(row)
            gg=np.ceil(rx/len(rx)*10).astype(int)
            for g in range(1,11):
                z=yy[gg==g];pos=np.maximum(z,0).mean()*10000;neg=np.maximum(-z,0).mean()*10000
                assert np.isclose(pos-neg,z.mean()*10000,atol=1e-10)
                groups.append(dict(date=date,factor=f['id'],group=g,return_bps=z.mean()*10000,
                                   upside_contribution_bps=pos,downside_contribution_bps=neg,
                                   positive_fraction=(z>0).mean(),zero_fraction=(z==0).mean()))
    d=pd.DataFrame(rows);g=pd.DataFrame(groups)
    for i in (2,10,14,21):
        f=report['factors'][i];s=f['stats']['2024-2026Q2'];sel=d[d.factor.eq(f['id'])]
        assert sel.n.sum()==s['paired']
        assert abs(sel.rank_return_raw.mean()-s['rank'])<1e-12
    periods={}
    for name,start,end in [('full','2024-01-01','2026-06-30'),('2024','2024-01-01','2024-12-31'),('2025','2025-01-01','2025-12-31'),('2026H1','2026-01-01','2026-06-30')]:
        periods[name]=d[d.date.between(start,end)].groupby('factor').mean(numeric_only=True).to_dict(orient='index')
    sys.path.insert(0,str(a.src))
    from algobench.cancel_phase_factors import compute_cancel_phase_bank
    examples=[]
    for name,ages in [('integer',[3000,4000,6000]),('quarter_shift',[3250,4250,6250]),('half_second',[3000,3500,6000])]:
        ages=np.repeat(ages,100)
        v=compute_cancel_phase_bank(lag_ns=ages.astype(np.int64)*1000000,order_index=np.arange(len(ages),dtype=np.int64),all_order_count=1000)
        examples.append(dict(name=name,F01=float(v[0]),F03=float(v[2]),F21=float(v[20]),F22=float(v[21])))
    for k in ('F01','F03','F21','F22'): assert np.isclose(examples[0][k],examples[1][k])
    assert np.isclose(examples[2]['F01'],1) and examples[2]['F03']<1
    result=dict(periods=periods,groups=g.groupby(['factor','group']).mean(numeric_only=True).reset_index().to_dict(orient='records'),
                phase_examples=examples,verified_input_files=len(manifest['files']),
                note='All paired stock-days; daily equal-weight summaries; future amplitude is diagnostic only.')
    a.out.mkdir(parents=True,exist_ok=True)
    d.to_csv(a.out/'direction-daily.csv',index=False);g.to_csv(a.out/'direction-groups.csv',index=False)
    (a.out/'phase-direction.json').write_text(json.dumps(result,indent=2,allow_nan=False),encoding='utf-8')
    print(json.dumps(dict(periods=periods,phase_examples=examples),indent=2))


if __name__=='__main__':main()
