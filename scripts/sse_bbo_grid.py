"""按冻结时间窗口直接寻址完整BBO图，保留原权重和全部获胜字段。"""
from __future__ import annotations

from contextlib import nullcontext
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Lock, local
import numpy as np
import pandas as pd

from algobench import formal_bbo_matching as original
from algobench.formal_pair_native import pair_native_execution


@dataclass(frozen=True)
class _EventDispatch:
    grid: object
    starts: np.ndarray
    stops: np.ndarray
    events: np.ndarray
    total: int
    offsets: np.ndarray
    order: np.ndarray
    owners: np.ndarray
    cuts: np.ndarray
    workers: int


def _consume_event_jobs(jobs):
    return sum(calculate(bounds) for calculate,bounds in jobs)


def retained_range_bytes(arrays):
    roots={}
    for array in arrays:
        root=array
        while isinstance(root.base,np.ndarray):root=root.base
        roots[id(root)]=root.nbytes
    return sum(roots.values())


def _put(scores, times, sequences, cancels, ordinals, offsets, starts, stops,
         event_codes, replacement, time_codes, sequence_codes, cancel_codes, values, source):
    added = 0
    for i in range(len(values)):
        r, e = replacement[i], event_codes[i]
        if r < 0 or e < starts[r] or e >= stops[r]:
            raise ValueError('BBO edge is outside the admitted complete time grid')
        cell = offsets[r] + e - starts[r]
        before = scores[cell]
        if values[i] < before or (values[i] == before and
                (time_codes[i], sequence_codes[i], cancel_codes[i]) >=
                (times[cell], sequences[cell], cancels[cell])):
            continue
        if before == 0.:
            added += 1
        scores[cell] = values[i]
        times[cell], sequences[cell], cancels[cell] = time_codes[i], sequence_codes[i], cancel_codes[i]
        ordinals[cell] = source[i]
    return added


if original.njit is not None:
    _put = original.njit(cache=True, nogil=True)(_put)


def _flush_grid(scores,times,sequences,cancels,ordinals,offsets,starts,stops,event,side,
        order_ts,order_seq,encoded,local,local_scores,source_ordinals,touched,used,present,
        buy,new_ts,new_seq):
    added=0
    for i in range(used):
        row=touched[i];source=local[row]
        replacement,time,sequence,cancel=encoded[0][source],encoded[1][source],encoded[2][source],encoded[3][source]
        if min(replacement,time,sequence,cancel)<0 or (0 if buy[source] else 1)!=side:
            raise ValueError('BBO获胜字段不在冻结来源字典内')
        if new_ts[source]!=order_ts[replacement] or new_seq[source]!=order_seq[replacement]:
            raise ValueError('BBO获胜新单身份与冻结订单不符')
        if event<starts[replacement] or event>=stops[replacement]:
            raise ValueError('BBO获胜边超出完整时间网格')
        cell=offsets[replacement]+event-starts[replacement]
        value=local_scores[row];before=scores[cell]
        if not value>0.:
            raise ValueError('完整BBO网格只接受严格正权边')
        if not (value<before or (value==before and (time,sequence,cancel)>=
                (times[cell],sequences[cell],cancels[cell]))):
            if before==0.:added+=1
            scores[cell]=value;times[cell]=time;sequences[cell]=sequence;cancels[cell]=cancel
            ordinals[cell]=source_ordinals[row]
        present[row]=False
    return added


if original.njit is not None:
    _flush_grid=original.njit(cache=True,nogil=True)(_flush_grid)


def _consume_grid_event_block(scores,times,sequences,cancels,ordinals,offsets,starts,stops,
        event_codes,side,order_ts,order_seq,encoded,range_starts,range_stops,events,kernels,
        values,sources,positions,buy,action_ts,action_seq,old_id,new_ts,new_seq,row_codes,
        selected,source_offsets,source_base,local,local_scores,local_ordinals,touched,present):
    current_event,used,added=-1,0,0
    for window in selected:
        event=events[window]
        if event!=current_event:
            if used:
                added+=_flush_grid(scores,times,sequences,cancels,ordinals,offsets,starts,stops,
                    event_codes[current_event],side,order_ts,order_seq,encoded,local,local_scores,
                    local_ordinals,touched,used,present,buy,new_ts,new_seq)
            current_event,used=event,0
            if event<0 or event>=len(event_codes) or event_codes[event]<0:
                raise ValueError('BBO事件不在冻结方向轴内')
        kernel=kernels[window]
        base=source_base+source_offsets[window]-range_starts[window]
        for amplitude in range(range_starts[window],range_stops[window]):
            source=sources[amplitude];row=row_codes[amplitude]
            score=kernel*values[amplitude]
            wins=not present[row] or score>local_scores[row]
            if not wins and score==local_scores[row]:
                previous=local[row]
                wins=(action_ts[source],action_seq[source],old_id[positions[source]])<(
                    action_ts[previous],action_seq[previous],old_id[positions[previous]])
            if wins:
                if not present[row]:
                    present[row]=True;touched[used]=row;used+=1
                local[row]=source;local_scores[row]=score;local_ordinals[row]=base+amplitude
    if used:
        added+=_flush_grid(scores,times,sequences,cancels,ordinals,offsets,starts,stops,
            event_codes[current_event],side,order_ts,order_seq,encoded,local,local_scores,
            local_ordinals,touched,used,present,buy,new_ts,new_seq)
    return added


if original.njit is not None:
    _consume_grid_event_block=original.njit(cache=True,nogil=True)(_consume_grid_event_block)


def _consume_grid_direct_block(scores,times,sequences,cancels,ordinals,offsets,starts,stops,
        event_codes,side,order_ts,order_seq,encoded,range_starts,range_stops,events,kernels,
        values,sources,buy,new_ts,new_seq,selected,source_offsets,source_base):
    added=0
    for window in selected:
        event=events[window]
        if event<0 or event>=len(event_codes) or event_codes[event]<0:
            raise ValueError('BBO事件不在冻结方向轴内')
        event_code=event_codes[event]
        base=source_base+source_offsets[window]-range_starts[window]
        for amplitude in range(range_starts[window],range_stops[window]):
            source=sources[amplitude]
            replacement=encoded[0][source]
            if replacement<0 or event_code<starts[replacement] or event_code>=stops[replacement]:
                raise ValueError('BBO获胜边超出完整时间网格')
            cell=offsets[replacement]+event_code-starts[replacement]
            value=kernels[window]*values[amplitude]
            before=scores[cell]
            time,sequence,cancel=encoded[1][source],encoded[2][source],encoded[3][source]
            if value<before or (value==before and (time,sequence,cancel)>=
                    (times[cell],sequences[cell],cancels[cell])):
                continue
            if min(time,sequence,cancel)<0 or (0 if buy[source] else 1)!=side:
                raise ValueError('BBO获胜字段不在冻结来源字典内')
            if new_ts[source]!=order_ts[replacement] or new_seq[source]!=order_seq[replacement]:
                raise ValueError('BBO获胜新单身份与冻结订单不符')
            if not value>0.:
                raise ValueError('完整BBO网格只接受严格正权边')
            if before==0.:added+=1
            scores[cell]=value;times[cell]=time;sequences[cell]=sequence;cancels[cell]=cancel
            ordinals[cell]=base+amplitude
    return added


if original.njit is not None:
    _consume_grid_direct_block=original.njit(cache=True,nogil=True)(_consume_grid_direct_block)


class BboTimeGrid:
    supports_range_index = True
    prefer_direct_ranges = False
    indexed_candidates_evaluated = 0
    indexed_nodes_visited = 0

    def __init__(self, orders, cancels, event_ts, event_seq, bid_changed, *, own, side,
                 max_wall_seconds, allocate=None, native_manifest=None, event_workers=1,
                 range_engine='local', buffered_events=False, event_owner_block=512,
                 event_dispatch_batch=1):
        if range_engine not in ('local','direct'):
            raise ValueError('未知BBO范围执行方式')
        self.range_engine=range_engine
        self.buffered_events=bool(buffered_events)
        if type(event_owner_block) is not int or not 1<=event_owner_block<=16384:
            raise ValueError('BBO事件归属块须在1至16384之间')
        self.event_owner_block=event_owner_block
        if type(event_dispatch_batch) is not int or not 1<=event_dispatch_batch<=64:
            raise ValueError('BBO事件派发合批须在1至64之间')
        self.event_dispatch_batch=event_dispatch_batch
        if not 0 < max_wall_seconds <= 3.11 or side not in (0, 1):
            raise ValueError('完整网格仅接受冻结3.11秒候选窗口及单侧')
        self.ts, self.seq = np.asarray(event_ts), np.asarray(event_seq)
        if np.any(self.ts[1:] < self.ts[:-1]) or len(np.unique(self.seq)) != len(self.seq):
            raise ValueError('完整网格要求单调时间和唯一事件seq')
        order = np.argsort(orders.order_id, kind='stable')
        self.order_ids = np.asarray(orders.order_id)[order]
        self.order_ts = np.asarray(orders.submit_ts_ns)[order]
        self.order_seq = np.asarray(orders.submit_seq)[order]
        if len(np.unique(self.order_ids)) != len(self.order_ids):
            raise ValueError('完整网格要求唯一订单ID')
        self.side = side
        self.events = np.flatnonzero(np.asarray(bid_changed) == ((side == 0) == own))
        self.event_codes = np.full(len(self.ts), -1, dtype=np.int64)
        self.event_codes[self.events] = np.arange(len(self.events))
        event_times = self.ts[self.events]
        lower = np.maximum(self.order_ts, np.iinfo(np.int64).min + 6220000000) - 6220000000
        self.starts = np.searchsorted(event_times, lower, side='left')
        self.stops = np.searchsorted(event_times, self.order_ts, side='right')
        selected = np.asarray(orders.side_code)[order] == (1 if side == 0 else -1)
        self.starts[~selected], self.stops[~selected] = 0, 0
        self.offsets = np.r_[0, np.cumsum(self.stops - self.starts)].astype(np.int64)
        self.cells = int(self.offsets[-1])
        self.time_axis = np.unique(np.r_[orders.submit_ts_ns, cancels.cancel_ts_ns])
        self.sequence_axis = np.unique(np.r_[orders.submit_seq, cancels.cancel_seq])
        if max(len(self.order_ids), len(self.time_axis), len(self.sequence_axis)) >= 2**32:
            raise ValueError('完整网格字典超过uint32表示范围')
        if not isinstance(event_workers,int) or not 1 <= event_workers <= 16:
            raise ValueError('BBO事件并发必须在1至16之间')
        available=100*1024**3-self.cells*28-36*1024**3
        self.event_workers=min(event_workers,1+max(0,available//(768*1024**2)))
        self.planned_peak = self.cells * 28 + 36 * 1024**3 + (self.event_workers-1)*768*1024**2
        if self.planned_peak > 100 * 1024**3:
            raise MemoryError('完整网格及32GiB来源和4GiB工作区不能准入100GiB')
        allocate = allocate or (lambda name, dtype, size, zero=False:
            np.zeros(size, dtype=dtype) if zero else np.empty(size, dtype=dtype))
        self.scores = allocate('scores', np.float64, self.cells, zero=True)
        self.times = allocate('times', np.uint32, self.cells)
        self.sequences = allocate('sequences', np.uint32, self.cells)
        self.cancels = allocate('cancels', np.uint32, self.cells)
        self.ordinals = allocate('ordinals', np.int64, self.cells)
        self.count = self.source_count = 0
        self._encoded_prepared=None
        self._encoded_fields=None
        self._row_fields=None
        self._row_replacement=None
        self._row_projections=[]
        self._workspace=None
        self._thread_workspace=local()
        self._event_pool=None
        self._owner_pools=None
        self._pending_batches=deque()
        self._staged_dispatches=[]
        self._staged_bytes=0
        self._pending_bytes=self._pending_peak_bytes=0
        self._worker_error=None
        self._flushing=False
        self._merge_count_lock=Lock()
        self.native_manifest = native_manifest
        if native_manifest:
            from algobench.formal_pair_native import PairNativeExecution, NativePairLibrary
            self.execution = PairNativeExecution(enabled=True, build_manifest=str(native_manifest),
                threads=1, maximum_workspace_bytes=1024**3)
            self.native_identity = NativePairLibrary(native_manifest).identity
        self.order_axis = pd.Index(self.order_ids)
        self.time_index, self.sequence_index = pd.Index(self.time_axis), pd.Index(self.sequence_axis)
        if self.event_workers>1:
            for index in (self.order_axis,self.time_index,self.sequence_index):
                index.get_indexer(index.to_numpy()[:1])

    def _temporary(self):
        if self.native_manifest:
            from algobench.formal_bbo_side_execution import NativeBboEdgeAccumulator
            return NativeBboEdgeAccumulator(self.native_manifest)
        return original.BboEdgeAccumulator()

    @staticmethod
    def _call(temp, name, *args):
        with pair_native_execution(temp.execution) if hasattr(temp, 'execution') else nullcontext():
            return original._graph_function(name, getattr(original, '_' + name))(*args)

    def _merge(self, temp):
        self.flush()
        d, values = temp.data[:, :temp.count], temp.scores[:temp.count]
        if not len(values):
            return
        if np.any(d[1] != self.side) or np.any(d[0] < 0) or np.any(d[0] >= len(self.ts)):
            raise ValueError('完整网格收到另一方向或未知事件')
        replacements = self.order_axis.get_indexer(d[2])
        times, sequences = self.time_index.get_indexer(d[3]), self.sequence_index.get_indexer(d[4])
        cancels = self.order_axis.get_indexer(d[5])
        if any(np.any(a < 0) for a in (replacements, times, sequences, cancels)):
            raise ValueError('完整图的获胜元数据不在冻结来源字典内')
        if (not np.array_equal(d[6], self.order_ts[replacements])
                or not np.array_equal(d[7], self.order_seq[replacements])):
            raise ValueError('完整图的新单身份与冻结订单字典不符')
        added = _put(self.scores, self.times, self.sequences, self.cancels, self.ordinals,
            self.offsets, self.starts, self.stops, self.event_codes[d[0]], replacements,
            times, sequences, cancels, values, d[8])
        with self._merge_count_lock:
            self._count += int(added)

    def append(self, event, side, replacement, score, action_ts, action_seq, cancel, new_ts, new_seq):
        arrays = (event, side, replacement, score, action_ts, action_seq, cancel, new_ts, new_seq)
        for start in range(0, len(event), 65536):
            temp = self._temporary()
            temp.source_count = self.source_count + start
            temp.append(*(a[start:start + 65536] for a in arrays))
            self._merge(temp)
        self.source_count += len(event)

    def append_ranges(self, starts, stops, events, kernels, values, sources, prepared, *,
                      block_size=250000, dispatch=None):
        return self.append_event_ranges(starts,stops,events,kernels,values,sources,prepared,
            block_size=block_size,dispatch=dispatch)

    def prepare_event_dispatch(self, starts, stops, events):
        if not self.buffered_events or self.event_workers<3:
            raise ValueError('并行范围派发需要至少两条稳定事件队列')
        lengths=stops-starts
        if np.any(lengths<0):
            raise ValueError('invalid BBO candidate ranges')
        offsets=np.r_[0,np.cumsum(lengths[:-1])].astype(np.int64)
        active=np.flatnonzero(lengths>0)
        # direct逐范围更新最终格点，只需保留各事件的原范围顺序。
        order=(active if self.range_engine=='direct' else
            active[np.argsort(events[active],kind='stable')])
        workers=self.event_workers-1
        owners=(self.event_codes[events[order]]//self.event_owner_block)%workers
        grouped=np.argsort(owners,kind='stable')
        order,owners=order[grouped],owners[grouped]
        cuts=np.r_[0,np.flatnonzero(owners[1:]!=owners[:-1])+1,len(order)]
        return _EventDispatch(self,starts,stops,events,int(lengths.sum()),offsets,order,owners,cuts,workers)

    def _encode_prepared(self,prepared):
        # prepared是同一冻结候选批的只读投影；缓存仅保留该批。
        fields=tuple(prepared[name] for name in ('positions','new_id','action_ts','action_seq','old_id'))
        if self._encoded_prepared is None or any(a is not b for a,b in zip(fields,self._encoded_prepared)):
            positions=prepared['positions']
            self._encoded_fields=(self.order_axis.get_indexer(prepared['new_id'][positions]),
                self.time_index.get_indexer(prepared['action_ts']),
                self.sequence_index.get_indexer(prepared['action_seq']),
                self.order_axis.get_indexer(prepared['old_id'][positions]))
            self._encoded_prepared=fields
        return self._encoded_fields

    def _amplitude_rows(self,prepared,sources,replacement_encoding):
        # 冻结批内复用新单编码；仅保留两类响应的投影及其源引用。
        fields=tuple(prepared[name] for name in ('new_id','positions','buy'))
        if self._row_fields is None or any(a is not b for a,b in zip(fields,self._row_fields)):
            self._row_fields=fields
            self._row_replacement=None
            self._row_projections=[]
        if replacement_encoding is None:
            if self._row_replacement is None:
                self._row_replacement=pd.factorize(prepared['new_id'],sort=False)
            replacement_encoding=self._row_replacement
        for source,encoding,projection in self._row_projections:
            if source is sources and encoding is replacement_encoding:
                return projection
        codes,unique=replacement_encoding
        rows=codes[prepared['positions'][sources]]*2+(~prepared['buy'][sources]).astype(np.int64)
        projection=rows,2*len(unique)
        self._row_projections.append((sources,replacement_encoding,projection))
        self._row_projections=self._row_projections[-2:]
        return projection

    def append_event_ranges(self, starts, stops, events, kernels, values, sources, prepared, *,
                            block_size=250000, replacement_encoding=None, amplitude_encoding=None,
                            dispatch=None):
        if block_size <= 0:
            raise ValueError('invalid BBO candidate ranges or block size')
        if dispatch is not None:
            if (dispatch.grid is not self or dispatch.starts is not starts or dispatch.stops is not stops
                    or dispatch.events is not events or dispatch.workers!=self.event_workers-1
                    or not self.buffered_events):
                raise ValueError('BBO范围派发不属于当前冻结输入和事件队列')
            total,offsets,order=dispatch.total,dispatch.offsets,dispatch.order
            boundaries=None
        else:
            lengths = stops - starts
            if np.any(lengths<0):
                raise ValueError('invalid BBO candidate ranges or block size')
            total = int(lengths.sum())
            offsets = np.r_[0, np.cumsum(lengths[:-1])].astype(np.int64)
            active=np.flatnonzero(lengths>0)
            order=active[np.argsort(events[active],kind='stable')]
            boundaries = np.r_[0, np.flatnonzero(events[order[1:]] != events[order[:-1]]) + 1, len(order)]
        if not total:
            return
        if self.range_engine=='direct':
            row_codes,capacity=None,0
        elif amplitude_encoding is None:
            row_codes,capacity=self._amplitude_rows(prepared,sources,replacement_encoding)
        else:
            row_codes, capacity = amplitude_encoding
        encoded=self._encode_prepared(prepared)
        arrays=tuple(prepared[name] for name in (
            'positions','buy','action_ts','action_seq','old_id','new_ts','new_seq'))
        workers=(dispatch.workers if dispatch is not None else
            min(self.event_workers,len(boundaries)-1) if total>=250000 else 1)
        if self.buffered_events and self.event_workers>1:
            workers=self.event_workers-1
        source_base=self.source_count
        def workspace(previous):
            if previous is None or len(previous[-1])<capacity:
                return (np.empty(capacity,np.int64),np.empty(capacity),np.empty(capacity,np.int64),
                    np.empty(capacity,np.int64),np.zeros(capacity,np.bool_))
            return previous
        def consume_block(bounds):
            if self.range_engine=='direct':
                begin,end=bounds
                return _consume_grid_direct_block(self.scores,self.times,self.sequences,self.cancels,
                    self.ordinals,self.offsets,self.starts,self.stops,self.event_codes,self.side,
                    self.order_ts,self.order_seq,encoded,starts,stops,events,kernels,values,sources,
                    arrays[1],arrays[5],arrays[6],order[begin:end],
                    offsets,source_base)
            if workers==1:
                self._workspace=workspace(self._workspace);work=self._workspace
            else:
                work=workspace(getattr(self._thread_workspace,'value',None))
                self._thread_workspace.value=work
            begin,end=bounds
            return _consume_grid_event_block(self.scores,self.times,self.sequences,self.cancels,
                self.ordinals,self.offsets,self.starts,self.stops,self.event_codes,self.side,
                self.order_ts,self.order_seq,encoded,starts,stops,events,kernels,values,sources,
                *arrays,row_codes,order[begin:end],offsets,source_base,*work)
        if self.buffered_events and workers>1:
            # 固定事件归属保证跨调用写入互斥；每个队列保留原调用顺序。
            if dispatch is None:
                owners=(self.event_codes[events[order]]//self.event_owner_block)%workers
                grouped=np.argsort(owners,kind='stable')
                order=order[grouped];owners=owners[grouped]
                cuts=np.r_[0,np.flatnonzero(owners[1:]!=owners[:-1])+1,len(order)]
            else:
                owners,cuts=dispatch.owners,dispatch.cuts
            charged=retained_range_bytes((starts,stops,events,kernels,offsets,order))
            if charged>256*1024**2:
                raise MemoryError('单次BBO范围输入超过256MiB排队预算')
            if self._pending_bytes+charged>256*1024**2:
                self._submit_staged_dispatches()
            while self._pending_batches and self._pending_bytes+charged>256*1024**2:
                self._drain_batch()
            if self._worker_error is not None:
                raise self._worker_error
            if self._owner_pools is None:
                self._owner_pools=[ThreadPoolExecutor(max_workers=1) for _ in range(workers)]
            self._staged_dispatches.append([(int(owners[left]),consume_block,(left,right))
                for left,right in zip(cuts[:-1],cuts[1:])])
            self._staged_bytes+=charged
            self._pending_bytes+=charged
            self._pending_peak_bytes=max(self._pending_peak_bytes,self._pending_bytes)
            if (len(self._staged_dispatches)>=self.event_dispatch_batch
                    or self._staged_bytes>=32*1024**2):
                self._submit_staged_dispatches()
            self.source_count+=total
            return
        if workers==1:
            added=consume_block((0,len(order)))
        else:
            if self._event_pool is None:
                self._event_pool=ThreadPoolExecutor(max_workers=self.event_workers)
            cuts=np.linspace(0,len(boundaries)-1,workers+1,dtype=np.int64)
            blocks=[(boundaries[left],boundaries[right]) for left,right in zip(cuts[:-1],cuts[1:])]
            added=sum(self._event_pool.map(consume_block,blocks))
        self.count+=int(added)
        self.source_count += total

    def _submit_staged_dispatches(self):
        if not getattr(self,'_staged_dispatches',None):
            return
        owners=[[] for _ in self._owner_pools]
        for dispatch in self._staged_dispatches:
            for owner,calculate,bounds in dispatch:
                owners[owner].append((calculate,bounds))
        futures=[pool.submit(_consume_event_jobs,jobs) for pool,jobs in zip(self._owner_pools,owners) if jobs]
        self._pending_batches.append((futures,self._staged_bytes))
        self._staged_dispatches=[]
        self._staged_bytes=0

    def _drain_batch(self):
        futures,charged=self._pending_batches.popleft()
        try:
            self._count+=sum(future.result() for future in futures)
        except BaseException as error:
            self._worker_error=error
            raise
        finally:
            self._pending_bytes-=charged

    def flush(self):
        if getattr(self,'_worker_error',None) is not None:
            raise self._worker_error
        if getattr(self,'_flushing',False):
            return
        self._flushing=True
        try:
            self._submit_staged_dispatches()
            while getattr(self,'_pending_batches',None):
                self._drain_batch()
        finally:
            self._flushing=False

    @property
    def count(self):
        self.flush()
        return self._count

    @count.setter
    def count(self,value):
        self._count=int(value)

    def close_workers(self):
        try:
            self.flush()
        finally:
            for pool in (getattr(self,'_owner_pools',None) or []):
                pool.shutdown(wait=True,cancel_futures=True)
            self._owner_pools=None
            pool=getattr(self,'_event_pool',None)
            if pool is not None:
                pool.shutdown(wait=True)
                self._event_pool=None
            self._thread_workspace=local()

    def __del__(self):
        for pool in (getattr(self,'_owner_pools',None) or []):
            pool.shutdown(wait=False,cancel_futures=True)
        pool=getattr(self,'_event_pool',None)
        if pool is not None:
            pool.shutdown(wait=False)

    def append_indexed_event_ranges(self, starts, stops, events, kernels, groups, index, prepared, penalty):
        self.flush()
        lengths = stops - starts
        if np.any(lengths < 0):
            raise ValueError('invalid BBO candidate ranges')
        total = int(lengths.sum())
        if not total:
            return
        offsets = np.r_[0, np.cumsum(lengths[:-1])].astype(np.int64)
        active_ranges = np.flatnonzero(lengths > 0)
        order = active_ranges[np.lexsort((groups[active_ranges], events[active_ranges]))]
        if len(order) > 1 and np.any((events[order[1:]] == events[order[:-1]]) &
                                    (groups[order[1:]] == groups[order[:-1]])):
            raise ValueError('indexed BBO ranges require unique nonempty event/action groups')
        boundaries = np.r_[0, np.flatnonzero(events[order[1:]] != events[order[:-1]]) + 1, len(order)]
        arrays = tuple(prepared[name] for name in (
            'positions', 'buy', 'new_id', 'action_ts', 'action_seq', 'old_id', 'new_ts', 'new_seq'))
        def consume_event(bounds):
            begin,end=bounds
            group_kernels=np.zeros(len(index.priority))
            group_bases=np.empty(len(index.priority),np.int64)
            maxima=np.empty((int(index.logs[-1])+1,len(group_kernels)))
            successors=np.empty(len(group_kernels),np.int64)
            candidates = order[begin:end];active = groups[candidates]
            group_kernels[active] = kernels[candidates]
            group_bases[active] = self.source_count + offsets[candidates] - starts[candidates]
            with pair_native_execution(self.execution) if self.native_manifest else nullcontext():
                winners, scores, ordinals, visits, evaluated = index.query(group_kernels, group_bases, penalty,
                    maxima=maxima, compact=True, successors=successors)
            temp = self._temporary();temp._reserve(int(np.count_nonzero(winners >= 0)))
            temp.count = self._call(temp, 'accumulate_indexed_edges', temp.slots, temp.data,
                temp.scores, 0, events[candidates[0]], winners, scores, ordinals, index.sources, *arrays)
            self._merge(temp)
            with self._merge_count_lock:
                self.indexed_nodes_visited += visits;self.indexed_candidates_evaluated += evaluated
        bounds=list(zip(boundaries[:-1],boundaries[1:]))
        indexed_workers=(max(1,self.event_workers-1) if self.buffered_events else self.event_workers)
        if indexed_workers==1:
            for bound in bounds:consume_event(bound)
        else:
            with ThreadPoolExecutor(max_workers=indexed_workers) as pool:
                list(pool.map(consume_event,bounds))
        self.source_count += total

    def retained_bytes(self):
        return getattr(self,'_pending_bytes',0)+self._encoding_bytes()+sum(a.nbytes for a in (self.scores, self.times, self.sequences, self.cancels,
            self.ordinals, self.starts, self.stops, self.offsets, self.events, self.event_codes,
            self.order_ids, self.order_ts, self.order_seq, self.time_axis, self.sequence_axis))

    def _encoding_bytes(self):
        encoding=getattr(self,'_row_replacement',None)
        return (sum(a.nbytes for a in encoding) if encoding is not None else 0)+sum(
            projection[0].nbytes for _,_,projection in getattr(self,'_row_projections',()))

    def telemetry(self):
        return dict(mode='complete_frozen_time_grid', potential_cells=self.cells,
            grid_bytes=self.cells * 28, graph_edges=self.count, source_candidates=self.source_count,
            event_workers=self.event_workers,encoding_cache_bytes=self._encoding_bytes(),
            range_engine=self.range_engine,buffered_events=self.buffered_events,
            event_owner_block=self.event_owner_block,
            event_dispatch_batch=self.event_dispatch_batch,
            buffered_event_workers=max(0,self.event_workers-1) if self.buffered_events else 0,
            buffered_input_peak_bytes=getattr(self,'_pending_peak_bytes',0))

    def match(self, ts, seq, penalty):
        self.close_workers()
        from sse_bbo_grid_match import match_grid
        return match_grid(self, ts, seq, penalty)

    def _complete_graph(self):
        if self.count > 1000000:
            raise MemoryError('完整图展开仅用于有界等价核对')
        positions = np.flatnonzero(self.scores > 0.)
        rows = np.searchsorted(self.offsets, positions, side='right') - 1
        events = self.events[self.starts[rows] + positions - self.offsets[rows]]
        data = np.vstack((events, np.full(len(rows), self.side), self.order_ids[rows],
            self.time_axis[self.times[positions]], self.sequence_axis[self.sequences[positions]],
            self.order_ids[self.cancels[positions]], self.order_ts[rows], self.order_seq[rows],
            self.ordinals[positions]))
        order = np.argsort(data[8], kind='stable')
        graph = original.BboEdgeAccumulator()
        graph.data, graph.scores = data[:, order], self.scores[positions][order]
        graph.count, graph.source_count = len(order), self.source_count
        return graph
