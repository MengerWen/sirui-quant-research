"""Exact six-distance observations; no kernel parameter estimator is invoked."""
from functools import lru_cache
from types import SimpleNamespace
import math
import numpy as np
import pandas as pd
# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import OLD, ROOT, TABLES, sha
from algobench.cancel_phase_panel import WINDOW
from algobench.event_windows import canonicalize_event_block
from algobench.formal_artifact_graph import Artifact
from algobench.formal_engine import build_shared_artifacts,NoEvidenceOrders
from algobench.event_prestate import PAIR_CANDIDATE_PRESTATE_COLUMNS,PAIR_CANDIDATE_PRESTATE_LEGS
from algobench.sse_order_flow import profiled_sequence
from algobench.sse_clock import load_clock_profiles
from snapshot.events import build_event_stream
from run_open5m_kernel_calibration_szse_history import (_StreamingCalibrationSummarySink,_view_numpy,
    PAIR_EXECUTION,CALIBRATION_SUMMARY_STREAM_COLUMNS,_empty_stock_day_summary)
from calibrate_kernel_scales import _FIXED_SCALE_SOURCE_CONTRACT

OBSERVATION=SimpleNamespace(scale_names=tuple(_FIXED_SCALE_SOURCE_CONTRACT),scale_contract=_FIXED_SCALE_SOURCE_CONTRACT,
                            quantity_gate_fraction=.1)


@lru_cache(maxsize=2)
def v2_profiles(day):
    path=OLD/f'sse-diagnostic-final-{day}/v2-descriptive-clock.json'
    if day=='2026-06-30':
        path=ROOT/'reports/2026-10/2026-10-10-sse-v2-clock-contract-evidence/clock.json'
        if sha(path)!='dd754f532fba25e7474c783479c75b7ac12c08a5b71700ab5c8ae79ebbcd6f75':
            raise ValueError('retained v2 control identity differs')
    if not path.exists():raise ValueError('retained v2 control unavailable')
    return load_clock_profiles(path,day=day)


def endpoint_maps(day,raw,index):
    f=pd.concat([raw[t][['seq','data_time']] for t in TABLES],ignore_index=True).sort_values('seq',kind='stable')
    seq=f.seq.to_numpy(np.int64);birth=np.isin(seq,index.births);offset=np.cumsum(birth)
    q=index.map_sequence(seq);native=seq+offset
    v2=profiled_sequence(seq,pd.to_datetime(f.data_time),v2_profiles(day)[index.channel_no])+offset
    keep=~np.isin(seq,index.residuals)
    keys=np.r_[q[keep],q[birth]-1];native=np.r_[native[keep],native[birth]-1];v2=np.r_[v2[keep],v2[birth]-1]
    order=np.argsort(keys);keys=keys[order]
    if np.any(np.diff(keys)<=0):raise ValueError('nonunique corrected endpoint map')
    return keys,{'native':native[order],'v2':v2[order]}


class ObservationSink(_StreamingCalibrationSummarySink):
    def __init__(self,day,code,maps):
        super().__init__('.',run_id='sse-stage1-observation',date=day,code=code,config=OBSERVATION)
        self.maps=maps;self.controls={k:{} for k in ('native','v2')};self.control_counts={k:dict(positive=0,zero=0,missing=0) for k in self.controls}
    def consume_view(self,view):
        super().consume_view(view)
        if self.maps is None:return
        keys,controls=self.maps
        a=_view_numpy(view,'cancel_seq').astype(np.int64);b=_view_numpy(view,'replacement_submit_seq').astype(np.int64)
        ia=np.searchsorted(keys,a);ib=np.searchsorted(keys,b)
        if np.any(ia>=len(keys)) or np.any(ib>=len(keys)) or not np.array_equal(keys[ia],a) or not np.array_equal(keys[ib],b):
            raise ValueError('candidate endpoint absent from control map')
        for name,values in controls.items():
            distance=np.maximum(abs(values[ia]-values[ib])-1,0)
            positive=distance[distance>0];self.control_counts[name]['positive']+=len(positive)
            self.control_counts[name]['zero']+=int((distance==0).sum())
            unique,counts=np.unique(positive,return_counts=True)
            h=self.controls[name]
            for v,n in zip(unique,counts):h[int(v)]=h.get(int(v),0)+int(n)
    def control_summary(self):
        result={}
        for name,h in self.controls.items():
            n=self.control_counts[name]['positive'];median=math.nan
            if n:
                vals=np.array(sorted(h));cum=np.cumsum([h[v] for v in vals]);median=float((vals[np.searchsorted(cum,(n-1)//2+1)]+vals[np.searchsorted(cum,n//2+1)])/2)
            result['theta_events_'+name+'__median']=median
            result.update({'theta_events_'+name+'__'+k+'_count':v for k,v in self.control_counts[name].items()})
        return result


def observe_stock(day,code,frames,raw=None,index=None):
    events=canonicalize_event_block(build_event_stream(*(frames[t] for t in TABLES)),window_spec=WINDOW)
    sink=ObservationSink(day,code,None if raw is None else endpoint_maps(day,raw,index))
    try:
        return _observe_events(events,sink,raw)
    except NoEvidenceOrders:
        result=_empty_stock_day_summary(day,code,OBSERVATION)
        result['observation_status']='no_evidence_orders'
        if raw is not None:result.update(sink.control_summary())
        return result


def _observe_events(events,sink,raw):
    artifacts=build_shared_artifacts(events,pair_candidate_window_seconds=3.11,pair_candidate_window_events=None,
        quantity_gate_fraction=.1,limit_price_gate_ticks=None,pair_candidate_sinks=(sink,),pair_execution_plan=PAIR_EXECUTION,
        pair_scoring_mode='stream',required_artifacts={Artifact.PAIRS},window_spec=WINDOW,
        retain_market_impacts_dataframe=False,compute_pair_logical_fingerprint=False,collect_pair_replacement_order_ids=False,
        full_pair_enumeration_audit=False,event_prestate_projected_columns=PAIR_CANDIDATE_PRESTATE_COLUMNS,
        event_prestate_emitted_legs=PAIR_CANDIDATE_PRESTATE_LEGS,build_pair_stock_context_on_return=False,
        pair_lifecycle_projection=True,pair_direct_preparation=True,pair_candidate_projected_columns=CALIBRATION_SUMMARY_STREAM_COLUMNS)
    if sink.result is None:raise RuntimeError('six-distance observation sink did not complete')
    result=dict(sink.result.summary,observation_fingerprint=sink.result.logical_fingerprint,
                observation_phase_seconds=dict(artifacts.phase_seconds))
    if raw is not None:result.update(sink.control_summary())
    return result
