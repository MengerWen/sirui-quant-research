"""按成交前原生A的可观测性恢复指定批次的空方向。"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import inspect

import numpy as np
import pandas as pd

from .formal_exactness import frame_input_identities
from .formal_model328_manifest import content_hash

POLICY='sse-observed-native-a-leg-v1'
DATES=('2026-07-13','2026-07-14')
MARKER='sse_trade_side_recovery'


def missing_sides(values):
    text=values.astype('string').str.strip().str.upper()
    return text.isna() | text.isin(('',r'\N','NULL'))


def derive_trade_directions(order,trade):
    """只比较同频道原生A的事件序列；订单编号仅作关联键。"""
    if trade.empty:return pd.Series(index=trade.index,dtype=object)
    adds=order.drop_duplicates()
    keys=pd.MultiIndex.from_arrays([adds.channel_no.astype('int64'),adds.order_id.astype('int64')])
    if keys.duplicated().any():raise ValueError('原生A的订单身份重复或冲突')
    sequence=adds.seq.to_numpy(dtype=np.int64);sides=adds.side.astype(str).str.upper().to_numpy()
    trade_sequence=trade.seq.to_numpy(dtype=np.int64)
    observed=[]
    for field,expected in (('bid_id','B'),('ask_id','S')):
        references=pd.MultiIndex.from_arrays([trade.channel_no.astype('int64'),trade[field].astype('int64')])
        positions=keys.get_indexer(references)
        present=positions>=0
        selected=np.flatnonzero(present)
        present[selected]=sequence[positions[selected]]<trade_sequence[selected]
        selected=np.flatnonzero(present)
        if np.any(sides[positions[selected]]!=expected):raise ValueError('原生A与成交引用的买卖腿冲突')
        observed.append(present)
    buy,sell=observed
    unknown=~buy & ~sell
    if unknown.any():
        raise ValueError('成交前两腿均无原生A，无法恢复方向：'+str(trade_sequence[unknown][:5].tolist()))
    return pd.Series(np.where(buy & sell,'N',np.where(sell,'B','S')),index=trade.index,dtype=object)


def algorithm_sha256():
    text=POLICY+repr(DATES)+''.join(inspect.getsource(f) for f in
        (missing_sides,derive_trade_directions,source_input_identity,recover_stock))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def validate_policy(value):
    normal=value.get('normal_validation',{})
    if (value.get('schema_version')!='sse-trade-side-recovery-policy-v1'
            or value.get('policy')!=POLICY or value.get('allowed_dates')!=list(DATES)
            or value.get('algorithm_sha256')!=algorithm_sha256()
            or value.get('requires_all_source_sides_missing') is not True
            or value.get('content_sha256')!=content_hash({k:v for k,v in value.items() if k!='content_sha256'})
            or normal.get('status')!='accepted' or normal.get('date') in DATES
            or normal.get('stocks_expected',0)<=0 or normal.get('stocks_checked')!=normal['stocks_expected']
            or normal.get('trades',0)<=0
            or any(normal.get(k)!=0 for k in ('mismatches','unresolved','source_missing'))
            or len(normal.get('universe_sha256',''))!=64):
        raise ValueError('方向恢复尚无完整正常日逐笔等价凭证')
    return value


def source_input_identity(item):
    return content_hash(dict(date=item.date,code=item.code,
        frames={name:frame_input_identities(getattr(item,name))['multiset'] for name in ('order','trade','cancel')}))


def recover_stock(item,policy):
    if item.date not in DATES:raise ValueError('方向恢复仅限2026年7月13、14日')
    if MARKER in item.trade.attrs:raise ValueError('方向恢复不能重复应用')
    if not missing_sides(item.trade.side).all():
        raise ValueError('方向恢复要求本股全部成交源方向为空；非空源字段保持原样')
    original=source_input_identity(item)
    directions=derive_trade_directions(item.order,item.trade)
    trade=item.trade.copy();trade['side']=directions
    marker=dict(policy=POLICY,policy_content_sha256=policy['content_sha256'],date=item.date,code=item.code,
        original_input_sha256=original,recovered_rows=len(trade),
        directions={str(k):int(n) for k,n in directions.value_counts().items()})
    marker['content_sha256']=content_hash(marker);trade.attrs[MARKER]=marker
    return replace(item,trade=trade)
