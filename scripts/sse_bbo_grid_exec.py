"""同一guard中通过继承内存描述符交接完整图，释放构图上下文。"""
import hashlib
import json
import mmap
import os
from pathlib import Path
import sys

import numpy as np


class MemfdStore:
    def __init__(self):
        self.records = {}
        self.arrays = {}
        self.mappings = {}

    def allocate(self, name, dtype, size, zero=False):
        dtype = np.dtype(dtype)
        if name in self.records:
            raise ValueError('共享内存成员重复')
        count = int(size)
        if count < 0:
            raise ValueError('共享内存大小非法')
        if not count:
            self.records[name] = dict(fd=None, dtype=dtype.str, shape=[0], bytes=0)
            value = np.empty(0, dtype=dtype)
        else:
            fd = os.memfd_create('sirui-sse-bbo-' + name, flags=0)
            os.set_inheritable(fd, True)
            os.ftruncate(fd, count * dtype.itemsize)
            mapping = mmap.mmap(fd, count * dtype.itemsize, access=mmap.ACCESS_WRITE)
            value = np.ndarray((count,), dtype=dtype, buffer=mapping)
            self.mappings[name] = mapping
            self.records[name] = dict(fd=fd, dtype=dtype.str, shape=[count], bytes=value.nbytes)
        self.arrays[name] = value
        return value

    def share(self, name, value):
        value = np.asarray(value)
        if name in self.arrays:
            if self.arrays[name] is not value:
                raise ValueError('共享内存名称绑定了不同数组')
            return
        result = self.allocate(name, value.dtype, value.size)
        result[:] = value.reshape(-1)
        self.records[name]['shape'] = list(value.shape)

    def close(self):
        self.arrays.clear()
        for mapping in self.mappings.values():
            mapping.close()
        self.mappings.clear()
        for row in self.records.values():
            if row['fd'] is not None:
                os.close(row['fd'])
        self.records.clear()


def process_start():
    return Path('/proc/self/stat').read_text().rsplit(')', 1)[1].split()[19]


def transition(store, grid, best, metadata, path, helper, helper_revision):
    names = ('ts','seq','order_ids','order_ts','order_seq','events','event_codes','starts','stops',
             'offsets','time_axis','sequence_axis','scores','times','sequences','cancels')
    for name in names:
        store.share(name, getattr(grid, name))
    store.share('best', best)
    # 原加速节点编码仅依赖事件、获胜动作和权重；唯一seq已在构图准入核验。
    ordinal = store.records['ordinals']
    if ordinal['fd'] is not None:
        os.set_inheritable(ordinal['fd'], False)
    record = dict(schema_version='sse-bbo-grid-process-handoff-v1', pid=os.getpid(),
        start_ticks=process_start(), helper_revision=helper_revision, metadata=metadata,
        grid=dict(side=grid.side, count=grid.count, source_count=grid.source_count,
            cells=grid.cells, planned_peak=grid.planned_peak),
        arrays={name:store.records[name] for name in (*names,'best')},
        numerical_payload_bytes=sum(store.records[name]['bytes'] for name in (*names,'best')),
        original_ordinal_released=True, raw_three_tables_persisted=False)
    from algobench.durable_control import durable_json
    durable_json(path, record)
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    print(json.dumps(dict(event='bbo_grid_matching_handoff', pid=os.getpid(),
        graph_edges=grid.count, cells=grid.cells, retained_payload_bytes=record['numerical_payload_bytes'])), flush=True)
    os.execv(sys.executable, [sys.executable, str(helper), 'match', '--manifest', str(path),
        '--manifest-sha256', digest, '--helper-revision', helper_revision])


def restore(path, digest, revision):
    raw = Path(path).read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('BBO进程交接清单身份不符')
    record = json.loads(raw)
    if (record['schema_version'] != 'sse-bbo-grid-process-handoff-v1'
            or record['pid'] != os.getpid() or record['start_ticks'] != process_start()
            or record['helper_revision'] != revision):
        raise ValueError('BBO进程交接不属于同一执行身份')
    arrays, mappings = {}, []
    total = 0
    for name, row in record['arrays'].items():
        dtype = np.dtype(row['dtype']);shape = tuple(row['shape'])
        expected = int(np.prod(shape)) * dtype.itemsize
        if expected != row['bytes'] or dtype.hasobject:
            raise ValueError('BBO共享数组形状或类型不符')
        total += expected
        if total > 100 * 1024**3:
            raise MemoryError('BBO交接超出guard内存合同')
        if row['fd'] is None:
            if expected:
                raise ValueError('BBO非空数组缺少描述符')
            arrays[name] = np.empty(shape, dtype=dtype)
            continue
        st = os.fstat(row['fd'])
        if st.st_uid != os.getuid() or st.st_size != expected:
            raise ValueError('BBO继承描述符身份或大小不符')
        mapping = mmap.mmap(row['fd'], expected, access=mmap.ACCESS_WRITE)
        mappings.append(mapping)
        arrays[name] = np.ndarray(shape, dtype=dtype, buffer=mapping)
    if total != record['numerical_payload_bytes']:
        raise ValueError('BBO交接字节对账不符')
    from sse_bbo_grid import BboTimeGrid
    grid = BboTimeGrid.__new__(BboTimeGrid)
    for name, value in record['grid'].items():
        setattr(grid, name, value)
    for name, value in arrays.items():
        if name != 'best':
            setattr(grid, name, value)
    grid.ordinals = None
    return record, grid, arrays['best'], mappings
