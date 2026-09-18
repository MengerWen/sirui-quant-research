"""对封存的三方向撤单相位面板进行逐日诊断；不改变因子或标签。"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import time

for key in ('OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS', 'OMP_NUM_THREADS'):
    os.environ[key] = '1'
import numpy as np
import pandas as pd
from scipy.stats import rankdata

HERE = Path(__file__).resolve().parent
RAW = Path('D:/MG/！Internship/BUILD/汇报/data/cancel-phase-2026-09-06/raw')
ASSET = Path('D:/MG/！Internship/BUILD/汇报/content/assets/cancel-phase-2026-09-06/report.json')
LABEL = 'ret_intraday_vwap_0944_0945_from_d1_0935_last'
SIDES = ('total', 'buy', 'sell')
FEATURES = ['cancel_events','eligible_orders','cancel_orders','cancel_fraction','q_pair',
            'price','open_to_0935_return','abs_open_to_0935_move','window_order_messages',
            'prev_amount','prev_turnover','prev_num_trades','prev_cap','prev_range',
            'prev_illiquidity','chinext']


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for b in iter(lambda:f.read(1048576), b''): h.update(b)
    return h.hexdigest()


def corr(x, y):
    x, y = np.asarray(x, float), np.asarray(y, float)
    ok = np.isfinite(x) & np.isfinite(y)
    if ok.sum() < 3: return np.nan
    x, y = x[ok], y[ok]
    x, y = x-x.mean(), y-y.mean()
    den = np.sqrt((x@x)*(y@y))
    return float(x@y/den) if den else np.nan


def rcorr(x, y):
    ok = np.isfinite(x) & np.isfinite(y)
    return corr(rankdata(x[ok]), rankdata(y[ok])) if ok.sum() >= 3 else np.nan


def nw(values, lag):
    x = np.asarray(values, float)
    x = x[np.isfinite(x)]
    if len(x)<3: return np.nan, np.nan
    e = x-x.mean(); v = e@e/len(e)
    for k in range(1, min(lag,len(e)-1)+1): v += 2*(1-k/(lag+1))*(e[k:]@e[:-k]/len(e))
    se = np.sqrt(max(v,0)/len(e))
    return float(se), float(x.mean()/se) if se else np.nan


def market_inputs():
    p = HERE/'inputs'
    bars = pd.read_parquet(p/'company_l1_daily_bar_and_shares.parquet')
    bars['code'] = bars.order_book_id.str[:6]
    bars['date'] = bars.date.astype(str)
    for c in ['prev_close','open','close','high','low','total_turnover','volume','num_trades','circulation_a']:
        bars[c] = pd.to_numeric(bars[c], errors='coerce')
    bars = bars.sort_values(['code','date']).reset_index(drop=True)
    assert not bars.duplicated(['code','date']).any()
    bars['amount'] = bars.total_turnover
    bars['turnover'] = bars.volume/bars.circulation_a.where(bars.circulation_a>0)
    bars['cap'] = bars.close*bars.circulation_a
    bars['range'] = (bars.high-bars.low)/bars.prev_close.where(bars.prev_close>0)
    bars['illiquidity'] = abs(np.log(bars.close/bars.prev_close))/bars.total_turnover.where(bars.total_turnover>0)*1e8
    features = ['amount','turnover','num_trades','cap','range','illiquidity']
    previous = bars.groupby('code',sort=False)[features].shift(1)
    previous.columns = ['prev_'+c for c in features]
    frame = pd.concat([bars[['code','date','open']],previous],axis=1)
    # 上一条有记录的交易日；日期保留，便于识别停牌或历史缺口。
    frame['previous_bar_date'] = bars.groupby('code',sort=False).date.shift(1)
    flow = pd.read_parquet(p/'window_order_flow.parquet')
    flow['code'] = flow.code.astype(str).str.zfill(6); flow['date'] = flow.date.astype(str)
    assert not flow.duplicated(['code','date']).any()
    frame = frame.merge(flow,on=['code','date'],how='outer',validate='one_to_one')
    path = p/'market_features.parquet'; frame.to_parquet(path,index=False)
    return {d:f.set_index('code').drop(columns='date') for d,f in frame.groupby('date')}


def load_indexed(path, date):
    d = pd.read_parquet(path)
    assert d.date.eq(date).all() and not d.code.duplicated().any(), str(path)
    return d.set_index('code').sort_index()


def analyze_day(job):
    date, columns, market = job
    label = load_indexed(RAW/f'labels/intraday_labels/intraday_vwap_0944_0945_from_0935_v1/shards/date={date}.parquet',date)
    panels, diags = {}, {}
    for side in SIDES:
        root = RAW if side=='total' else RAW/side
        panels[side] = load_indexed(root/f'panel/days/{date}/factors.parquet',date)
        diags[side] = load_indexed(HERE/f'inputs/{side}/{date}/diagnostics.parquet',date)
        assert panels[side].index.equals(label.index) and diags[side].index.equals(label.index)
    for c in ['cancel_events','eligible_orders','cancel_orders']:
        assert np.array_equal(diags['total'][c],diags['buy'][c]+diags['sell'][c])
    common_features = pd.DataFrame(index=label.index)
    common_features['price'] = label.price_d1_0935_last_raw
    common_features['chinext'] = label.index.str.startswith('30').astype(float)
    if market is not None:
        common_features = common_features.join(market)
        common_features['open_to_0935_return'] = common_features.price/common_features.open.where(common_features.open>0)-1
        common_features['abs_open_to_0935_move'] = common_features.open_to_0935_return.abs()
    for c in FEATURES:
        if c not in common_features: common_features[c] = np.nan
    y_all = label[LABEL].to_numpy(float)
    market_mean = np.nanmean(y_all)
    rows, groups, exposure, support, common = [], [], [], [], []
    ident = {'date':date,'rows':len(label),'labels':int(np.isfinite(y_all).sum()),'market_mean_bps':market_mean*1e4}
    for side in SIDES:
        d = diags[side]; n = d.cancel_events.to_numpy(float); N = d.eligible_orders.to_numpy(float)
        f = common_features.copy()
        for c in ['cancel_events','eligible_orders','cancel_orders']: f[c] = d[c]
        f['cancel_fraction'] = np.divide(n,N,out=np.full(len(n),np.nan),where=N>0)
        f['q_pair'] = np.divide(np.sqrt(n*np.maximum(n-1,0)),N,out=np.full(len(n),np.nan),where=N>0)
        ident[side+'_duplicate_event_rows'] = int((d.cancel_events!=d.cancel_orders).sum())
        ident[side+'_neff_difference'] = float(np.max(np.abs(d.n_eff-n)))
        arr = panels[side][columns].to_numpy(float)
        q2 = f.q_pair.to_numpy()**2
        ok = np.isfinite(arr[:,0]) & np.isfinite(arr[:,12])
        ident[side+'_cka_identity_error'] = float(np.max(np.abs(arr[ok,12:16]-arr[ok,:4]*q2[ok,None])))
        dup_pairs = [(0,16),(1,17),(2,18),(3,19),(20,22),(21,23)]
        ident[side+'_duplicate_factor_error'] = max(float(np.nanmax(abs(arr[:,i]-arr[:,j]))) for i,j in dup_pairs)
        for j,col in enumerate(columns):
            factor = f'F{j+1:02d}'; x_all = arr[:,j]
            finite = np.isfinite(x_all); ok = finite & np.isfinite(y_all)
            x,y,nn = x_all[ok],y_all[ok],n[ok]
            rx,ry = rankdata(x),rankdata(y); gg = np.ceil(rx/len(x)*10).astype(int)
            pos,neg = np.maximum(y,0),np.maximum(-y,0)
            base = dict(date=date,side=side,factor=factor)
            row = dict(**base,rows=len(arr),finite=int(finite.sum()),n=len(x),negative_fraction=float(np.mean(x<0)),
                       ic=corr(x,y),rank_ic=corr(rx,ry),rank_abs=rcorr(x,abs(y)),
                       rank_abs_demeaned=rcorr(x,abs(y-y.mean())),rank_positive=rcorr(x,(y>0).astype(float)),
                       rank_upside=rcorr(x,pos),rank_downside=rcorr(x,neg),
                       low20_fraction=float(np.mean(nn<20)),low100_fraction=float(np.mean(nn<100)))
            endpoints = {}
            bounds = np.quantile(y,[.01,.99]); yc = np.clip(y,*bounds)
            between = 0.0
            for g in range(1,11):
                m = gg==g; z=y[m]; nz=nn[m]; nm=len(z)
                if not nm: continue
                pplus,pminus = np.mean(z>0),np.mean(z<0)
                mup = float(z[z>0].mean()*1e4) if np.any(z>0) else np.nan
                mum = float(-z[z<0].mean()*1e4) if np.any(z<0) else np.nan
                gp = dict(**base,group=g,n=nm,mean_bps=float(z.mean()*1e4),
                          excess_mean_bps=float((z.mean()-market_mean)*1e4),sd_bps=float(z.std(ddof=1)*1e4),
                          abs_bps=float(np.mean(abs(z))*1e4),median_bps=float(np.median(z)*1e4),
                          p10_bps=float(np.quantile(z,.1)*1e4),p90_bps=float(np.quantile(z,.9)*1e4),
                          win_bps=float(yc[m].mean()*1e4),positive_fraction=pplus,negative_fraction=pminus,
                          zero_fraction=float(np.mean(z==0)),positive_cond_bps=mup,negative_cond_bps=mum,
                          upside_bps=float(np.maximum(z,0).mean()*1e4),downside_bps=float(np.maximum(-z,0).mean()*1e4),
                          rank_pct=float(ry[m].mean()/len(y)*100),negative_factor_fraction=float(np.mean(x[m]<0)),
                          low20_fraction=float(np.mean(nz<20)),low100_fraction=float(np.mean(nz<100)),
                          cancel_median=float(np.median(nz)),orders_median=float(np.median(N[ok][m])),
                          price_median=float(np.median(f.price.to_numpy()[ok][m])),
                          low100_return_contribution_bps=float(np.sum(z[nz<100])/nm*1e4),
                          high100_return_contribution_bps=float(np.sum(z[nz>=100])/nm*1e4))
                assert abs(gp['mean_bps']-gp['upside_bps']+gp['downside_bps'])<1e-9
                groups.append(gp); endpoints[g]=gp
                between += nm*(z.mean()-y.mean())**2
            lo,hi=endpoints[1],endpoints[10]
            row.update(spread_bps=hi['mean_bps']-lo['mean_bps'],win_spread_bps=hi['win_bps']-lo['win_bps'],
                       within_ratio=lo['sd_bps']/hi['sd_bps'],eta_squared=between/np.sum((y-y.mean())**2),
                       upside_spread_bps=hi['upside_bps']-lo['upside_bps'],downside_spread_bps=hi['downside_bps']-lo['downside_bps'],
                       probability_component_bps=(hi['positive_fraction']-lo['positive_fraction'])*(hi['positive_cond_bps']+lo['positive_cond_bps'])/2
                       -(hi['negative_fraction']-lo['negative_fraction'])*(hi['negative_cond_bps']+lo['negative_cond_bps'])/2,
                       magnitude_component_bps=(hi['positive_cond_bps']-lo['positive_cond_bps'])*(hi['positive_fraction']+lo['positive_fraction'])/2
                       -(hi['negative_cond_bps']-lo['negative_cond_bps'])*(hi['negative_fraction']+lo['negative_fraction'])/2)
            # 单边行情下组内可能没有上涨或下跌样本，相应条件幅度不可识别。
            decomposable = np.isfinite(row['probability_component_bps']) and np.isfinite(row['magnitude_component_bps'])
            row['decomposition_available'] = int(decomposable)
            row['decomposition_spread_bps'] = row['spread_bps'] if decomposable else np.nan
            if decomposable:
                assert abs(row['spread_bps']-row['probability_component_bps']-row['magnitude_component_bps'])<1e-8
            rows.append(row)
            for feature in FEATURES:
                v = f[feature].to_numpy(float); use = finite & np.isfinite(v)
                exposure.append(dict(**base,feature=feature,n=int(use.sum()),rank_corr=rcorr(x_all[use],v[use])))
            for band,mask in [('lt20',nn<20),('20_99',(nn>=20)&(nn<100)),('100_499',(nn>=100)&(nn<500)),('ge500',nn>=500),('ge100',nn>=100)]:
                count = int(mask.sum())
                support.append(dict(**base,band=band,n=count,rank_ic=rcorr(x[mask],y[mask]) if count>=30 else np.nan,
                                    rank_abs=rcorr(x[mask],abs(y[mask])) if count>=30 else np.nan,
                                    negative_fraction=float(np.mean(x[mask]<0)) if count else np.nan,
                                    abs_bps=float(np.mean(abs(y[mask]))*1e4) if count else np.nan))
    for j,col in enumerate(columns):
        xs = [panels[s][col].to_numpy(float) for s in SIDES]
        ok = np.isfinite(y_all) & np.all(np.isfinite(xs),axis=0)
        y = y_all[ok]; r = dict(date=date,factor=f'F{j+1:02d}',n=int(ok.sum()))
        for s,x in zip(SIDES,xs):
            r[s+'_rank_ic']=rcorr(x[ok],y);r[s+'_rank_abs']=rcorr(x[ok],abs(y))
        r['buy_sell_corr']=rcorr(xs[1][ok],xs[2][ok]);r['total_buy_corr']=rcorr(xs[0][ok],xs[1][ok]);r['total_sell_corr']=rcorr(xs[0][ok],xs[2][ok])
        common.append(r)
    return rows,groups,exposure,support,common,ident


def summarize(d,g,e,s,c):
    periods={'full':('2024-01-01','2026-06-30'),'2024':('2024-01-01','2024-12-31'),
             '2025':('2025-01-01','2025-12-31'),'2026H1':('2026-01-01','2026-06-30')}
    summaries=[];gs=[];es=[];ss=[];cs=[]
    for period,(start,end) in periods.items():
        dd=d[d.date.between(start,end)]
        for (side,factor),block in dd.groupby(['side','factor']):
            r=dict(period=period,side=side,factor=factor,days=len(block),paired=int(block.n.sum()))
            for col in block.select_dtypes('number').columns:r[col]=float(block[col].mean())
            r['decomposition_days'] = int(block.decomposition_available.sum())
            for metric in ['ic','rank_ic','rank_abs','spread_bps']:
                for lag in [1,5,10]:
                    r[f'{metric}_nw_se{lag}'],r[f'{metric}_nw_t{lag}']=nw(block.sort_values('date')[metric],lag)
            r['positive_spread_day_fraction']=float((block.spread_bps>0).mean())
            r['positive_rank_day_fraction']=float((block.rank_ic>0).mean())
            summaries.append(r)
        for (side,factor,group),block in g[g.date.between(start,end)].groupby(['side','factor','group']):
            r=dict(period=period,side=side,factor=factor,group=group,days=len(block))
            for col in block.select_dtypes('number').columns:
                if col!='group':r[col]=float(block[col].mean())
            r['daily_mean_sd_bps']=float(block.mean_bps.std(ddof=1));r['daily_excess_sd_bps']=float(block.excess_mean_bps.std(ddof=1))
            gs.append(r)
        for source,keys,dest in [(e,['side','factor','feature'],es),(s,['side','factor','band'],ss),(c,['factor'],cs)]:
            block=source[source.date.between(start,end)]
            x=block.groupby(keys).mean(numeric_only=True).reset_index();x['period']=period
            x['days']=block.groupby(keys).size().to_numpy()
            if source is e:x['correlation_days']=block.groupby(keys).rank_corr.count().to_numpy()
            dest.append(x)
    pd.DataFrame(summaries).to_csv(HERE/'factor_summary.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(gs).to_csv(HERE/'group_summary.csv',index=False,encoding='utf-8-sig')
    for name,parts in [('exposure_summary',es),('support_summary',ss),('common_sample_summary',cs)]:pd.concat(parts).to_csv(HERE/f'{name}.csv',index=False,encoding='utf-8-sig')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--workers',type=int,default=4);a=parser.parse_args()
    started=time.time();report=json.loads(ASSET.read_text(encoding='utf-8'))
    columns=[f['column'] for f in report['factors']];dates=report['dates'];assert len(columns)==24 and len(dates)==601
    inputs=[]
    for side in SIDES:
        root=RAW if side=='total' else RAW/side
        manifest=root/'input-manifest.json'
        for f in json.loads(manifest.read_text(encoding='utf-8'))['files']:
            path=root/f['path'];h=sha(path);assert h==f['sha256'],str(path)
            inputs.append(dict(path=str(path),sha256=h))
    transfer=json.loads((HERE.parent/'evidence/2026-09-09-cancel-phase-buy-sell/TRANSFER_MANIFEST.json').read_text(encoding='utf-8'))
    entries=transfer['files'];entries=list(entries.values()) if isinstance(entries,dict) else entries
    expected={f['path']:f['sha256'] for f in entries if 'sha256' in f}
    for side in SIDES:
        for date in dates:
            path=HERE/f'inputs/{side}/{date}/diagnostics.parquet';h=sha(path)
            if side!='total':assert h==expected[f'{side}/panel/days/{date}/diagnostics.parquet']
            inputs.append(dict(path=str(path),sha256=h))
    print('input identity checks passed',len(inputs),flush=True)
    market=market_inputs()
    tables=[[],[],[],[],[]];identities=[]
    jobs=[(date,columns,market.get(date)) for date in dates]
    with ProcessPoolExecutor(max_workers=a.workers) as pool:
        for i,result in enumerate(pool.map(analyze_day,jobs,chunksize=3)):
            for dest,src in zip(tables,result[:5]):dest.extend(src)
            identities.append(result[5])
            if (i+1)%30==0:print('days',i+1,'elapsed',round(time.time()-started,1),flush=True)
    frames=[pd.DataFrame(t) for t in tables]
    for name,frame in zip(['daily','groups','exposures','support','common_sample'],frames):frame.to_parquet(HERE/f'{name}.parquet',index=False)
    d,g,e,s,c=frames
    checks=[]
    for side in SIDES:
        root=RAW if side=='total' else RAW/side
        official=pd.read_parquet(root/'evaluation/daily_ic.parquet')
        mapping={col:f'F{i+1:02d}' for i,col in enumerate(columns)}
        official['factor']=official.formal_column.map(mapping)
        pair=d[d.side.eq(side)].merge(official,on=['date','factor'],validate='one_to_one',suffixes=('','_official'))
        assert len(pair)==601*24 and np.array_equal(pair.n,pair.n_official)
        err_ic=float(np.max(abs(pair.ic-pair.pearson_ic)));err_rank=float(np.max(abs(pair.rank_ic-pair.rank_ic_official)))
        assert max(err_ic,err_rank)<1e-12
        official_spread=pd.read_parquet(root/'evaluation/decile_spread.parquet');official_spread['factor']=official_spread.formal_column.map(mapping)
        pair=d[d.side.eq(side)].merge(official_spread,on=['date','factor'],validate='one_to_one')
        err_spread=float(np.max(abs(pair.spread_bps-pair.top_minus_bottom_gross*1e4)));assert err_spread<1e-9
        checks.append(dict(side=side,days=601,evaluations=len(pair),ic_error=err_ic,rank_error=err_rank,spread_bps_error=err_spread))
    summarize(*frames)
    pd.DataFrame(identities).to_csv(HERE/'input_identities.csv',index=False)
    for path in [HERE/'inputs/company_l1_daily_bar_and_shares.parquet',HERE/'inputs/window_order_flow.parquet',ASSET,HERE/'analyze.py']:
        inputs.append(dict(path=str(path),sha256=sha(path)))
    result=dict(days=len(dates),columns=24,directions=SIDES,daily_evaluations=len(d),group_rows=len(g),
                checks=checks,elapsed_seconds=time.time()-started,workers=a.workers,inputs=inputs)
    (HERE/'validation.json').write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='inputs'},indent=2),flush=True)


if __name__=='__main__':main()
