"""人工批准后的日期汇总与训练期固定的历史模型诊断。"""
from __future__ import annotations
import numpy as np
import pandas as pd
from collections import OrderedDict
from pathlib import Path
from scipy.stats import rankdata
from evaluate_cancel_phase_prescreen import LABEL,CONTROLS,corr,hac_lags,descriptor_names


class HistoryProjectionStore:
    """逐日只解码后续需要的列，在本轮本地目录保留有界内存的 Arrow 分片。"""
    def __init__(self,root):
        self.root=Path(root);self.root.mkdir(parents=True,exist_ok=False);self.writers={};self.files={}

    def __enter__(self):return self

    def __exit__(self,*args):
        try:
            for writer in self.writers.values():writer.close()
        finally:
            for file in self.files.values():file.close()

    def append(self,key,table):
        import pyarrow as pa
        if key not in self.writers:
            self.files[key]=pa.OSFile(str(self.root/(key+'.arrow')),'wb')
            self.writers[key]=pa.ipc.new_stream(self.files[key],table.schema)
        self.writers[key].write_table(table)

    def add_day(self,root):
        import pyarrow.compute as pc
        import pyarrow.parquet as pq
        root=Path(root)
        factor_columns=['date','code','direction',*descriptor_names(),'eligible_orders']
        market_columns=['date','code',*[k for k in CONTROLS if k not in ('log_orders','cancel_relative_intensity')],'return_5m','volume_imbalance']
        factors=pq.read_table(root/'factor_diagnostics.parquet',columns=factor_columns)
        daily=pq.read_table(root/'return_diagnostics.parquet')
        for side in ('total','buy','sell'):
            self.append('factors_'+side,factors.filter(pc.equal(factors['direction'],side)))
            self.append('daily_'+side,daily.filter(pc.equal(daily['direction'],side)))
        self.append('markets',pq.read_table(root/'market_states.parquet',columns=market_columns))
        self.append('labels',pq.read_table(root/'evaluation_labels.parquet',columns=['date','code',LABEL]))

    def read(self,key):
        import pyarrow as pa
        with pa.memory_map(str(self.root/(key+'.arrow')),'r') as source:
            return pa.ipc.open_stream(source).read_all().to_pandas()

    def write_daily(self,target):
        import pyarrow as pa
        import pyarrow.parquet as pq
        import hashlib
        local=self.root/'daily_return_diagnostics.parquet';writer=None
        try:
            for side in ('total','buy','sell'):
                with pa.memory_map(str(self.root/('daily_'+side+'.arrow')),'r') as source:
                    for batch in pa.ipc.open_stream(source):
                        if writer is None:writer=pq.ParquetWriter(local,batch.schema,compression='snappy')
                        writer.write_batch(batch)
        finally:
            if writer is not None:writer.close()
        digest=hashlib.sha256()
        with local.open('rb') as source,Path(target).open('xb') as destination:
            while data:=source.read(8*1024*1024):digest.update(data);destination.write(data)
        return digest.hexdigest()


def fit_transform(train_x,train_s,train_d,knots,*,state_transform=None):
    """所有中心、尺度和折点仅取训练区间的共同样本。"""
    if state_transform is None:
        center=train_x.mean(axis=0);scale=train_x.std(axis=0)
        scale=np.where(scale>0,scale,1.)
        dc=float(train_d.mean());ds=float(train_d.std()) or 1.
    else:center,scale,dc,ds=state_transform
    sc=float(train_s.mean());ss=float(train_s.std()) or 1.
    cuts=np.quantile(train_s,knots)
    return dict(x_center=center.tolist(),x_scale=scale.tolist(),s_center=sc,s_scale=ss,
                d_center=dc,d_scale=ds,shape_cuts=cuts.tolist())


def model_design(x,s,d,transform,model):
    columns=[np.ones((len(s),1))]
    if model in ('X','X+S','X+S+S*D'):
        columns.append((x-np.asarray(transform['x_center']))/np.asarray(transform['x_scale']))
    if model in ('S','X+S','X+S+S*D'):
        shape=np.column_stack((s-transform['s_center'],*[np.maximum(0,s-v) for v in transform['shape_cuts']]))/transform['s_scale']
        columns.append(shape)
        if model=='X+S+S*D':columns.append(shape*((d-transform['d_center'])/transform['d_scale'])[:,None])
    return np.column_stack(columns)


def shape_designs(x_design,s,d,transform):
    shape=np.column_stack((s-transform['s_center'],*[np.maximum(0,s-v) for v in transform['shape_cuts']]))/transform['s_scale']
    interaction=shape*((d-transform['d_center'])/transform['d_scale'])[:,None]
    return {'X':x_design,'S':np.column_stack((np.ones((len(s),1)),shape)),
            'X+S':np.column_stack((x_design,shape)),'X+S+S*D':np.column_stack((x_design,shape,interaction))}


def evaluate_prediction(prediction,actual,dates,starts,ends,available,minimum):
    rows=[]
    for date,lo,hi,total in zip(dates,starts,ends,available):
        n=int(hi-lo);p=prediction[lo:hi];r=actual[lo:hi];valid=n>=minimum
        rows.append(dict(date=str(date),count=n,common_sample_loss=int(total)-n,
                         pearson=corr(p,r) if valid else np.nan,
                         spearman=corr(rankdata(p),rankdata(r)) if valid else np.nan,
                         mean_squared_error=float(np.mean((p-r)**2)) if valid else np.nan,
                         status='valid' if valid else 'insufficient_cell'))
    return rows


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
            evaluation_dates,available=np.unique(dates[test_dates],return_counts=True)
            training_available=int(train_dates.sum());test_available=int(test_dates.sum())
            for direction_state in ('return_5m','volume_imbalance'):
                d=part[direction_state].to_numpy(float)
                model_x=np.column_stack((x,d))
                base=np.isfinite(x).all(axis=1)&np.isfinite(y)&np.isfinite(d)
                cases=OrderedDict()
                for name in names:
                    s=part[name].to_numpy(float);common=base&np.isfinite(s)
                    train=common&train_dates;test=common&test_dates
                    identity=dict(split=split,direction=side,direction_state=direction_state,descriptor=name,
                                  training_count=int(train.sum()),test_count=int(test.sum()),
                                  training_available_count=training_available,test_available_count=test_available)
                    if train.sum()<contract['minimum_cell_count'] or not test.any():
                        fits.append({**identity,'status':'insufficient_common_sample'});continue
                    key=np.packbits(train).tobytes()+np.packbits(test).tobytes()
                    if key not in cases:
                        tx=model_x[train];vx=model_x[test];td=dates[test];train_d=d[train];test_d=d[test]
                        center=tx.mean(axis=0);scale=tx.std(axis=0);scale=np.where(scale>0,scale,1.)
                        cases[key]=dict(train_x=tx,test_x=vx,train_d=train_d,test_d=test_d,train_y=y[train],test_y=y[test],
                            state_transform=(center,scale,float(train_d.mean()),float(train_d.std()) or 1.),
                            starts=np.searchsorted(td,evaluation_dates,side='left'),ends=np.searchsorted(td,evaluation_dates,side='right'),
                            training_end=str(dates[train][-1]),evaluation_start=str(td[0]))
                        if len(cases)>4:cases.popitem(last=False)
                    case=cases[key];cases.move_to_end(key)
                    train_s=s[train];test_s=s[test]
                    transform=fit_transform(case['train_x'],train_s,case['train_d'],contract['model_shape_knots'],state_transform=case['state_transform'])
                    transform['x_names']=[*CONTROLS,direction_state]
                    if 'train_design' not in case:
                        case['train_design']=model_design(case['train_x'],train_s,case['train_d'],transform,'X')
                        case['test_design']=model_design(case['test_x'],test_s,case['test_d'],transform,'X')
                    train_designs=shape_designs(case['train_design'],train_s,case['train_d'],transform)
                    test_designs=shape_designs(case['test_design'],test_s,case['test_d'],transform)
                    for model in contract['history_models']:
                        design=train_designs[model]
                        if model=='X' and 'baseline' in case:beta,rank,metrics=case['baseline']
                        else:
                            beta,_,rank,_=np.linalg.lstsq(design,case['train_y'],rcond=None)
                            rank=int(rank)
                            prediction=test_designs[model]@beta
                            metrics=evaluate_prediction(prediction,case['test_y'],evaluation_dates,case['starts'],case['ends'],available,contract['minimum_cell_count'])
                            if model=='X':case['baseline']=(beta,rank,metrics)
                        fits.append({**identity,'model':model,'status':'fitted','training_end':case['training_end'],
                            'evaluation_start':case['evaluation_start'],'transform':transform,'coefficients':beta.tolist(),
                            'design_columns':design.shape[1],'design_rank':rank,'rank_deficient':bool(rank<design.shape[1])})
                        rows.extend({**identity,'model':model,**metric} for metric in metrics)
    return pd.DataFrame(rows),fits


def model_period_summary(daily):
    rows=[]
    if daily.empty:return pd.DataFrame()
    keys=['split','direction','direction_state','descriptor','model']
    quarter_map={d:str(pd.Period(d,freq='Q')) for d in daily.date.unique()}
    for identity,part in daily.groupby(keys,sort=False):
        part=part.sort_values('date');quarters=part.date.map(quarter_map)
        for period,mask in [('all',np.ones(len(part),bool)),*[(q,quarters.eq(q).to_numpy()) for q in quarters.unique()]]:
            selected=part.loc[mask]
            for metric in ('pearson','spearman','mean_squared_error'):
                v=selected[metric].to_numpy(float);finite=np.isfinite(v)
                rows.append({**dict(zip(keys,identity)),'period':period,'metric':metric,'days':int(finite.sum()),
                    'date_equal_mean':float(v[finite].mean()) if finite.any() else np.nan,
                    **{f'hac_se_lag_{lag}':se for lag,se in hac_lags(v).items()}})
    return pd.DataFrame(rows)
