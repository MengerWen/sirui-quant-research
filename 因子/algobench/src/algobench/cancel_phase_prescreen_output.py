"""块统计与固定峰形使用列式日包，保持完整年龄域和空块。"""
from functools import lru_cache
from pathlib import Path
import hashlib
import shutil
import time
import io
from queue import Queue,Full
from concurrent.futures import ThreadPoolExecutor

WRITTEN_HASHES={}
_PUBLICATION=None
import numpy as np
import pandas as pd
from .cancel_phase_prescreen import ANCHORS_MS,DIRECTIONS,anchor_statistics


class Publication:
    """热目录生成与受限的持久写入重叠；finish 等待全部文件关闭。"""
    def __init__(self,staging,destination):
        self.staging=Path(staging).resolve();self.destination=Path(destination).resolve()
        if self.staging==self.destination:raise ValueError('staging must differ from destination')
        self.destination.mkdir(parents=True,exist_ok=False)
        self.pool=ThreadPoolExecutor(max_workers=2);self.pending={}

    def submit(self,path):
        path=Path(path).resolve();relative=path.relative_to(self.staging)
        if path in self.pending:return
        destination=self.destination/relative
        destination.parent.mkdir(parents=True,exist_ok=True)
        def copy():
            started=time.perf_counter();shutil.copyfile(path,destination)
            return dict(path=str(relative),bytes=path.stat().st_size,seconds=time.perf_counter()-started)
        self.pending[path]=self.pool.submit(copy)

    def finish(self):
        try:
            for path in self.staging.rglob('*'):
                if path.is_file():self.submit(path)
            return [future.result() for future in self.pending.values()]
        finally:self.pool.shutdown(wait=True)


def start_publication(staging,destination):
    global _PUBLICATION
    if _PUBLICATION is not None:raise ValueError('publication already active')
    _PUBLICATION=Publication(staging,destination)
    return _PUBLICATION


def end_publication():
    global _PUBLICATION
    if _PUBLICATION is not None:
        try:return _PUBLICATION.finish()
        finally:_PUBLICATION=None


def publish_closed_file(path):
    if _PUBLICATION is not None:_PUBLICATION.submit(path)


class ParquetSink(io.RawIOBase):
    """单次编码同时写本轮热目录和持久目录；SHA-256 覆盖完整文件字节。"""
    def __init__(self,paths):
        started=time.perf_counter()
        self.local=open(paths[0],'wb',buffering=8*1024*1024)
        self.open_seconds=time.perf_counter()-started;self.local_write_seconds=0.;self.queue_wait_seconds=0.
        self.digest=hashlib.sha256();self.position=0
        self.buffer=bytearray();self.remote=None;self.remote_metrics={};self.owns_pool=False
        if len(paths)>1:
            self.queue=Queue(maxsize=2)
            self.pool=_PUBLICATION.pool if _PUBLICATION is not None else ThreadPoolExecutor(max_workers=1)
            self.owns_pool=_PUBLICATION is None
            def publish():
                stamp=time.perf_counter();file=open(paths[1],'wb',buffering=32*1024*1024)
                metrics={'open_seconds':time.perf_counter()-stamp,'write_seconds':0.}
                try:
                    while True:
                        payload=self.queue.get()
                        if payload is None:break
                        stamp=time.perf_counter();file.write(payload);metrics['write_seconds']+=time.perf_counter()-stamp
                finally:
                    stamp=time.perf_counter();file.close();metrics['close_seconds']=time.perf_counter()-stamp
                return metrics
            self.remote=self.pool.submit(publish)
    def enqueue(self,payload):
        started=time.perf_counter()
        while True:
            if self.remote.done():self.remote.result();raise RuntimeError('persistent writer ended before close')
            try:self.queue.put(payload,timeout=.1);break
            except Full:continue
        self.queue_wait_seconds+=time.perf_counter()-started
    def writable(self):return True
    def tell(self):return self.position
    def write(self,data):
        stamp=time.perf_counter();self.local.write(data);self.local_write_seconds+=time.perf_counter()-stamp
        if self.remote is not None:
            self.buffer.extend(data)
            if len(self.buffer)>=8*1024*1024:
                self.enqueue(bytes(self.buffer));self.buffer.clear()
        self.digest.update(data);self.position+=len(data)
        return len(data)
    def flush(self):
        if not self.local.closed:self.local.flush()
        if self.remote is not None and self.buffer:
            self.enqueue(bytes(self.buffer));self.buffer.clear()
    def close(self):
        if self.closed:return
        try:
            super().close()
        finally:
            try:
                self.local.close()
                if self.remote is not None:
                    self.enqueue(None);self.remote_metrics=self.remote.result()
            finally:
                if self.owns_pool:self.pool.shutdown(wait=True)


def start_parquet_stream(chunks,path,pool):
    """专用线程依次消费完整列块，结束时两份文件均已关闭。"""
    import pyarrow.parquet as pq
    path=Path(path);paths=[path];relative=path.name
    if _PUBLICATION is not None:
        relative=path.resolve().relative_to(_PUBLICATION.staging)
        target=_PUBLICATION.destination/relative;target.parent.mkdir(parents=True,exist_ok=True)
        paths.append(target)
    def write():
        started=time.perf_counter()
        waiting=encoding=closing=0.;chunks_written=0;first_chunk=None
        with ParquetSink(paths) as sink:
            writer=None
            try:
                iterator=iter(chunks)
                while True:
                    stamp=time.perf_counter()
                    try:table=next(iterator)
                    except StopIteration:break
                    waiting+=time.perf_counter()-stamp;stamp=time.perf_counter()
                    if first_chunk is None:first_chunk=stamp-started
                    if writer is None:writer=pq.ParquetWriter(sink,table.schema,compression='snappy')
                    writer.write_table(table)
                    encoding+=time.perf_counter()-stamp
                    chunks_written+=1
                if writer is None:raise ValueError('empty Parquet stream')
            finally:
                stamp=time.perf_counter()
                if writer is not None:writer.close()
                sink.flush();closing=time.perf_counter()-stamp
        WRITTEN_HASHES[str(path)]=sink.digest.hexdigest()
        return dict(path=str(relative),bytes=sink.position,seconds=time.perf_counter()-started,
                    waiting_seconds=waiting,encoding_and_buffered_write_seconds=encoding,close_seconds=closing,
                    first_chunk_seconds=first_chunk,chunks=chunks_written,local_open_seconds=sink.open_seconds,
                    local_write_seconds=sink.local_write_seconds,queue_wait_seconds=sink.queue_wait_seconds,
                    persistent_writer=sink.remote_metrics,
                    mode='buffered streaming; includes waiting for complete reduction chunks')
    future=pool.submit(write)
    if _PUBLICATION is not None:_PUBLICATION.pending[path.resolve()]=future
    return future


@lru_cache(maxsize=2)
def sample_mapping(path):
    return np.load(path,mmap_mode='r+',allow_pickle=False)


def sample_values(result,seconds,direction):
    if 'samples' in result:return result['samples'][seconds,direction]
    mapped=sample_mapping(result['sample_store']);b=(5,10,20).index(seconds);d=DIRECTIONS.index(direction)
    if mapped.shape[-1]==128:return mapped[b,d,:,result['sample_index'],:].T
    return mapped[result['sample_index'],b,d]


def compact_result(result,path,index):
    mapped=sample_mapping(path)
    for (seconds,direction),values in result.pop('samples').items():
        b=(5,10,20).index(seconds);d=DIRECTIONS.index(direction)
        if mapped.shape[-1]==128:mapped[b,d,:,index,:]=values.T
        else:mapped[index,b,d]=values
    result.update(sample_store=path,sample_index=index)
    for b in result['blocks'].values():
        h=b.pop('hist').reshape(-1,900)
        row,column=np.nonzero(h)
        b['hist_index']=column.astype(np.uint16)
        b['hist_count']=h[row,column]
        b['hist_offsets']=np.r_[0,np.cumsum(np.count_nonzero(h,axis=1))]
    return result


def sample_panel(results,seconds,direction,lo,hi,*,validated=False):
    first=results[0]
    if 'sample_store' in first:
        mapped=sample_mapping(first['sample_store'])
        if mapped.shape[-1]==128:
            if not validated and any(r['sample_store']!=first['sample_store'] or r['sample_index']!=i for i,r in enumerate(results)):
                raise ValueError('shared panel order mismatch')
            return mapped[(5,10,20).index(seconds),DIRECTIONS.index(direction),lo:hi].transpose(1,2,0)
    return np.stack([sample_values(r,seconds,direction)[:,lo:hi] for r in results])


def sparse_block_side(b,side):
    n=len(b['layout'])
    if 'hist' in b:
        h=b['hist'][side];row,idx=np.nonzero(h)
        return np.r_[0,np.cumsum(np.count_nonzero(h,axis=1))],idx,h[row,idx]
    offsets=b['hist_offsets'][side*n:(side+1)*n+1]
    lo,hi=offsets[0],offsets[-1]
    return offsets-lo,b['hist_index'][lo:hi],b['hist_count'][lo:hi]


def persist_parquet(frame,path):
    """同样的 Parquet 编码一次写入 FUSE，持久关闭仍在业务计时内。"""
    import pyarrow as pa
    import pyarrow.parquet as pq
    if isinstance(frame,pa.Table):
        buffer=pa.BufferOutputStream();pq.write_table(frame,buffer,compression='snappy')
        write_payload(path,buffer.getvalue())
    else:write_payload(path,frame.to_parquet(index=False))


def fixed_list_table(frame,arrays):
    """固定长数值列直接构造 Arrow 列表，保留 pandas 的缺失值语义。"""
    import pyarrow as pa
    table=pa.Table.from_pandas(frame.drop(columns=list(arrays)),preserve_index=False)
    for name,values in arrays.items():
        values=np.asarray(values);width=values.shape[1]
        offsets=pa.array(np.arange(len(values)+1,dtype=np.int32)*width)
        table=table.append_column(name,pa.ListArray.from_arrays(offsets,pa.array(values.ravel(),from_pandas=True)))
    return table.select(frame.columns)


def write_payload(path,payload):
    Path(path).write_bytes(payload)
    WRITTEN_HASHES[str(Path(path))]=hashlib.sha256(payload).hexdigest()
    if _PUBLICATION is not None:_PUBLICATION.submit(path)


def write_blocks(results,path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    writer=None;buffer=pa.BufferOutputStream()
    try:
        for seconds in (5,10,20):
            layout=results[0]['blocks'][seconds]['layout'];n=len(layout)
            repeated=np.tile(layout,(len(results),1))
            for side in (0,1):
                blocks=[r['blocks'][seconds] for r in results]
                parts=[sparse_block_side(b,side) for b in blocks]
                offsets=[np.array([0],np.int64)];offset=0
                for off,idx,_ in parts:
                    offsets.append(off[1:]+offset);offset+=len(idx)
                offsets=pa.array(np.concatenate(offsets),type=pa.int32())
                indices=pa.ListArray.from_arrays(offsets,pa.array(np.concatenate([p[1] for p in parts]),type=pa.int64()))
                counts=pa.ListArray.from_arrays(offsets,pa.array(np.concatenate([p[2] for p in parts]),type=pa.int64()))
                rows=len(results)*n
                columns=dict(date=[results[0]['date']]*rows,code=np.repeat([r['code'] for r in results],n),
                    direction=[DIRECTIONS[side+1]]*rows,block_seconds=np.full(rows,seconds,np.int64),
                    block_index=np.tile(np.arange(n,dtype=np.int64),len(results)),submit_start_ms=repeated[:,0],
                    submit_end_ms=repeated[:,1],observation_layer=repeated[:,2],block_width_ms=repeated[:,3],
                    eligible_orders=np.concatenate([b['count'][side] for b in blocks]),age_bin_index=indices,age_bin_count=counts,
                    cancel_orders=np.concatenate([b['cancelled_orders'][side] for b in blocks]),
                    order_count_square_sum=np.concatenate([b['self_count'][side] for b in blocks]))
                for period in (500,1000):
                    values=np.concatenate([b['self_power'][period][side] for b in blocks])
                    width=values.shape[1]
                    columns[f'self_power_{period}']=pa.ListArray.from_arrays(pa.array(np.arange(rows+1,dtype=np.int32)*width),pa.array(values.ravel()))
                table=pa.table(columns)
                if writer is None:writer=pq.ParquetWriter(buffer,table.schema,compression='snappy')
                writer.write_table(table)
    finally:
        if writer is not None:writer.close()
    write_payload(path,buffer.getvalue())


def batch_shapes(hist):
    n=len(hist);position=np.full((n,len(ANCHORS_MS)),np.nan);width=position.copy()
    status=np.full(position.shape,'insufficient_support',dtype=object)
    for k,anchor in enumerate(ANCHORS_MS):
        lo=max(0,(anchor-100)//10-100);hi=min(900,(anchor+100)//10-100)
        local=hist[:,lo:hi];peak=local.argmax(axis=1);maximum=local.max(axis=1)
        enough=local.sum(axis=1)>=3;unique=(local==maximum[:,None]).sum(axis=1)==1
        eligible=enough&unique
        position[eligible,k]=(lo+peak[eligible]+100)*10
        status[enough&~unique,k]='nonunique_peak'
        background=(local[:,0].astype(float)+local[:,-1])/2
        positive=maximum>background
        status[eligible&~positive,k]='no_positive_peak'
        threshold=background+(maximum-background)/2
        above=local>=threshold[:,None];indices=np.arange(local.shape[1])[None,:]
        left=np.where((indices<peak[:,None])&~above,indices,-1).max(axis=1)+1
        right=np.where((indices>peak[:,None])&~above,indices,local.shape[1]).min(axis=1)-1
        partial=(left==0)|(right==local.shape[1]-1)
        status[eligible&positive&partial,k]='partially_observed'
        estimated=eligible&positive&~partial
        status[estimated,k]='estimated';width[estimated,k]=(right[estimated]-left[estimated]+1)*10
    return dict(peak_position_ms=position,peak_offset_ms=position-np.asarray(ANCHORS_MS)[None,:],peak_width_ms=width,shape_status=status)


def peak_columns(results):
    n=len(results)
    for direction in DIRECTIONS:
        side=[0,1] if direction=='total' else [0 if direction=='buy' else 1]
        for window in ('full','early','late','last10s'):
            hist=np.stack([r['histograms'][direction] if window=='full' else r['time_comparison'][direction,window]['histogram'] for r in results])
            stats,meta=anchor_statistics(hist);shapes=batch_shapes(hist);m=len(meta)
            columns=dict(date=[results[0]['date']]*(n*m),code=np.repeat([r['code'] for r in results],m),
                         direction=[direction]*(n*m),submit_window=[window]*(n*m))
            for field in meta[0]:columns[field]=np.tile([v[field] for v in meta],n)
            columns.update({field:v.ravel() for field,v in stats.items()})
            columns.update({field:np.repeat(v,2,axis=1).ravel() for field,v in shapes.items()})
            columns['cancel_events']=np.repeat(hist.sum(axis=1),m)
            counts=[int(r['blocks'][10]['count'][side].sum()) if window=='full' else r['time_comparison'][direction,window]['eligible_orders'] for r in results]
            columns['eligible_orders']=np.repeat(counts,m)
            yield columns


def peak_frame(results):
    return pd.concat([pd.DataFrame(columns) for columns in peak_columns(results)],ignore_index=True)


def write_peaks(results,path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    buffer=pa.BufferOutputStream();writer=None
    try:
        for columns in peak_columns(results):
            table=pa.table({key:pa.array(value,from_pandas=True) for key,value in columns.items()})
            if writer is None:writer=pq.ParquetWriter(buffer,table.schema,compression='snappy')
            writer.write_table(table)
    finally:
        if writer is not None:writer.close()
    write_payload(path,buffer.getvalue())
