"""单股票 Arrow 输入的值域证明和可共享订单引用索引。"""
from dataclasses import dataclass
import numpy as np
import pandas as pd


def canonical_arrow_events(table,*,day,code):
    """仅在证明与正式规范化一致时返回快速结果，否则交回通用入口。"""
    import pyarrow as pa
    from .cancel_phase_panel import WINDOW
    from .event_windows import CanonicalEventArrays,CanonicalEventBlock
    integers=('channel_no','seq','qty','price_tick','order_id','bid_id','ask_id')
    required=(*integers,'etype','side','ord_type','code','ts')
    if not table.num_rows or any(k not in table.column_names for k in required):return None
    if any(k.startswith('vendor_') for k in table.column_names):return None
    if any(table[k].type!=pa.int64() or table[k].null_count for k in integers):return None
    if table['ts'].type!=pa.timestamp('ns'):return None
    frame=table.to_pandas(use_threads=False)
    ts=frame.ts
    start=pd.Timestamp(day);cutoff=pd.Timestamp(day+' 09:35:00')
    if ts.isna().any() or not (ts.ge(start)&ts.lt(start+pd.Timedelta(days=1))).all() or not frame.code.eq(code).all():
        raise ValueError('stock/day identity mismatch')
    before=ts.lt(cutoff)
    if not before.all():frame=frame.loc[before].reset_index(drop=True)
    if frame.empty:return None
    seq=frame.seq.to_numpy();channel=frame.channel_no.to_numpy()
    if np.any(channel!=channel[0]) or np.any(seq[1:]<seq[:-1]):return None
    if np.any(seq[1:]==seq[:-1]):raise ValueError('duplicate source event sequence')
    decoded={}
    definitions={'etype':({'order':0,'trade':1,'cancel':2},-1),
                 'side':({'B':1,'S':-1,'N':0,'':0},0),
                 'ord_type':({'L':0,'M':1,'U':2,'':0},0)}
    for name,(mapping,missing) in definitions.items():
        column=frame[name]
        categorical=column.array if isinstance(column.dtype,pd.CategoricalDtype) else pd.Categorical(column)
        categories=categorical.categories.to_numpy()
        if any(value not in mapping for value in categories):return None
        codes=categorical.codes
        if name=='etype' and np.any(codes<0):return None
        lookup=np.asarray([mapping[v] for v in categories]+[missing],np.int8)
        decoded[name]=lookup[np.where(codes<0,len(categories),codes)]
        values=column.astype(object).to_numpy(copy=True)
        values[codes<0]=''
        frame[name]=values
    orders=decoded['etype']==0
    if np.any(decoded['side'][orders]==0):return None
    # 参考事件沿用文本语义；盘口数值列中的空类型仍按正式 L 处理。
    frame['code']=frame.code.astype(object)
    evidence=frame.ts.ge(pd.Timestamp(day+' 09:30:00')).to_numpy()
    frame['formal_view']=np.where(evidence,'evidence','context')
    frame['event_pos']=np.arange(len(frame),dtype=np.int64)
    arrays=CanonicalEventArrays(kind=decoded['etype'],side=decoded['side'],ord_type=decoded['ord_type'],
        evidence=evidence,ts_ns=frame.ts.to_numpy('datetime64[ns]').view(np.int64),
        **{k:frame[k].to_numpy(np.int64,copy=False) for k in (*integers[1:],'event_pos')})
    return CanonicalEventBlock(frame,np.flatnonzero(~evidence),np.flatnonzero(evidence),
                               np.empty(0,np.int64),window_spec=WINDOW,event_arrays=arrays)


@dataclass(frozen=True)
class OrderIndex:
    positions: np.ndarray
    ordered: np.ndarray
    keys: np.ndarray
    order_slot: np.ndarray
    bid_slot: np.ndarray
    ask_slot: np.ndarray


def prepare_order_index(canonical):
    a=canonical.event_arrays
    if a is None:return None
    positions=np.flatnonzero(a.kind==0);ids=a.order_id[positions]
    if not len(ids) or np.any(ids<=0):return None
    ordered=np.argsort(ids,kind='stable');keys=ids[ordered]
    if np.any(keys[1:]==keys[:-1]):return None
    def slots(values,mask):
        result=np.full(len(values),-1,np.int64);selected=values[mask]
        found=np.searchsorted(keys,selected);safe=np.minimum(found,len(keys)-1)
        valid=(found<len(keys))&(keys[safe]==selected)
        result[mask]=np.where(valid,found,-1)
        return result
    return OrderIndex(positions,ordered,keys,slots(a.order_id,a.kind!=1),
                      slots(a.bid_id,a.kind==1),slots(a.ask_id,a.kind==1))


class ReferenceCandidates:
    """按原有股票排序的并列规则保留三类参考样本。"""
    def __init__(self):self.best={}

    def retain(self,result):
        count=int(result['histograms']['total'].sum())
        candidates={'raw':(-result['raw_events'],result['code']),
                    'cancel':(-count,result['code'])}
        if count>0:candidates['positive']=(count,result['code'])
        previous={id(item[1]):item[1] for item in self.best.values()}
        for key,score in candidates.items():
            if key not in self.best or score<self.best[key][0]:self.best[key]=(score,result)
        selected={id(item[1]) for item in self.best.values()}
        previous[id(result)]=result
        for identity,item in previous.items():
            if identity not in selected:
                item.pop('reference_orders',None);item.pop('market_reference',None)
