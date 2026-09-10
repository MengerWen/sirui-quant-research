"""股票内订单块重采样；输入和测量均截至 09:35。"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import numpy as np

from .cancel_phase_factors import cancel_phase_kernel, compute_cancel_phase_bank
from .cancel_phase_registry import expand_cancel_phase_specs, cancel_phase_columns

DIRECTIONS = ('total', 'buy', 'sell')
ANCHORS_MS = tuple(range(1000, 10000, 500))
HALFWIDTHS_MS = (20, 50)
STRATA_MS = ((0, 145000), (145000, 290000), (290000, 300000))
FACTOR_SPECS=expand_cancel_phase_specs()


def ratio(a, b):
    a, b = np.broadcast_arrays(np.asarray(a, float), np.asarray(b, float))
    return np.divide(a, b, out=np.full(a.shape, np.nan), where=b > 0)


@dataclass(frozen=True)
class Orders:
    """有效订单包含无撤单订单；event_order 指向完整订单数组。"""
    submit_ms: np.ndarray
    side: np.ndarray
    lag_ms: np.ndarray
    event_order: np.ndarray

    def __post_init__(self):
        submit, side, lag, order = map(np.asarray, (self.submit_ms, self.side, self.lag_ms, self.event_order))
        if any(a.ndim != 1 for a in (submit, side, lag, order)) or len(submit) != len(side) or len(lag) != len(order):
            raise ValueError('unaligned order/event arrays')
        if any(not np.issubdtype(a.dtype, np.integer) for a in (submit, side, lag, order)):
            raise ValueError('order/event arrays must use integer coordinates')
        if np.any((submit < 0) | (submit >= 300000)) or np.any(~np.isin(side, [0, 1])):
            raise ValueError('invalid submit time or original side')
        if np.any((order < 0) | (order >= len(submit))) or np.any((lag < 1000) | (lag >= 10000) | (lag % 10 != 0)):
            raise ValueError('invalid age or order identity')
        if len(order) and np.any(submit[order] + lag >= 300000):
            raise ValueError('cancellation must precede cutoff')


@lru_cache(maxsize=3)
def block_layout(block_seconds):
    if block_seconds not in (5, 10, 20):
        raise ValueError('block length must be 5, 10 or 20 seconds')
    rows = []
    for layer, (lo, hi) in enumerate(STRATA_MS):
        for start in range(lo, hi, block_seconds * 1000):
            end = min(start + block_seconds * 1000, hi)
            rows.append((start, end, layer, end - start))
    result=np.asarray(rows, dtype=np.int64);result.setflags(write=False)
    return result


@lru_cache(maxsize=3)
def sampling_strata(block_seconds):
    layout=block_layout(block_seconds);groups=[]
    for layer,width in np.unique(layout[:,2:4],axis=0):
        indices=np.flatnonzero((layout[:,2]==layer)&(layout[:,3]==width))
        probability=np.full(len(indices),1/len(indices))
        indices.setflags(write=False);probability.setflags(write=False)
        groups.append((indices,probability))
    return tuple(groups)


def draw_weights(code, block_seconds, *, repeats=128, seed=20260909):
    """共同抽样买卖两侧；短块单列，固定观察期限。"""
    layout = block_layout(block_seconds)
    salt = int.from_bytes(hashlib.sha256(str(code).encode()).digest()[:8], 'little')
    rng = np.random.default_rng(np.random.SeedSequence([seed, salt, block_seconds]))
    weights = np.zeros((repeats, len(layout)), dtype=np.int64)
    singleton = []
    for indices,probability in sampling_strata(block_seconds):
        if len(indices) == 1:
            singleton.extend(indices.tolist())
        weights[:, indices] = rng.multinomial(len(indices), probability, size=repeats)
    return weights, singleton


def prepare_order_statistics(orders):
    eo=orders.event_order
    unique,event_count=np.unique(eo,return_counts=True)
    multiple=unique[event_count>1]
    lookup=np.full(len(orders.submit_ms),-1,np.int64);lookup[multiple]=np.arange(len(multiple))
    keep=lookup[eo]>=0
    powers={}
    for period in (500,1000):
        bins=period//10
        oh=np.bincount(lookup[eo[keep]]*bins+(orders.lag_ms[keep]//10)%bins,
                       minlength=len(multiple)*bins).reshape(len(multiple),bins)
        powers[period]=abs(np.fft.rfft(oh,axis=-1)[:,1:])**2
    return unique,event_count,multiple,powers


def compact_blocks(orders,block_seconds,prepared=None):
    layout=block_layout(block_seconds);width=block_seconds*1000
    layer=np.where(orders.submit_ms<145000,0,np.where(orders.submit_ms<290000,1,2))
    starts=np.array([0,145000,290000]);layer_blocks=(145000+width-1)//width
    block=layer*layer_blocks+(orders.submit_ms-starts[layer])//width
    linear=orders.side*len(layout)+block;eo=orders.event_order
    count=np.bincount(linear,minlength=2*len(layout)).reshape(2,len(layout))
    hist=np.bincount(linear[eo]*900+orders.lag_ms//10-100,
                     minlength=2*len(layout)*900).reshape(2,len(layout),900)
    unique,event_count,multiple,powers=prepare_order_statistics(orders) if prepared is None else prepared
    cancelled_orders=np.bincount(linear[unique],minlength=2*len(layout)).reshape(2,len(layout))
    self_count=np.zeros_like(count);np.add.at(self_count,(orders.side[unique],block[unique]),event_count**2)
    singles=unique[event_count==1]
    single_count=np.bincount(linear[singles],minlength=2*len(layout)).reshape(2,len(layout))
    self_power={}
    for period in (500,1000):
        power=np.broadcast_to(single_count[...,None],(2,len(layout),period//20)).astype(float).copy()
        if len(multiple):np.add.at(power,(orders.side[multiple],block[multiple]),powers[period])
        self_power[period]=power
    return dict(layout=layout,count=count,hist=hist,self_count=self_count,self_power=self_power,cancelled_orders=cancelled_orders)


@lru_cache(maxsize=2)
def kernel_terms(period):
    kernel=cancel_phase_kernel(period);terms=[]
    for name,weight,normalizer in (('heat_20ms',kernel.heat20,kernel.g20),
                                  ('heat_50ms',kernel.heat50,kernel.g50),
                                  ('sharp_20_50ms',kernel.sharp,kernel.gsharp)):
        kw=kernel.multiplicity*weight;kw.setflags(write=False)
        terms.append((name,weight,normalizer,kw))
    return tuple(terms)


def bank_from_histograms(hist, total_orders, order_square, order_power,*,event_count=None):
    """批量复用原 24 列公式；每个副本的订单自配对修正只累计一次。"""
    hist = np.atleast_2d(hist)
    n = hist.sum(axis=-1) if event_count is None else event_count
    padded = np.pad(hist, ((0, 0), (100, 0)))
    values = {}
    for period in (500, 1000):
        kernel = cancel_phase_kernel(period)
        cp = padded.reshape(len(hist), -1, kernel.bins)
        cs = np.fft.rfft(cp, axis=-1)[..., 1:]
        pooled = cs.sum(axis=1)
        pp = abs(pooled) ** 2
        cycle_power = (abs(cs) ** 2).sum(axis=1)
        cycle_count = cp.sum(axis=-1)
        a, b = cp[:, ::2].sum(axis=1), cp[:, 1::2].sum(axis=1)
        pa, pb = ratio(a, a.sum(axis=-1)[:, None]), ratio(b, b.sum(axis=-1)[:, None])
        spa, spb = np.fft.rfft(pa, axis=-1), np.fft.rfft(pb, axis=-1)
        event_power=pp-n[:,None];other_power=pp-order_power[period];between_power=pp-cycle_power
        between_count=n*n-(cycle_count**2).sum(axis=-1)
        for name,weight,normalizer,kw in kernel_terms(period):
            numerator = event_power @ kw
            cross = other_power @ kw
            event = ratio(numerator, n * (n - 1) * normalizer)
            other = ratio(cross, (n * n - order_square) * normalizer)
            if name.startswith('sharp'):
                values[('cph06', period, name)] = event
                values[('cph07', period, name)] = other
                continue
            values[('cph01', period, name)] = event
            values[('cph02', period, name)] = ratio(between_power @ kw,between_count * normalizer)
            attention = ratio(numerator, np.asarray(total_orders) ** 2 * normalizer)
            attention[n < 2] = np.nan
            values[('cph04', period, name)] = attention
            values[('cph05', period, name)] = other
            def smooth(source):
                spectrum = source.copy()
                spectrum[:, 1:] *= weight
                return np.fft.irfft(spectrum, n=kernel.bins, axis=-1) - 1 / kernel.bins
            ra, rb = smooth(spa), smooth(spb)
            values[('cph03', period, name)] = .25 * (np.sum(np.sign(ra) * rb, axis=1) + np.sum(np.sign(rb) * ra, axis=1))
    result = np.column_stack([values[(s.family_id[:5], s.period_ms, s.kernel)] for s in FACTOR_SPECS])
    result[n == 0] = np.nan
    return result


@lru_cache(maxsize=1)
def anchor_geometry():
    positions = np.arange(1000, 10000, 10)
    center, background, metadata = [], [], []
    for anchor in ANCHORS_MS:
        for half in HALFWIDTHS_MS:
            cm = (positions >= anchor - half) & (positions < anchor + half)
            bm = ((positions >= anchor - 100) & (positions < anchor - 50)) | ((positions >= anchor + 50) & (positions < anchor + 100))
            center.append(cm.astype(float)); background.append(bm.astype(float))
            metadata.append(dict(anchor_ms=anchor, halfwidth_ms=half,
                kind='integer' if anchor % 1000 == 0 else 'half_integer', boundary=anchor == 1000,
                center_width_ms=int(cm.sum() * 10), background_width_ms=int(bm.sum() * 10)))
    return np.asarray(center), np.asarray(background), metadata


@lru_cache(maxsize=1)
def anchor_widths():
    metadata=anchor_geometry()[2]
    return np.asarray([m['center_width_ms'] for m in metadata]),np.asarray([m['background_width_ms'] for m in metadata])


@lru_cache(maxsize=1)
def anchor_indices():
    anchors=np.repeat(np.asarray(ANCHORS_MS),2)
    half=np.tile(HALFWIDTHS_MS,len(ANCHORS_MS))
    return tuple(np.clip((value-1000)//10,0,900) for value in
                 (anchors-half,anchors+half,anchors-100,anchors-50,anchors+50,anchors+100))


def anchor_counts(hist):
    hist = np.atleast_2d(hist)
    prefix=np.empty((len(hist),hist.shape[1]+1),dtype=hist.dtype)
    prefix[:,0]=0;np.cumsum(hist,axis=1,out=prefix[:,1:])
    lo,hi,l0,l1,r0,r1=anchor_indices()
    return (prefix[:,hi]-prefix[:,lo]).astype(float), ((prefix[:,l1]-prefix[:,l0])+(prefix[:,r1]-prefix[:,r0])).astype(float)


def anchor_statistics(hist,*,counts=None,event_count=None):
    hist=np.atleast_2d(hist);c,b=anchor_counts(hist) if counts is None else counts;metadata=anchor_geometry()[2]
    n=hist.sum(axis=1) if event_count is None else event_count
    wc,wb=anchor_widths()
    excess = c - b * wc / wb
    height=1000*(c/wc-b/wb)
    height[n==0]=np.nan
    return dict(center_count=c, background_count=b, excess_count=excess,
                excess_area=ratio(excess, n[:, None]),
                local_height=height), metadata


def shape_statistics(hist):
    """邻域原始直方图的唯一峰与半高宽；固定中心测量另外保存。"""
    hist = np.asarray(hist)
    result = []
    for anchor in ANCHORS_MS:
        lo, hi = max(0, (anchor - 100) // 10 - 100), min(900, (anchor + 100) // 10 - 100)
        local = hist[lo:hi]
        peak = np.flatnonzero(local == local.max())
        status, width, position = 'insufficient_support', np.nan, np.nan
        if local.sum() >= 3 and len(peak) == 1:
            p = int(peak[0]); position = (lo + p + 100) * 10
            background = (float(local[0]) + float(local[-1])) / 2
            if local[p] > background:
                threshold = background + (local[p] - background) / 2
                left = p
                while left > 0 and local[left - 1] >= threshold: left -= 1
                right = p
                while right + 1 < len(local) and local[right + 1] >= threshold: right += 1
                status = 'partially_observed' if left == 0 or right == len(local) - 1 else 'estimated'
                if status == 'estimated': width = (right - left + 1) * 10
            else: status = 'no_positive_peak'
        elif local.sum() >= 3: status = 'nonunique_peak'
        result.append(dict(anchor_ms=anchor, peak_position_ms=position,
                           peak_offset_ms=position-anchor, peak_width_ms=width, shape_status=status))
    return result


@lru_cache(maxsize=1)
def descriptor_names():
    names = list(cancel_phase_columns())
    names += [f'anchor_{a}_half_{h}_area' for a in ANCHORS_MS for h in HALFWIDTHS_MS]
    names += [f'anchor_{a}_half_{h}_height' for a in ANCHORS_MS for h in HALFWIDTHS_MS]
    names += ['age_1_3_share', 'age_3_6_share', 'age_6_10_share', 'cancel_relative_intensity']
    names += [f'{period}_{kind}_area' for kind in ('integer','half_integer') for period in ('early','late','change')]
    return tuple(names)


def descriptors(hist, norders, squares, powers,*,counts=None):
    n=hist.sum(axis=-1) if counts is None else counts[:,-1]
    factors = bank_from_histograms(hist, norders, squares, powers,event_count=n)
    peaks, _ = anchor_statistics(hist,counts=None if counts is None else (counts[:,:36],counts[:,36:72]),event_count=n)
    age_counts=np.column_stack([hist[:,a:b].sum(axis=-1) for a,b in ((0,200),(200,500),(500,900))]) if counts is None else counts[:,72:75]
    age = ratio(age_counts,n[:,None])
    return np.column_stack((factors, peaks['excess_area'], peaks['local_height'], age, ratio(n, norders),np.full((len(hist),6),np.nan)))


def time_descriptors(block_hist, layout, weights,counts=None):
    results=[]
    center_count,background_count=anchor_counts(block_hist) if counts is None else counts
    meta=anchor_geometry()[2]
    totals=block_hist.sum(axis=1)
    wc,wb=anchor_widths()
    areas=[]
    for layer in (0,1):
        mask=layout[:,2]==layer
        center=weights[:,mask]@center_count[mask]
        background=weights[:,mask]@background_count[mask]
        areas.append(ratio(center-background*wc/wb,(weights[:,mask]@totals[mask])[:,None]))
    for kind in ('integer','half_integer'):
        selected=[i for i,m in enumerate(meta) if m['kind']==kind and not m['boundary']]
        levels=[a[:,selected].mean(axis=1) for a in areas]
        results.extend((levels[0],levels[1],levels[1]-levels[0]))
    return np.column_stack(results)


def measure_orders(orders, *, code, repeats=128, seed=20260909,include_time_descriptors=False):
    blocks, samples, point, histograms, time_comparison, support = {}, {}, {}, {}, {}, {}
    batches=[];order_statistics=prepare_order_statistics(orders)
    def append_batch(key,h,n,sq,power,counts):
        batches.append((key,np.atleast_2d(h),np.atleast_1d(n),np.atleast_1d(sq),
                        {p:np.atleast_2d(v) for p,v in power.items()},np.atleast_2d(counts)))
    for seconds in (5, 10, 20):
        block = compact_blocks(orders, seconds,order_statistics)
        weights, singleton = draw_weights(code, seconds, repeats=repeats, seed=seed)
        # IEEE float64 对该范围内的非负整数加权计数精确，矩阵运算可使用 BLAS。
        if len(orders.event_order)*len(weights[0])>=2**26 or len(orders.submit_ms)*len(weights[0])>=2**26:
            raise ValueError('weighted count exceeds exact numeric representation')
        weights=weights.astype(np.float64)
        blocks[seconds] = block
        for direction in DIRECTIONS:
            selected = [0, 1] if direction == 'total' else [0 if direction == 'buy' else 1]
            h = block['hist'][selected].sum(axis=0)
            count = block['count'][selected].sum(axis=0)
            square = block['self_count'][selected].sum(axis=0)
            power = {p: v[selected].sum(axis=0) for p, v in block['self_power'].items()}
            time_counts=anchor_counts(h)
            block_counts=np.column_stack((*time_counts,*[h[:,a:b].sum(axis=1) for a,b in ((0,200),(200,500),(500,900))],h.sum(axis=1)))
            boot_h = weights @ h.astype(np.float64)
            append_batch(('samples',seconds,direction),boot_h,weights@count,weights@square,
                         {p:weights@v for p,v in power.items()},weights@block_counts)
            samples[(seconds,direction)]=time_descriptors(h,block['layout'],weights,time_counts)
            variable = np.ones(len(count), dtype=bool); variable[singleton] = False
            support[(seconds, direction)] = dict(active_blocks=int(np.count_nonzero(count)),
                cancel_blocks=int(np.count_nonzero(h.sum(axis=1))), singleton_blocks=singleton,
                estimable=bool(np.count_nonzero(count[variable]) >= 2),
                interpretation='conditional_block_uncertainty; singleton strata fixed; cross-stock clock shocks not covered')
            if seconds != 10: continue
            total = h.sum(axis=0)
            # 点估计保持单行归约，保证极近值的并列名次与正式基线一致。
            point[direction]=descriptors(total[None,:],np.array([count.sum()]),np.array([square.sum()]),
                {p:v.sum(axis=0)[None,:] for p,v in power.items()})[0]
            point[direction][-6:]=time_descriptors(h,block['layout'],np.ones((1,len(count)),dtype=np.int64),time_counts)[0]
            histograms[direction] = total
            for layer, name in ((0, 'early'), (1, 'late'), (2, 'last10s')):
                mask = block['layout'][:, 2] == layer
                th = h[mask].sum(axis=0)
                time_comparison[(direction,name)]=dict(histogram=th,eligible_orders=int(count[mask].sum()),cancel_events=int(th.sum()))
                if include_time_descriptors:
                    append_batch(('time',direction,name),th,count[mask].sum(),square[mask].sum(),
                                 {p:v[mask].sum(axis=0) for p,v in power.items()},block_counts[mask].sum(axis=0))
    # 小批量控制并发 worker 的活跃数组规模；样本顺序保持不变。
    values=np.concatenate([descriptors(np.concatenate([b[1] for b in part]),np.concatenate([b[2] for b in part]),
        np.concatenate([b[3] for b in part]),{p:np.concatenate([b[4][p] for b in part]) for p in (500,1000)},counts=np.concatenate([b[5] for b in part]))
        for start in range(0,len(batches),3) for part in (batches[start:start+3],)])
    offset=0
    for key,h,_,_,_,_ in batches:
        v=values[offset:offset+len(h)].copy();offset+=len(h)
        if key[0]=='samples':
            v[:,-6:]=samples[key[1:]];samples[key[1:]]=v
        else:time_comparison[key[1:]]['descriptors']=v[0]
    return dict(blocks=blocks, samples=samples, point=point, histograms=histograms,
                time_comparison=time_comparison, support=support)


def explicit_sample_bank(orders, block_seconds, weights, direction):
    """慢参考：复制完整订单，为每个副本分配独立编号。"""
    layout = block_layout(block_seconds)
    block = np.searchsorted(layout[:, 0], orders.submit_ms, side='right') - 1
    lags, identities, count = [], [], 0
    events_by_order={}
    for order,lag in zip(orders.event_order,orders.lag_ms): events_by_order.setdefault(int(order),[]).append(int(lag))
    for b, copies in enumerate(weights):
        for _ in range(int(copies)):
            for order in np.flatnonzero(block == b):
                if direction != 'total' and orders.side[order] != (0 if direction == 'buy' else 1): continue
                chosen = events_by_order.get(int(order),[])
                lags.extend(chosen); identities.extend([count] * len(chosen)); count += 1
    _, dense = np.unique(identities, return_inverse=True)
    return compute_cancel_phase_bank(lag_ns=np.asarray(lags, dtype=np.int64)*1_000_000,
        order_index=dense.astype(np.int64), all_order_count=count)


def orders_from_lifecycle(lifecycle, events, *, day):
    """沿用正式资格合同，只做一次复合订单键匹配。"""
    import pandas as pd
    start = pd.Timestamp(day + ' 09:30:00').value
    submit = pd.to_datetime(lifecycle.submit_ts).astype('datetime64[ns]').to_numpy().astype(np.int64)
    anomaly = np.fromiter((bool(v) for v in lifecycle.anomaly_reasons), bool, count=len(lifecycle))
    observable = lifecycle.observable_for_lifecycle.to_numpy(bool)
    clean = lifecycle.conservation_ok.to_numpy(bool) & lifecycle.ref_complete.to_numpy(bool) & ~anomaly
    if np.any(observable & ~clean): raise ValueError('inconsistent lifecycle observability')
    valid = lifecycle.count_eligible_pre.to_numpy(bool) & observable & clean & (submit >= start) & (submit < start + 300_000_000_000)
    keys = pd.MultiIndex.from_frame(lifecycle[['channel_no', 'order_id']])
    if keys.has_duplicates: raise ValueError('duplicate lifecycle keys')
    selected = lifecycle.loc[valid]
    if not selected.side.isin(['B', 'S']).all(): raise ValueError('unknown original order side')
    valid_keys = keys[valid]
    ts = pd.to_datetime(events.ts).astype('datetime64[ns]').to_numpy().astype(np.int64)
    cancel = events.loc[events.etype.eq('cancel').to_numpy() & (ts >= start) & (ts < start + 300_000_000_000)]
    pos = valid_keys.get_indexer(pd.MultiIndex.from_frame(cancel[['channel_no', 'order_id']]))
    found = pos >= 0
    pos = pos[found]
    cancel_ns = pd.to_datetime(cancel.loc[found, 'ts']).astype('datetime64[ns]').to_numpy().astype(np.int64)
    lag = cancel_ns - submit[valid][pos]
    if np.any(lag < 0) or np.any(lag % 10_000_000): raise ValueError('invalid lifecycle lag or 10ms grid')
    keep = (lag >= 1_000_000_000) & (lag < 10_000_000_000)
    return Orders(((submit[valid] - start) // 1_000_000).astype(np.int64),
        selected.side.eq('S').to_numpy(np.int64), (lag[keep] // 1_000_000).astype(np.int64), pos[keep].astype(np.int64))


def clean_order_arrays(canonical,*,day,order_index=None):
    """与正式干净整数账本相同的证明；无法证明时交回通用生命周期。"""
    import pandas as pd
    a=canonical.event_arrays
    if a is None or not len(a.kind) or any(c.startswith('vendor_') for c in canonical.frame):return None
    if np.any(a.seq[1:]<=a.seq[:-1]) and len(np.unique(a.seq))!=len(a.seq):raise ValueError('duplicate source sequence')
    if order_index is None:
        from .cancel_phase_prescreen_inputs import prepare_order_index
        order_index=prepare_order_index(canonical)
    if order_index is None:return None
    pos=order_index.positions;ids=a.order_id[pos]
    if np.any(a.qty<=0) or a.qty.max()>np.iinfo(np.int64).max//(2*len(a.kind)):return None
    trade=np.flatnonzero(a.kind==1);cancel=np.flatnonzero(a.kind==2)
    child=np.concatenate((trade,trade,cancel))
    ordered=order_index.ordered;keys=order_index.keys
    found=np.concatenate((order_index.bid_slot[trade],order_index.ask_slot[trade],order_index.order_slot[cancel]))
    if np.any(found<0):return None
    owner=ordered[found]
    if np.any(a.seq[pos[owner]]>=a.seq[child]):return None
    totals=np.zeros(len(ids),np.int64);np.add.at(totals,owner,a.qty[child])
    if np.any(totals>a.qty[pos]):return None
    target=np.asarray(list(set(ids[a.evidence[pos]].tolist())),np.int64)
    chosen=ordered[np.searchsorted(keys,target)]
    inverse=np.full(len(ids),-1,np.int64);inverse[chosen]=np.arange(len(chosen))
    co=owner[-len(cancel):] if len(cancel) else np.empty(0,np.int64)
    event_order=inverse[co];start=pd.Timestamp(day+' 09:30:00').value
    observed=(event_order>=0)&a.evidence[cancel]
    event_order=event_order[observed];lag=a.ts_ns[cancel[observed]]-a.ts_ns[pos[chosen[event_order]]]
    if np.any(lag<0) or np.any(lag%10_000_000):raise ValueError('invalid lifecycle lag or 10ms grid')
    keep=(lag>=1_000_000_000)&(lag<10_000_000_000)
    return Orders(((a.ts_ns[pos[chosen]]-start)//1_000_000).astype(np.int64),
                  (a.side[pos[chosen]]==-1).astype(np.int64),(lag[keep]//1_000_000).astype(np.int64),event_order[keep])
