"""公开输入表示差异的单项扰动；不改科学时间和序号。"""
import numpy as np
import pandas as pd

from algobench.event_prestate import _PostStateFrame
from algobench.formal_factor_input import FactorInput


COLUMN_CANDIDATES = ('received_ts','vendor_aggressor_side_raw','event_pos')
ATTR_CANDIDATES = ('szse_replay_version','szse_replay_fix_a','szse_replay_fix_c',
    'replay_options','order_event_semantics','original_submissions_established',
    'legal_unrested_trade_legs')
CANDIDATES = COLUMN_CANDIDATES + tuple('attrs.'+k for k in ATTR_CANDIDATES)


def _different(value):
    if isinstance(value,dict):
        return {k:_different(v) for k,v in value.items()}
    if isinstance(value,bool):
        return not value
    if isinstance(value,(int,float,np.number)):
        return int(value)+97
    return 'provenance-perturbed'


def perturb(value, candidate, *, seed):
    """每次仅改一个候选，event_pos 的同一消息在四张表中一致改号。"""
    if candidate not in CANDIDATES:
        raise ValueError('unknown whitelist candidate')
    rng=np.random.default_rng(seed)
    frames=[f.copy() for f in (value.events,value.lifecycle,value.event_prestate)]
    post=value.event_prestate.attrs['szse_post_state_frame'].frame.copy()
    all_frames=[*frames,post]
    if candidate.startswith('attrs.'):
        name=candidate[6:]
        changed=False
        for frame in all_frames:
            frame.attrs=dict(frame.attrs)
            if name in frame.attrs:
                frame.attrs[name]=_different(frame.attrs[name])
                changed=True
        if not changed:
            # 来源可仅在另一条路径出现；缺键与显式取值也必须实际扰动。
            frames[2].attrs[name]=_different(None)
    elif candidate=='event_pos':
        positions=sorted(set().union(*(set(f.event_pos) for f in all_frames if 'event_pos' in f)))
        mapping=dict(zip(positions,np.cumsum(rng.integers(2,20,size=len(positions))).astype(np.int64)))
        for frame in all_frames:
            if 'event_pos' in frame:
                frame['event_pos']=frame.event_pos.map(mapping).astype(frame.event_pos.dtype)
    else:
        for frame in all_frames:
            if candidate not in frame:
                continue
            if candidate=='received_ts':
                frame[candidate]=pd.to_datetime(frame[candidate])+pd.to_timedelta(
                    rng.integers(-37,38,size=len(frame)),unit='ms')
            else:
                frame[candidate]='vendor-perturbed'
    frames[2].attrs['szse_post_state_frame']=_PostStateFrame(post)
    return FactorInput(*frames,value.options)
