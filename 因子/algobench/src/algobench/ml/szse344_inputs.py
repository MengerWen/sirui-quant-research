"""把生产签收结果集合与离线分钟、参考分片绑定成模型输入。"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path
import json

import pandas as pd

from .contracts import ContractError, logical_hash
from .szse344_contract import HORIZONS, immutable_json
from .szse344_data import production_days, production_collection, build_labels, preprocess_features, day_block, index_members, common_test_end
from .szse344_runtime import sha256


def read_bound_shard(record):
    path = Path(record['path'])
    if sha256(path) != record['sha256']:
        raise ContractError(f'输入分片内容校验失败：{path}')
    return pd.read_parquet(path)


def read_bound_json(record):
    if sha256(record['path']) != record['sha256']:
        raise ContractError('JSON输入内容校验失败')
    return json.loads(Path(record['path']).read_text(encoding='utf-8'))


def imported_minutes(root, shards):
    """复用既有传输签收身份；实际消费的分钟分片另逐个校验SHA。"""
    root = Path(root).resolve()
    manifest_path, marker_path = root/'TRANSFER_MANIFEST.json', root/'_IMPORT_VERIFIED'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    marker = json.loads(marker_path.read_text(encoding='utf-8'))
    if marker.get('manifest_sha256') != sha256(manifest_path) or marker.get('run_id') != manifest.get('run_id'):
        raise ContractError('分钟线尚无匹配的_IMPORT_VERIFIED')
    files = {r['path']: r for r in manifest['files']}
    for shard in shards.values():
        path = Path(shard['path']).resolve()
        if root not in path.parents or path.relative_to(root).as_posix() not in files:
            raise ContractError('分钟分片不在已签收传输清单')
        if files[path.relative_to(root).as_posix()]['sha256'] != shard['sha256']:
            raise ContractError('分钟分片身份与传输签收不同')
    return dict(root=str(root), manifest_sha256=sha256(manifest_path), marker_sha256=sha256(marker_path))


def constituent_subsets(record, days):
    snapshots = read_bound_shard(record)
    return {label: {str(d): index_members(snapshots, d, index) for d in days}
        for label, index in (('zz500','000905.XSHG'),('zz1000','000852.XSHG'))}


def prepare_inputs(contract, history_store, incremental_store, minute_shards, reference_shards, dates, columns, output,
                   *, calendar_record, minute_root, completed_through, constituents):
    """流式逐日；调用方须提供封存分钟数据中已校验的分片身份。"""
    output = Path(output)
    if output.exists() and any(output.iterdir()):
        raise ContractError('准备输入必须使用空的新目录')
    output.mkdir(parents=True, exist_ok=True)
    calendar = read_bound_json(calendar_record)
    if not dates or calendar != sorted(set(calendar)) or dates != [d for d in calendar if dates[0] <= d <= dates[-1]]:
        raise ContractError('准备输入日期未完整覆盖独立交易日历')
    collection=production_collection(history_store,incremental_store,columns)
    factor_dates=collection.dates
    test_end = common_test_end(factor_dates, sorted(minute_shards), calendar, completed_through=completed_through)
    if dates[0] != '2024-01-02' or dates[-1] != test_end:
        raise ContractError('输入须完整覆盖Development及最近共同test截止日')
    minute_import = imported_minutes(minute_root, minute_shards)
    # 提前核对每个评价日的两个历史成分子集，避免训练后才发现成分快照缺失。
    constituent_subsets(constituents, [d for d in dates if d >= '2024-07-01'])
    metadata = {name: 'stock' for name in columns}
    rows = []
    for day, panel in production_days(history_store, incremental_store, dates, columns):
        bars, reference = read_bound_shard(minute_shards[day]), read_bound_shard(reference_shards[day])
        labels = build_labels(bars, reference, panel['code'], day=day)
        features = preprocess_features(panel, metadata)
        features_path = output / f'{day}-features.parquet'
        features.to_parquet(features_path, index=False)
        artifacts = {'features': dict(path=str(features_path.resolve()), sha256=sha256(features_path))}
        for horizon, frame in labels.items():
            path = output / f'{day}-{horizon}.parquet'
            frame.to_parquet(path, index=False)
            artifacts[horizon] = dict(path=str(path.resolve()), sha256=sha256(path))
        store = collection.store_for(day)
        rows.append(dict(date=day, artifacts=artifacts, production_identity=store.identity_hash,
            receipt_sha256=store.receipt_hash(day, 'model328'), minute=minute_shards[day], reference=reference_shards[day]))
    return write_input_document(contract, output, columns=columns, dates=dates, rows=rows,
        calendar=calendar, calendar_record=calendar_record, factor_dates=factor_dates,
        minute_dates=sorted(minute_shards), minute_import=minute_import, test_end=test_end,
        completed_through=completed_through, constituents=constituents)


def write_input_document(contract, output, *, columns, dates, rows, calendar, calendar_record,
                         factor_dates, minute_dates, minute_import, test_end, completed_through, constituents):
    """统一签收一次完整prepare；逐日恢复入口与原串行入口共用。"""
    if (not dates or dates[0]!='2024-01-02' or dates[-1]!=test_end
            or len(columns)!=344 or len(set(columns))!=344 or dates!=sorted(set(dates))
            or [r['date'] for r in rows]!=dates
            or dates!=[d for d in calendar if dates[0]<=d<=dates[-1]]
            or test_end!=common_test_end(factor_dates,minute_dates,calendar,completed_through=completed_through)):
        raise ContractError('完整prepare的日期、列或截止身份不一致')
    contract.folds(dates)
    constituent_subsets(constituents,[d for d in dates if d>='2024-07-01'])
    document = dict(schema='szse344-input-v1', contract_hash=contract.contract_hash(),
        metadata={name:'stock' for name in columns}, columns=list(columns), dates=list(dates), days=rows,
        calendar=calendar, calendar_source=calendar_record, factor_dates=factor_dates,
        minute_dates=minute_dates, minute_import=minute_import, test_end=test_end,
        completed_through=completed_through, constituents=constituents)
    document['input_hash'] = logical_hash(document)
    immutable_json(Path(output) / 'inputs.json', document)
    return document


class PreparedInputs:
    def __init__(self, contract, path, horizon, *, expected_hash=None,cache_days=8):
        if type(cache_days) is not int or not 1<=cache_days<=683:
            raise ContractError('日块缓存必须为1至683个交易日')
        self.document = json.loads(Path(path).read_text(encoding='utf-8'))
        body = {k: v for k, v in self.document.items() if k != 'input_hash'}
        if (horizon not in HORIZONS or self.document.get('schema') != 'szse344-input-v1'
                or self.document.get('contract_hash') != contract.contract_hash()
                or logical_hash(body) != self.document.get('input_hash')
                or expected_hash is not None and expected_hash != self.document['input_hash']):
            raise ContractError('准备输入与合同、周期或预期输入身份不同')
        self.columns, self.horizon = self.document['columns'], horizon
        if len(self.columns) != 344 or list(self.document['metadata']) != self.columns:
            # JSON规范排序会改变metadata字典次序；比较集合，列序由columns独立绑定。
            if len(self.columns) != 344 or set(self.document['metadata']) != set(self.columns):
                raise ContractError('准备输入不是完整344列')
        self.by_day = {r['date']: r for r in self.document['days']}
        if len(self.by_day) != len(self.document['days']) or sorted(self.by_day) != self.document['dates']:
            raise ContractError('准备输入的日期清单重复或有缺口')
        if self.document['dates'] != [d for d in self.document['calendar'] if self.document['dates'][0] <= d <= self.document['dates'][-1]]:
            raise ContractError('准备输入缺少独立日历中的交易日')
        self.cache_days=cache_days
        self.block = lru_cache(maxsize=cache_days)(self.load)

    def subsets(self, days):
        return constituent_subsets(self.document['constituents'], days)

    def load(self, day):
        row = self.by_day[str(day)]
        panel = read_bound_shard(row['artifacts']['features'])
        labels = read_bound_shard(row['artifacts'][self.horizon])
        if not labels['horizon'].eq(self.horizon).all() or not panel['date'].eq(str(day)).all():
            raise ContractError('输入分片日期或周期身份不同')
        return day_block(panel, labels, self.columns)
