"""在一次完整候选遍历中准备 BBO 线性响应核的输入。"""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
import numpy as np

try:
    from numba import njit
except ImportError:
    njit = None


def _linear_features(edge, event, bid_changed, bid, ask, ts, seq, own,
        buy, old_price, submit_seq, submit_ts, terminal_ts, terminal_seq, action_seq,
        action_ts, delta, theta_wall, theta_events):
    groups = np.empty(len(edge), dtype=np.int64)
    events = np.empty(len(edge), dtype=np.int64)
    chase = np.empty(len(edge), dtype=np.bool_)
    exponent = np.empty(len(edge), dtype=np.float64)
    count = 0
    for i in range(len(edge)):
        group, position = edge[i], event[i]
        if ((bid_changed[position] == buy[group]) == own
            and (old_price[group] < ask[position] if buy[group] else old_price[group] > bid[position])
            and submit_seq[group] < seq[position] and seq[position] < action_seq[group]
            and submit_ts[group] < ts[position] and ts[position] <= terminal_ts[group]
            and (not np.isfinite(terminal_seq[group]) or seq[position] <= terminal_seq[group])):
            groups[count], events[count] = group, position
            chase[count] = (1 if buy[group] else -1) * delta[position] > 0
            wall = (action_ts[group] - ts[position]) / 1e9
            gap = max(action_seq[group] - seq[position] - 1, 0)
            exponent[count] = -.5 * (wall / theta_wall) - .5 * (gap / theta_events)
            count += 1
    return groups[:count], events[:count], chase[:count], exponent[:count]


_linear_features = njit(cache=True, nogil=True, error_model="numpy")(_linear_features) if njit else _linear_features


def _window_tree(quotes,normalized):
    leaves=1
    while leaves*16<len(quotes):
        leaves*=2
    low=np.full(2*leaves,np.inf)
    high=np.full(2*leaves,-np.inf)
    minimum=np.full((normalized.shape[0],2*leaves),np.inf)
    for i in range(len(quotes)):
        node=leaves+i//16
        low[node]=min(low[node],quotes[i])
        high[node]=max(high[node],quotes[i])
        for variant in range(normalized.shape[0]):
            minimum[variant,node]=min(minimum[variant,node],normalized[variant,i])
    for node in range(leaves-1,0,-1):
        low[node]=min(low[2*node],low[2*node+1])
        high[node]=max(high[2*node],high[2*node+1])
        for variant in range(normalized.shape[0]):
            minimum[variant,node]=min(minimum[variant,2*node],minimum[variant,2*node+1])
    return low,high,minimum,leaves


def _reference_window_counts(starts,stops,prices,buy,quotes,low,high,leaves):
    counts=np.zeros(len(starts),dtype=np.int64)
    nodes=np.empty(64,dtype=np.int64)
    lefts=np.empty(64,dtype=np.int64)
    rights=np.empty(64,dtype=np.int64)
    for group in range(len(starts)):
        size=1
        nodes[0],lefts[0],rights[0]=1,0,leaves*16
        while size:
            size-=1
            node,left,right=nodes[size],lefts[size],rights[size]
            if right<=starts[group] or left>=stops[group]:
                continue
            if (prices[group]>=high[node] if buy else prices[group]<=low[node]):
                continue
            if left>=starts[group] and right<=stops[group] and (
                    prices[group]<low[node] if buy else prices[group]>high[node]):
                counts[group]+=right-left
            elif node>=leaves:
                for event in range(max(left,starts[group]),min(right,stops[group])):
                    if (prices[group]<quotes[event] if buy else prices[group]>quotes[event]):
                        counts[group]+=1
            else:
                middle=(left+right)//2
                nodes[size],lefts[size],rights[size]=2*node+1,middle,right
                nodes[size+1],lefts[size+1],rights[size+1]=2*node,left,middle
                size+=2
    return counts


_PRICE_WINDOW_INDEX = ContextVar('bbo_price_window_index', default=None)


@contextmanager
def native_price_window_execution(build_manifest):
    if build_manifest is None:
        yield
        return
    from .formal_pair_native import _load_library
    native = _load_library(str(Path(build_manifest).resolve(strict=True)))
    if 'bbo_price_window_source_sha256' not in native.identity:
        raise ValueError('pair build lacks the native BBO price window index')
    handles = {}
    token = _PRICE_WINDOW_INDEX.set((native.library, handles))
    try:
        yield
    finally:
        _PRICE_WINDOW_INDEX.reset(token)
        for handle in handles.values():
            if handle:
                native.library.pair_bbo_price_window_destroy(handle)


def _window_counts(starts,stops,prices,buy,quotes,low,high,leaves):
    execution = _PRICE_WINDOW_INDEX.get()
    if execution is not None and len(starts) >= 1024 and 0 < len(quotes) <= 65535:
        from .formal_pair_native import _array, _pointer
        library, handles = execution
        key = quotes.tobytes()
        if key not in handles and len(handles) < 8:
            axis = _array(quotes, np.float64)
            handles[key] = library.pair_bbo_price_window_create(_pointer(axis), len(axis))
        handle = handles.get(key)
        if handle:
            result = np.empty(len(starts), dtype=np.int64)
            arrays = (_array(starts, np.int64), _array(stops, np.int64, len(starts)),
                _array(prices, np.float64, len(starts)))
            if library.pair_bbo_price_window_query(handle, len(starts), *map(_pointer, arrays),
                    int(buy), _pointer(result)):
                raise ValueError('native BBO price window query inputs differ')
            return result
    return _reference_window_counts(starts,stops,prices,buy,quotes,low,high,leaves)


def _response_upper(x):
    # exp(0.0010006)>1/0.999；截断步数放宽界，余量覆盖界计算和归一化舍入。
    steps=int(min(x/.0010006,80_000.)) if np.isfinite(x) else 0
    return (.999**max(steps,0))*(1.+1e-12)


def _response_lower(x):
    # exp(0.0010004)<1/0.999；最终响应仍由原 NumPy 指数与乘法计算。
    if not np.isfinite(x) or x>80.:
        return 0.
    steps=int(np.ceil((max(x,0.)*(1.+1e-12)+1e-12)/.0010004))
    return (.999**steps)*(1.-1e-12)


def _append_window_run(groups,first,last,count,group,start,stop):
    if count==len(groups):
        size=max(16,2*len(groups))
        grown_groups=np.empty(size,dtype=np.int64)
        grown_first=np.empty(size,dtype=np.int64)
        grown_last=np.empty(size,dtype=np.int64)
        grown_groups[:count]=groups
        grown_first[:count]=first
        grown_last[:count]=last
        groups,first,last=grown_groups,grown_first,grown_last
    groups[count],first[count],last[count]=group,start,stop
    return groups,first,last,count+1


def _pruned_ranges(starts,stops,prices,buy,action_ts,action_seq,amplitudes,
        ts,seq,quotes,low,high,minimum,leaves,theta_wall,theta_events,normalized,strength):
    capacity=max(16,min(65536,int(np.sum((stops-starts+15)//16+2))))
    groups=np.empty(capacity,dtype=np.int64)
    first=np.empty(capacity,dtype=np.int64)
    last=np.empty(capacity,dtype=np.int64)
    nodes=np.empty(64,dtype=np.int64)
    lefts=np.empty(64,dtype=np.int64)
    rights=np.empty(64,dtype=np.int64)
    count=0
    for group in range(len(starts)):
        size=1
        nodes[0],lefts[0],rights[0]=1,0,leaves*16
        while size:
            size-=1
            node,left,right=nodes[size],lefts[size],rights[size]
            if right<=starts[group] or left>=stops[group]:
                continue
            if (prices[group]>=high[node] if buy else prices[group]<=low[node]):
                continue
            end=min(right,len(ts))-1
            wall=max(action_ts[group]-ts[end],0)/1e9
            gap=max(action_seq[group]-seq[end]-1,0)
            upper=_response_upper(.5*(wall/theta_wall)+.5*(gap/theta_events))
            discard=True
            for variant in range(amplitudes.shape[0]):
                if amplitudes[variant,group]>0. and amplitudes[variant,group]*upper>=minimum[variant,node]:
                    discard=False
                    break
            if discard:
                continue
            if node>=leaves:
                begin,end=max(left,starts[group]),min(right,stops[group])
                run=-1
                for event in range(begin,end):
                    keep=False
                    if (prices[group]<quotes[event] if buy else prices[group]>quotes[event]):
                        wall=(action_ts[group]-ts[event])/1e9
                        gap=max(action_seq[group]-seq[event]-1,0)
                        cost=.5*(wall/theta_wall)+.5*(gap/theta_events)
                        upper=_response_upper(cost)
                        for variant in range(amplitudes.shape[0]):
                            if amplitudes[variant,group]>0. and amplitudes[variant,group]*upper>=normalized[variant,event]:
                                keep=True
                                break
                        if keep:
                            lower=_response_lower(cost)
                            weighted=np.nextafter(strength[event]*lower,0.)
                            for variant in range(amplitudes.shape[0]):
                                value=np.nextafter(weighted*amplitudes[variant,group],0.)
                                value=np.nextafter(value/strength[event],0.)
                                normalized[variant,event]=max(normalized[variant,event],value)
                    if keep:
                        if run<0:
                            run=event
                    elif run>=0:
                        groups,first,last,count=_append_window_run(groups,first,last,count,group,run,event)
                        run=-1
                if run>=0:
                    groups,first,last,count=_append_window_run(groups,first,last,count,group,run,end)
                for variant in range(amplitudes.shape[0]):
                    value=np.inf
                    for event in range(left,min(right,len(ts))):
                        value=min(value,normalized[variant,event])
                    minimum[variant,node]=value
                    ancestor=node//2
                    while ancestor:
                        value=min(minimum[variant,2*ancestor],minimum[variant,2*ancestor+1])
                        if value==minimum[variant,ancestor]:
                            break
                        minimum[variant,ancestor]=value
                        ancestor//=2
            else:
                middle=(left+right)//2
                nodes[size],lefts[size],rights[size]=2*node+1,middle,right
                nodes[size+1],lefts[size+1],rights[size+1]=2*node,left,middle
                size+=2
    return groups[:count],first[:count],last[:count]


if njit:
    _window_tree=njit(cache=True,nogil=True)(_window_tree)
    _reference_window_counts=njit(cache=True,nogil=True)(_reference_window_counts)
    _response_upper=njit(cache=True,nogil=True)(_response_upper)
    _response_lower=njit(cache=True,nogil=True)(_response_lower)
    _append_window_run=njit(cache=True,nogil=True)(_append_window_run)
    _pruned_ranges=njit(cache=True,nogil=True)(_pruned_ranges)


@lru_cache(maxsize=1)
def prepare_bbo_response_kernel():
    if njit is None:
        return
    from numba import types
    integer = types.Array(types.int64, 1, "A", readonly=True)
    floating = types.Array(types.float64, 1, "A", readonly=True)
    boolean = types.Array(types.boolean, 1, "A", readonly=True)
    _linear_features.compile((integer, integer, boolean, floating, floating, integer, integer,
        types.boolean, boolean, floating, floating, integer, integer, floating, integer,
        integer, floating, types.float64, types.float64))
    _linear_features.disable_compile()
    matrix=types.Array(types.float64,2,'A',readonly=True)
    signatures=(
        (_window_tree,(floating,matrix)),
        (_reference_window_counts,(integer,integer,floating,types.boolean,floating,floating,floating,types.int64)),
        (_pruned_ranges,(integer,integer,floating,types.boolean,integer,integer,matrix,
            integer,integer,floating,floating,floating,types.Array(types.float64,2,'A'),types.int64,
            types.float64,types.float64,types.Array(types.float64,2,'A'),floating)),
    )
    for kernel,signature in signatures:
        kernel.compile(signature)
        kernel.disable_compile()
