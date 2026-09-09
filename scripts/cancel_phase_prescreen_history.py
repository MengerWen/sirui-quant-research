"""人工批准后的日期汇总与训练期固定的历史模型诊断。"""
from __future__ import annotations
import numpy as np
import pandas as pd
from scipy.stats import rankdata
from evaluate_cancel_phase_prescreen import LABEL,CONTROLS,corr,hac,descriptor_names


def fit_transform(train_x,train_s,train_d,knots):
    """所有中心、尺度和折点仅取训练区间的共同样本。"""
    center=train_x.mean(axis=0);scale=train_x.std(axis=0)
    scale=np.where(scale>0,scale,1.)
    sc=float(train_s.mean());ss=float(train_s.std()) or 1.
    dc=float(train_d.mean());ds=float(train_d.std()) or 1.
    cuts=np.quantile(train_s,knots)
    return dict(x_center=center.tolist(),x_scale=scale.tolist(),s_center=sc,s_scale=ss,
                d_center=dc,d_scale=ds,shape_cuts=cuts.tolist())


def model_design(x,s,d,transform,model):
    z=(x-np.asarray(transform['x_center']))/np.asarray(transform['x_scale'])
    shape=np.column_stack((s-transform['s_center'],*[np.maximum(0,s-v) for v in transform['shape_cuts']]))/transform['s_scale']
    direction=(d-transform['d_center'])/transform['d_scale']
    columns=[np.ones((len(s),1))]
    if model in ('X','X+S','X+S+S*D'):columns.append(z)
    if model in ('S','X+S','X+S+S*D'):columns.append(shape)
    if model=='X+S+S*D':columns.append(shape*direction[:,None])
    return np.column_stack(columns)


def diagnostic_models(factors,markets,labels,contract,*,names=None):
    """每次只拟合一个 S 和一个 D；所有模型使用同一完整案例。"""
    names=descriptor_names() if names is None else tuple(names)
    if factors.duplicated(['date','code','direction']).any() or markets.duplicated(['date','code']).any() or labels.duplicated(['date','code']).any():
        raise ValueError('duplicate historical keys')
    market_columns=['date','code',*[k for k in CONTROLS if k not in ('log_orders','cancel_relative_intensity')],'return_5m','volume_imbalance']
    joined=factors.merge(markets[market_columns],on=['date','code'],validate='many_to_one').merge(labels[['date','code',LABEL]],on=['date','code'],validate='many_to_one')
    joined['log_orders']=np.log1p(joined.eligible_orders)
    rows=[];fits=[]
    for side,part in joined.groupby('direction',sort=False):
        part=part.sort_values(['date','code']);dates=part.date.to_numpy();years=part.date.str[:4].to_numpy()
        x=part[list(CONTROLS)].to_numpy(float);y=part[LABEL].to_numpy(float)
        for split,train_years,test_year in [('2024_to_2025',('2024',),'2025'),('2024_2025_to_2026H1',('2024','2025'),'2026')]:
            train_dates=np.isin(years,train_years);test_dates=(years==test_year)&(dates<='2026-06-30')
            for direction_state in ('return_5m','volume_imbalance'):
                d=part[direction_state].to_numpy(float)
                model_x=np.column_stack((x,d))
                base=np.isfinite(x).all(axis=1)&np.isfinite(y)&np.isfinite(d)
                for name in names:
                    s=part[name].to_numpy(float);common=base&np.isfinite(s)
                    train=common&train_dates;test=common&test_dates
                    identity=dict(split=split,direction=side,direction_state=direction_state,descriptor=name,
                                  training_count=int(train.sum()),test_count=int(test.sum()),
                                  training_available_count=int(train_dates.sum()),test_available_count=int(test_dates.sum()))
                    if train.sum()<contract['minimum_cell_count'] or not test.any():
                        fits.append({**identity,'status':'insufficient_common_sample'});continue
                    transform=fit_transform(model_x[train],s[train],d[train],contract['model_shape_knots'])
                    transform['x_names']=[*CONTROLS,direction_state]
                    for model in contract['history_models']:
                        design=model_design(model_x[train],s[train],d[train],transform,model)
                        beta,_,rank,_=np.linalg.lstsq(design,y[train],rcond=None)
                        prediction=model_design(model_x[test],s[test],d[test],transform,model)@beta
                        fits.append({**identity,'model':model,'status':'fitted','training_end':str(dates[train].max()),
                            'evaluation_start':str(dates[test].min()),'transform':transform,'coefficients':beta.tolist(),
                            'design_columns':design.shape[1],'design_rank':int(rank),'rank_deficient':rank<design.shape[1]})
                        td=dates[test];actual=y[test]
                        for date in np.unique(dates[test_dates]):
                            mask=td==date;n=int(mask.sum());p=prediction[mask];r=actual[mask]
                            valid=n>=contract['minimum_cell_count']
                            rows.append({**identity,'model':model,'date':str(date),'count':n,
                                'common_sample_loss':int(np.count_nonzero((dates==date)&test_dates))-n,
                                'pearson':corr(p,r) if valid else np.nan,
                                'spearman':corr(rankdata(p),rankdata(r)) if valid else np.nan,
                                'mean_squared_error':float(np.mean((p-r)**2)) if valid else np.nan,
                                'status':'valid' if valid else 'insufficient_cell'})
    return pd.DataFrame(rows),fits


def model_period_summary(daily):
    rows=[]
    if daily.empty:return pd.DataFrame()
    keys=['split','direction','direction_state','descriptor','model']
    for identity,part in daily.groupby(keys,sort=False):
        quarters=pd.to_datetime(part.date).dt.to_period('Q').astype(str)
        for period,mask in [('all',np.ones(len(part),bool)),*[(q,quarters.eq(q).to_numpy()) for q in quarters.unique()]]:
            selected=part.loc[mask].sort_values('date')
            for metric in ('pearson','spearman','mean_squared_error'):
                v=selected[metric].to_numpy(float);finite=np.isfinite(v)
                rows.append({**dict(zip(keys,identity)),'period':period,'metric':metric,'days':int(finite.sum()),
                    'date_equal_mean':float(v[finite].mean()) if finite.any() else np.nan,
                    **{f'hac_se_lag_{lag}':hac(v,lag) for lag in (1,5,10)}})
    return pd.DataFrame(rows)
