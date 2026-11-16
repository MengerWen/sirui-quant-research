"""构造独立进程分箱。共享矩阵保留原始 float64 值，训练端只载入单线程分箱。"""
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
import multiprocessing
from pathlib import Path
from threading import Lock
from uuid import uuid4
from contextlib import nullcontext

import numpy as np

from algobench.ml.contracts import ContractError
from algobench.ml.open5m_330_data import history_policy_from_method, training_dates_for_policy
from algobench.ml.open5m_330_ranking import build_dataset, dataset_parameters
from algobench.ml.open5m_330_runtime import _training_rows
from algobench.ml.szse344_dataset_cache import DatasetCache


FEATURES = None
MAX_BIN_BYTES = 1 << 30


def shared_features(data, hot, *, workers):
    by_day = next(iter(data.values()))
    ncols = next(iter(by_day.values())).features.shape[1]
    shape = (sum(block.size for block in by_day.values()), ncols)
    projected = shape[0]*shape[1]*8 + workers*MAX_BIN_BYTES
    if projected > 8 << 30:
        raise ContractError('共享特征和在途分箱超过 8 GiB 热预算')
    path = hot/'shared-features.npy'
    matrix = np.lib.format.open_memmap(path, mode='w+', dtype=np.float64, shape=shape)
    offsets, start = {}, 0
    for day, block in by_day.items():
        stop = start + block.size
        matrix[start:stop] = block.features
        offsets[day] = (start, stop)
        start = stop
    matrix.flush()
    del matrix
    matrix = np.load(path, mmap_mode='r')
    for blocks in data.values():
        for day, block in blocks.items():
            start, stop = offsets[day]
            blocks[day] = replace(block, features=matrix[start:stop])
    return path, offsets, ncols


def _open_shared(path):
    global FEATURES
    FEATURES = np.load(path, mmap_mode='r')


def _write_bin(path, spec, slices, columns, target, weight, group, categories, threads):
    values = np.empty((len(target), len(columns)), dtype=np.float64)
    cursor = 0
    for start, rows in slices:
        following = cursor + len(rows)
        values[cursor:following] = FEATURES[np.ix_(start+rows, columns)]
        cursor = following
    if cursor != len(target):
        raise ContractError('分箱行与训练目标错位')
    dataset = build_dataset(spec, values, target, weight, group=group, categorical_feature=categories)
    dataset.free_raw_data = True
    dataset._update_params({**spec.parameters, 'num_threads': threads})
    dataset.construct()
    dataset.save_binary(str(path))
    size = path.stat().st_size
    if size > MAX_BIN_BYTES:
        raise ContractError('在途分箱超过单折热预算')
    return size


class IsolatedBins:
    transient = True

    def __init__(self, data, hot, *, workers=3, threads=4, input_hash=None):
        self.root = hot/'isolated-bins'
        self.root.mkdir()
        path, self.offsets, self.columns = shared_features(data, hot, workers=workers)
        self.threads = threads
        self.input_hash = input_hash
        self.claim_binning = nullcontext
        self.pool = ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('spawn'),
            initializer=_open_shared, initargs=(path,))
        self.completed, self.produced_bytes = 0, 0
        self.lock = Lock()

    def bind(self, contract, candidate, blocks, *, threads, seed=None):
        if threads != 1:
            raise ContractError('训练进程必须固定单线程')
        admitted = set(training_dates_for_policy([b.trade_date for b in blocks], history_policy_from_method(candidate)))
        slices = []
        for block in blocks:
            if block.trade_date not in admitted:
                continue
            start, stop = self.offsets[str(block.trade_date)]
            if stop-start != block.size:
                raise ContractError('共享特征行数不同')
            rows = np.flatnonzero(_training_rows(contract.science, candidate, block)).astype(np.int32)
            if rows.size:
                slices.append((start, rows))
        columns = candidate.get('comparison_columns', tuple(range(self.columns)))
        if len(columns) != blocks[0].features.shape[1]:
            raise ContractError('共享分箱列顺序不同')
        # 原生训练端只需组装标签和权重，分箱进程从共享矩阵读取特征。
        return dict(hit=True, slices=slices, selected_columns=columns,
            columns=len(columns), rows=sum(len(rows) for _, rows in slices),
            categories=tuple(candidate.get('categorical_indices', ())))

    def dataset(self, binding, spec, training):
        import lightgbm as lgb

        target, weight, group = (training[field] for field in ('target', 'weight', 'group'))
        path = self.root/(uuid4().hex+'.bin')
        try:
            with self.claim_binning():
                size = self.pool.submit(_write_bin, path, spec, binding['slices'], binding['selected_columns'],
                    target, weight, group, binding['categories'], self.threads).result()
            if path.stat().st_size != size:
                raise ContractError('在途分箱大小不同')
            data = lgb.Dataset(str(path), label=target, weight=weight, group=group, free_raw_data=True,
                               params={**dataset_parameters(spec), **spec.parameters, 'num_threads': 1})
            data.construct()
            data.set_field('weight', np.asarray(weight, np.float32))
            DatasetCache.check_fields(data, training, binding)
            with self.lock:
                self.completed += 1
                self.produced_bytes += size
            return data
        finally:
            path.unlink(missing_ok=True)

    def summary(self):
        return dict(process_isolation=True, bin_threads=self.threads,
                    built=self.completed, cumulative_bin_bytes=self.produced_bytes)

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)
