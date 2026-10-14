"""Explicit research-v2 identities, conditional estimates and seeded scenarios."""
from __future__ import annotations
from dataclasses import dataclass,field
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import numpy as np
from .sse_censored_tick_model import TickHazard,PreparedTickHazard,exposure,validate_intervals
from .sse_hidden_remainder_model import HiddenRemainder,groups
from .sse_order_research import FEATURES,TYPES,decode_types

VERSION='sse-original-order-v2-research-1'
SEED=20261013
M=20


def write_order_page(frame,path):
    """订单页使用通用列表及对象元数据，兼容既有 pandas 读取器。"""
    import pyarrow as pa
    import pyarrow.parquet as pq
    table=pa.Table.from_pandas(frame,preserve_index=False)
    metadata=dict(table.schema.metadata or {})
    pandas_metadata=json.loads(metadata[b'pandas'])
    for index,field in enumerate(table.schema):
        if not pa.types.is_fixed_size_list(field.type):continue
        value_type=pa.int64() if pa.types.is_integer(field.type.value_type) else field.type.value_type
        target=pa.list_(value_type)
        table=table.set_column(index,field.with_type(target),table.column(index).cast(target))
        column=next(c for c in pandas_metadata['columns'] if c['field_name']==field.name)
        column.update(pandas_type='list',numpy_type='object',metadata=None)
    metadata[b'pandas']=json.dumps(pandas_metadata).encode()
    pq.write_table(table.replace_schema_metadata(metadata),path,compression='zstd')


def keyed_uniform(frame,seed=SEED,m=M):
    """Per-identity counter draws do not depend on batching or worker order."""
    def mix(x):
        with np.errstate(over='ignore'):
            x=(x ^ (x>>np.uint64(30)))*np.uint64(0xbf58476d1ce4e5b9)
            x=(x ^ (x>>np.uint64(27)))*np.uint64(0x94d049bb133111eb)
        return x ^ (x>>np.uint64(31))
    dates=frame.date.str.replace('-','',regex=False).to_numpy(np.uint64)
    codes=frame.code.to_numpy(np.uint64)
    key=mix(frame.order_id.to_numpy(np.uint64)) ^ mix(dates) ^ mix(codes+np.uint64(1<<32))
    key^=mix(frame.channel_no.to_numpy(np.uint64)+np.uint64(1<<40))
    key^=np.where(frame.market.eq('XSHG'),np.uint64(0x61a928c743f2b058),np.uint64(0x28ab1248511739fd))
    return np.column_stack([(mix(key ^ np.uint64(seed) ^ mix(np.full(len(key),j+1,np.uint64)))>>np.uint64(11)).astype(float)/2**53 for j in range(m)])


class TailReferenceHazard:
    """Own exchange within observed exact-stop range, reference shape above it."""
    def __init__(self,own,reference,cut):
        if own.market!='XSHG' or reference.market!='XSHE':raise ValueError('tail alternative requires SSE own and SZSE reference models')
        if own.feature_names!=reference.feature_names:raise ValueError('tail feature identities differ')
        self.own,self.reference,self.cut=own,reference,np.asarray(cut,np.int64)

    def cuts(self,n):
        return np.broadcast_to(self.cut,(n,))

    def log_survival(self,k,x):
        k=np.asarray(k,np.int64);cut=self.cuts(len(k))
        continued=-np.logaddexp(0,self.reference.eta(x))
        return self.own.log_survival(np.minimum(k,cut),x)+np.sum(
            (exposure(np.maximum(k,cut),self.reference.knots)-exposure(cut,self.reference.knots))*continued,axis=1)

    def relative(self,lower,upper,x,continued=None):
        cut=self.cuts(len(lower))
        own,reference=continued or (-np.logaddexp(0,self.own.eta(x)),-np.logaddexp(0,self.reference.eta(x)))
        return np.sum((exposure(np.minimum(upper,cut),self.own.knots)-exposure(np.minimum(lower,cut),self.own.knots))*own,axis=1)+np.sum(
            (exposure(np.maximum(upper,cut),self.reference.knots)-exposure(np.maximum(lower,cut),self.reference.knots))*reference,axis=1)

    def interval_log_probability(self,lower,upper,x):
        lower,upper=validate_intervals(lower,upper)
        a=self.log_survival(lower,x);delta=self.relative(lower,upper+1,x)
        return a+np.log(-np.expm1(delta))

    def conditional_quantile(self,u,lower,upper,x):
        return self.prepare(lower,upper,x).quantile(u)

    def prepare(self,lower,upper,x):
        lower,upper=validate_intervals(lower,upper)
        return PreparedTickHazard(lower,upper,self.own.knots,-np.logaddexp(0,self.own.eta(x)),
                                  self.reference.knots,-np.logaddexp(0,self.reference.eta(x)),self.cuts(len(lower)))

    def conditional_mode(self,lower,upper,x):
        return self.prepare(lower,upper,x).mode()


@dataclass
class OriginalV2:
    limit: TickHazard
    hidden: HiddenRemainder
    rules: dict
    source_identity: dict
    tail_cut: int
    tail_cuts: dict=field(default_factory=dict)

    def __post_init__(self):
        if self.limit.market!=self.hidden.market or self.limit.fitting_dates!=self.hidden.fitting_dates:
            raise ValueError('model exchange or fitting dates differ')
        if self.limit.feature_names!=FEATURES:raise ValueError('limit design identity differs')

    def to_dict(self):
        return dict(version=VERSION,limit=self.limit.to_dict(),hidden=self.hidden.to_dict(),rules=self.rules,
                    source_identity=self.source_identity,tail_cut=self.tail_cut,tail_cuts=self.tail_cuts,
                    identification=dict(limit='conditional on L and rare-depth mixture weights',
                                        market_type='feasible probability set; unidentifiable subdivisions have no point probability',
                                        hidden_remainder=self.hidden.to_dict()['identification']),seed=SEED,m=M)

    @property
    def parameter_hash(self):
        return hashlib.sha256(json.dumps(self.to_dict(),sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

    @classmethod
    def from_dict(cls,value):
        if value['version']!=VERSION:raise ValueError('v2 cache identity differs')
        return cls(TickHazard.from_dict(value['limit']),HiddenRemainder.from_dict(value['hidden']),
                   value['rules'],value['source_identity'],value['tail_cut'],value.get('tail_cuts',{}))

    def cuts(self,frame):
        if not self.tail_cuts:return np.full(len(frame),self.tail_cut,np.int64)
        return np.array([self.tail_cuts.get(k,0) for k in groups(frame,np.ones(len(frame),int))],np.int64)

    def identity(self,*,seed=SEED,reference=None):
        parameters=self.parameter_hash if reference is None else hashlib.sha256(json.dumps(
            dict(own=self.parameter_hash,reference=reference.parameter_hash,cuts=self.tail_cuts,cut=self.tail_cut),sort_keys=True).encode()).hexdigest()
        return dict(version=VERSION,rules=self.rules,model_parameter_sha256=parameters,own_parameter_sha256=self.parameter_hash,
                    fitting_dates=list(self.limit.fitting_dates),market=self.limit.market,seed=seed,m=M,
                    tail_reference_sha256=reference.parameter_hash if reference is not None else None,
                    tail_cut=self.tail_cut if reference is not None else None,
                    tail_cuts=self.tail_cuts if reference is not None else None,
                    cache_namespace='original-order-v2-research')

    def estimate(self,frame,*,seed=SEED,reference=None,workers=1,batch_rows=32768,columnar=False):
        if not 1<=workers<=16 or batch_rows<1:raise ValueError('invalid estimation resource budget')
        if workers>1 and len(frame)>batch_rows:
            import pandas as pd
            with ThreadPoolExecutor(max_workers=workers) as pool:
                parts=pool.map(lambda start:self.estimate(frame.iloc[start:start+batch_rows],seed=seed,reference=reference,columnar=columnar),
                               range(0,len(frame),batch_rows))
                return pd.concat(parts,ignore_index=True)
        if set(frame.market.unique())!={self.limit.market}:raise ValueError('foreign exchange estimates')
        frame=frame.reset_index(drop=True)
        result=frame.copy();n=len(frame)
        def lists(values):
            if not columnar:return values.tolist()
            import pandas as pd
            import pyarrow as pa
            array=pa.FixedSizeListArray.from_arrays(pa.array(values.reshape(-1)),values.shape[1])
            return pd.Series(array,dtype=pd.ArrowDtype(array.type))
        u=keyed_uniform(frame,seed,M)
        hidden_u=keyed_uniform(frame,seed+2,M)
        result['observed_exact_stop_ceiling']=self.cuts(frame)
        result['within_observed_exact_stop_range']=frame.upper_k.lt(result.observed_exact_stop_ceiling)&frame.lower_k.ge(0)
        probability=self.hidden.probability(frame)
        known=frame.proof_qty.ge(0).to_numpy()
        result['hidden_remainder_probability']=probability
        result['hidden_probability_identified']=np.isfinite(probability)
        masks=frame.types.to_numpy(np.int64)
        allowed=((masks[:,None]>>np.arange(len(TYPES)))&1).astype(bool)
        identified=allowed.sum(1)==1
        result['type_probability_identified']=identified
        result['type_point']=np.where(identified,np.asarray(TYPES,object)[allowed.argmax(1)],'')
        lower_prob=np.zeros(allowed.shape);upper_prob=allowed.astype(float)
        lower_prob[identified]=upper_prob[identified]
        mixture=(~identified)&allowed[:,1]&np.isfinite(probability) if self.limit.market=='XSHG' else np.zeros(n,bool)
        lower_prob[mixture,1]=probability[mixture]
        upper_prob[mixture]=np.where(allowed[mixture],1-probability[mixture,None],0.)
        upper_prob[mixture,1]=1.
        result['type_probability_lower']=lists(lower_prob);result['type_probability_upper']=lists(upper_prob)
        eligible=frame.active.to_numpy() & frame.lower_k.ge(0).to_numpy() & frame.upper_k.ge(frame.lower_k).to_numpy()
        price=np.full((n,M),-1,np.int64);point=np.full(n,-1,np.int64);q10=point.copy();q50=point.copy();q90=point.copy()
        if eligible.any():
            f=frame.loc[eligible];x=f[list(FEATURES)].to_numpy(float)
            hazard=self.limit if reference is None else TailReferenceHazard(self.limit,reference.limit,self.cuts(f))
            lower,upper=f.lower_k.to_numpy(),f.upper_k.to_numpy()
            sign=np.where(f.side.eq('B'),1,-1)
            prepared=hazard.prepare(lower,upper,x)
            k=np.column_stack([prepared.quantile(u[eligible,j]) for j in range(M)])
            price[eligible]=f.opposite_best.to_numpy()[:,None]+sign[:,None]*k
            point[eligible]=f.opposite_best.to_numpy()+sign*prepared.mode()
            for quantile,out in ((.5,q50),(.1,q10),(.9,q90)):
                out[eligible]=f.opposite_best.to_numpy()+sign*prepared.quantile(quantile)
        fixed=frame.limit_lower.ge(0)&frame.limit_lower.eq(frame.limit_upper)
        price[fixed]=frame.loc[fixed,'limit_lower'].to_numpy()[:,None]
        point[fixed]=frame.loc[fixed,'limit_lower'];q10[fixed]=point[fixed];q50[fixed]=point[fixed];q90[fixed]=point[fixed]
        base=(frame.executed+frame.residual_qty).to_numpy(np.int64)
        quantities=np.repeat(base[:,None],M,axis=1)
        hidden=np.zeros((n,M),bool)
        missing_excess=np.zeros(n,bool)
        for j in range(M):
            hidden[:,j]=np.isfinite(probability)&(hidden_u[:,j]<np.nan_to_num(probability))&~known
            if hidden[:,j].any():
                f=frame.loc[hidden[:,j]]
                excess=self.hidden.excess_quantile(f,keyed_uniform(f,seed+1,M)[:,j])
                if not np.isfinite(excess).all():
                    missing_excess[np.flatnonzero(hidden[:,j])[~np.isfinite(excess)]]=True
                    hidden[np.flatnonzero(hidden[:,j])[~np.isfinite(excess)],j]=False
                positions=np.flatnonzero(hidden[:,j]);excess=excess[np.isfinite(excess)]
                q=base[positions]+np.maximum(np.ceil(excess),1).astype(np.int64)
                star=frame.board.iloc[positions].eq('star').to_numpy()
                q=np.where(star,np.maximum(q,200),((q+99)//100)*100)
                q=np.minimum(q,np.where(star,50000,1000000))
                quantities[positions,j]=q
        quantities[known]=frame.loc[known,'proof_qty'].to_numpy(np.int64)[:,None]
        unavailable=frame.source_status.str.startswith('native_book_unavailable').to_numpy() if 'source_status' in frame else np.zeros(n,bool)
        unavailable|=~frame.episode_complete.to_numpy() & ~known
        quantity_unavailable=unavailable|missing_excess|(~known&~np.isfinite(probability))
        hidden=(quantities>base[:,None])&frame.residual_qty.eq(0).to_numpy()[:,None]
        quantities[quantity_unavailable]=-1;price[unavailable]=-1;point[unavailable]=-1;q10[unavailable]=-1;q50[unavailable]=-1;q90[unavailable]=-1
        hidden[quantity_unavailable]=False
        result['limit_point_conditional_L']=point
        result['limit_q50_conditional_L']=q50
        result['limit_q10_conditional_L']=np.minimum(q10,q90);result['limit_q90_conditional_L']=np.maximum(q10,q90)
        result['sample_limit_conditional_L']=lists(price)
        result['estimate_unavailable']=unavailable
        result['limit_estimate_unavailable']=point<0
        result['quantity_estimate_unavailable']=quantity_unavailable
        result['quantity_point_kind']=np.where(quantity_unavailable,'unknown',np.where(known,'proved','rare_depth_transport'))
        result['quantity_point']=np.round(quantities.mean(1)).astype(np.int64)
        result['quantity_q10']=np.quantile(quantities,.1,axis=1,method='inverted_cdf').astype(np.int64)
        result['quantity_q90']=np.quantile(quantities,.9,axis=1,method='inverted_cdf').astype(np.int64)
        result['sample_quantity']=lists(quantities)
        hidden_value=hidden.astype(np.int8);hidden_value[quantity_unavailable]=-1
        result['sample_hidden_remainder']=lists(hidden_value)
        result['sample_type_feasible']=lists(np.where(hidden,masks[:,None]&((1<<1)|(1<<5)),masks[:,None]))
        result['matching_witness_protection']=np.where(frame.active,frame.worst_price,-1)
        # Flows contain attribute endpoints and their type constraints. They
        # cannot be interpreted as bounds of an arbitrary nonmonotone statistic.
        result['lower_flow_limit_price']=np.where(frame.side.eq('B'),frame.limit_lower,frame.limit_upper)
        result['upper_flow_limit_price']=np.where(frame.side.eq('B'),frame.limit_upper,frame.limit_lower)
        result['lower_flow_quantity']=frame.qty_lower
        result['upper_flow_quantity']=frame.qty_upper
        result['version']=VERSION;result['model_parameter_sha256']=self.identity(seed=seed,reference=reference)['model_parameter_sha256']
        result['rule_text_sha256']=self.rules['official_sse_text_sha256']
        result['rule_catalog_sha256']=self.rules.get('catalog_sha256','')
        result['fitting_dates']='|'.join(self.limit.fitting_dates)
        result['seed']=seed
        return result
