"""候选度数与 old-at-new 距离诊断；不估计响应专用尺度。"""
from collections import Counter
import math

import numpy as np
import pandas as pd


class CandidateMarketabilityDiagnostics:
    _pair_sink_kind='calibration'
    _publishes_on_finish=True
    required_columns=('replacement_order_id','old_price_tick','side')

    def __init__(self,value,quote):
        self.ids=pd.Index(value.lifecycle.order_id.to_numpy(np.int64))
        self.degrees=np.zeros(len(self.ids),dtype=np.int64)
        pre=value.event_prestate.loc[value.event_prestate.event_leg.eq('order')].set_index('action_order_id')
        # 前态盘口是原始价格单位；候选流的 old_price_tick 已由 formal_pairing 换算为档。
        tick=float(quote.raw_units_per_tick)
        self.bid=pre.best_bid_tick_pre.reindex(self.ids).to_numpy(float,na_value=np.nan)/tick
        self.ask=pre.best_ask_tick_pre.reindex(self.ids).to_numpy(float,na_value=np.nan)/tick
        self.hist=Counter()
        self.zero=self.missing=self.edges=0
        self.result=None

    def begin(self,**kwargs):
        pass

    def consume_view(self,view):
        from run_open5m_kernel_calibration_szse_history import _view_numpy
        ids=_view_numpy(view,'replacement_order_id')
        positions=self.ids.get_indexer(ids)
        if (positions<0).any(): raise ValueError('candidate diagnostic references another order population')
        unique,counts=np.unique(positions,return_counts=True)
        self.degrees[unique]+=counts
        side=_view_numpy(view,'side')
        opponent=np.where(side=='B',self.ask[positions],self.bid[positions])
        old=_view_numpy(view,'old_price_tick').astype(float)
        distance=np.maximum(np.where(side=='B',1.,-1.)*(opponent-old),0.)
        finite=np.isfinite(distance)
        positive=distance[finite & (distance>0)]
        values,counts=np.unique(positive,return_counts=True)
        self.hist.update(dict(zip(values.tolist(),counts.tolist())))
        self.zero+=int((finite & (distance==0)).sum())
        self.missing+=int((~finite).sum())
        self.edges+=len(ids)

    def finish(self,**kwargs):
        degree,counts=np.unique(self.degrees,return_counts=True)
        n=sum(self.hist.values())
        cumulative=0; quantiles={}; targets={q:max(1,math.ceil(q*n)) for q in (.5,.99)}
        for value,count in sorted(self.hist.items()):
            cumulative+=count
            for q,target in targets.items():
                if q not in quantiles and cumulative>=target: quantiles[q]=value
        self.result=dict(candidate_edges=self.edges,public_order_population=len(self.ids),
            candidate_degree_histogram={str(int(d)):int(c) for d,c in zip(degree,counts)},
            orders_without_candidate=int((self.degrees==0).sum()),maximum_candidate_degree=int(self.degrees.max(initial=0)),
            old_at_new=dict(source='accepted_edge_weighted_old_public_price_at_replacement_prestate',
                positive=n,zero=self.zero,missing=self.missing,positive_p50=quantiles.get(.5),
                positive_p99=quantiles.get(.99),positive_max=max(self.hist) if self.hist else None,
                units='quote_tick',scale_estimated=False))
        return self.result

    def abort(self,exc):
        self.result=None
