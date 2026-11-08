"""沪市模型只读来源；生产股票键和参考分片逐份绑定签收身份。"""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import _bootstrap
import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from algobench.artifact_io import ObjectPublication
from algobench.formal_model328_manifest import content_hash
from algobench.ml.contracts import ContractError
from algobench.ml.szse344_data import label_reference

MOUNT = Path('/home/wenjie/hdd-store')
ROOT = MOUNT / 'outputs/sirui'
COLLECTION = ROOT / 'sse-latest-20261103-01a19eb6/collections/2026-10-30/collection.json'
COLLECTION_SHA = 'cbb07fd89a3a3a6c451bd81c34cf4834ad670cb688c07acdb7d86595b1cbd158'
BASE = ROOT / 'algobench/anchors/raw/reference/XSHG/v1'
BASE_SHA = 'a0e36df4a67fd4672227b0c3ab98b7bfb81f63f083126359ab00563297fd3ce5'
CATALOG = ROOT / 'sse-public340-calibration-20261026/phases/catalog.json'
CATALOG_SHA = 'cb1509ca339ae6a7d72f6d8ba4437b9309936df4d0e4b80bb038dfa1e3f3f908'
INCREMENT = ROOT / 'sse-latest-20261103-01a19eb6/inputs/INPUTS_COMPLETE-resolved.json'
INCREMENT_SHA = '5f915e93e6fda05dad60e83f224edfd99a33f9381f6a7ad9df114ef516cb639f'
PRICES = ROOT / 'published/sse683-atlas-20261104/prices/labels.json'
PRICES_SHA = '94389dab41086c6bfbf6920f6b647699efd3049189baee274ebeb7e292dfeecf'
CALENDAR = ROOT / 'published/factor-candidates-reference/fc-batch1a-rq-20261102-r01/calendar.json'
CALENDAR_SHA = 'c95fb30b60fe739547bad8f2c763100ddb67d834b5dc30b36a136655502f6627'


def read_json(path, expected=None):
    path = Path(path)
    value, digest = ObjectPublication.for_path(path).read_json(path, with_sha256=True)
    if expected is not None and digest != expected:
        raise ContractError('沪市来源 JSON SHA 不同：' + str(path))
    return value


def read_frame(record, columns=None):
    """原生读取有界源字节；Arrow 解码不依赖历史 pandas 扩展 dtype 元数据。"""
    from cleanup_s3_retired_trials import client
    path = Path(record['path'])
    key = path.relative_to(MOUNT).as_posix()
    with client('wenjie').request('GET', '/wenjie/' + key) as response:
        raw = response.read((64 << 20) + 1)
    if len(raw) > 64 << 20 or hashlib.sha256(raw).hexdigest() != record['sha256']:
        raise ContractError('沪市来源分片大小或 SHA 不同：' + str(path))
    return pq.ParquetFile(io.BytesIO(raw)).read(columns=columns).to_pandas(ignore_metadata=True)


def reference_frame(day, frame, codes, calendar):
    """实际限制价、L1 停牌和交易日龄；未知状态返回可审查的缺口。"""
    selected = frame.loc[frame.date.eq(day) & frame.code.isin(codes)].copy()
    if selected.code.duplicated().any():
        raise ContractError('沪市参考有重复股票日：' + day)
    selected = selected.set_index('code').reindex(codes).rename_axis('code')
    missing = selected.date.isna()
    listed = pd.to_datetime(selected.listed_date, errors='coerce')
    grid = np.asarray(calendar, dtype='datetime64[D]')
    age = np.searchsorted(grid, np.datetime64(day), side='right') - np.searchsorted(
        grid, listed.to_numpy(dtype='datetime64[D]'), side='left')
    bad_listing = listed.isna() | (age < 1)
    halted = selected.is_suspended
    bad_halted = halted.isna() | ~halted.isin([True, False])
    volume = pd.to_numeric(selected.volume, errors='coerce')
    bad_halted |= volume.isna() | (halted.notna() & halted.ne(volume.eq(0)))
    new_listing = (age >= 1) & (age <= 5) & ~listed.isna()
    limits = selected[['limit_up', 'limit_down']].apply(pd.to_numeric, errors='coerce')
    # 已签收日线的两侧 0 是无价格限制；退市整理首日也适用。
    bad_limits = ((~np.isfinite(limits).all(axis=1) & ~new_listing)
        | limits.lt(0).any(axis=1) | (limits.limit_up.eq(0) ^ limits.limit_down.eq(0)))
    gaps = []
    for code in selected.index[missing | bad_listing | bad_halted | bad_limits]:
        gaps.append(dict(date=day, code=code, missing_row=bool(missing.loc[code]),
            missing_listing=bool(bad_listing.loc[code]), missing_halted=bool(bad_halted.loc[code]),
            missing_limits=bool(bad_limits.loc[code])))
    if gaps:
        return None, gaps
    result = pd.DataFrame(dict(date=day, code=codes,
        limit_up=limits.limit_up.to_numpy(), limit_down=limits.limit_down.to_numpy(),
        halted=halted.to_numpy(bool), new_listing=np.asarray(new_listing, bool),
        delisting=selected.name.fillna('').astype(str).str.contains('退', regex=False).to_numpy()
            | pd.to_datetime(selected.de_listed_date, errors='coerce').eq(pd.Timestamp(day)).to_numpy()))
    label_reference(result, codes, day=day)
    return result, []


class Sources:
    def __init__(self):
        self.collection = read_json(COLLECTION, COLLECTION_SHA)
        self.base = read_json(BASE / 'manifest.json', BASE_SHA)
        self.increment = read_json(INCREMENT, INCREMENT_SHA)
        self.catalog = read_json(CATALOG, CATALOG_SHA)
        self.prices = read_json(PRICES, PRICES_SHA)
        calendar = read_json(CALENDAR, CALENDAR_SHA)
        from prepare_szse344_model_inputs import unwrap
        calendar = unwrap(calendar)
        self.calendar = calendar['dates'] if isinstance(calendar, dict) else calendar
        self.dates = self.collection['dates']
        if (self.collection['exchange'] != 'XSHG' or len(self.collection['columns']) != 340
                or len(self.dates) != 683 or self.dates != sorted(set(self.dates))
                or self.dates != [d for d in self.calendar if self.dates[0] <= d <= self.dates[-1]]
                or self.base['status'] != 'accepted' or len(self.base['dates']) != 601
                or not self.prices['complete'] or self.prices['dates'] != self.dates):
            raise ContractError('沪市来源身份或独立日历覆盖不同')
        self.pool = {**self.catalog['days'], **self.increment['phase_catalog']['days']}
        self.identities = {}
        for bank in self.collection['banks']:
            identity = read_json(Path(bank['root']) / 'run_identity.json')
            if content_hash(identity) != bank['identity_sha256']:
                raise ContractError('沪市生产身份内容 SHA 不同')
            for day in bank['dates']:
                codes = sorted(self.pool[day]['requested_codes'])
                if content_hash(codes) != identity['stock_keys_sha256'][day]:
                    raise ContractError('沪市股票键与签收生产身份不同：' + day)
                if day in self.identities:
                    raise ContractError('沪市集合重复日期：' + day)
                self.identities[day] = dict(code_sha256=identity['stock_keys_sha256'][day], codes=codes)
        if set(self.identities) != set(self.dates):
            raise ContractError('沪市集合股票键未完整覆盖')

    def month_record(self, month):
        if month <= '2026-06':
            row, = [r for r in self.base['months'][month]['files'] if r['dataset'] == 'universe']
            return dict(row, path=str(BASE / row['path']))
        row, = [r for r in self.increment['months'][month]['artifacts']
                if '/reference/universe/' in r['path']]
        return row

    def audit(self):
        rows, gaps, sources = [], [], []
        for month in sorted({d[:7] for d in self.dates}):
            record = self.month_record(month)
            frame = read_frame(record)
            sources.append(record)
            for day in (d for d in self.dates if d.startswith(month)):
                codes = self.identities[day]['codes']
                reference, missing = reference_frame(day, frame, codes, self.calendar)
                gaps.extend(missing)
                rows.append(dict(date=day, stocks=len(codes), missing=len(missing),
                    halted=None if reference is None else int(reference.halted.sum()),
                    new_listing=None if reference is None else int(reference.new_listing.sum()),
                    no_limit_price=None if reference is None else int((reference.limit_up.eq(0)
                        & reference.limit_down.eq(0)).sum()),
                    code_sha256=self.identities[day]['code_sha256']))
        return dict(schema='sse340-reference-audit-v1', passed=not gaps,
            collection_sha256=COLLECTION_SHA, prices_sha256=PRICES_SHA,
            base_reference_sha256=BASE_SHA, increment_reference_sha256=INCREMENT_SHA,
            calendar_sha256=CALENDAR_SHA, days=rows, gaps=gaps, sources=sources,
            stock_days=sum(r['stocks'] for r in rows), database_queries=0)
