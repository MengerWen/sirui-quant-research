"""Signed Shanghai data for the existing Development and test readers."""
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

import measure_szse344_learning_rates as v4
import report_szse344_d19 as report
import sse340_sources as sources
from build_factor_result_collection import collection_store
from run_sse340_labels import LABELS
from sse340_evaluation import bind
from algobench.formal_factor_collection import open_collection
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_data import common_test_end, index_members

LABEL_SHA = '3233be64d5542a4e4e72617aff6fafa771269aa0907055834e927d9f182552c1'
COMPONENTS = sources.ROOT/'published/rqdata-index-components/rq-components-202312-202610-r01'
COMPONENTS_SHA = 'a1d39b5c89a7bb7194767f7aa3926e8dec2c349777b30fcafe66a532c228e41d'
REFERENCE = sources.CALENDAR.parent


class MarketInputs:
    def __init__(self, hot):
        self.source = sources.Sources()
        self.feature_ref = dict(path=str(sources.COLLECTION), sha256=sources.COLLECTION_SHA)
        self.label_ref = dict(path=str(LABELS/'collection.json'), sha256=LABEL_SHA)
        collection = sources.read_json(self.label_ref['path'], LABEL_SHA)
        self.labels = {r['date']: r for r in collection['days']}
        self.dates = self.source.dates
        if (not collection['complete'] or collection['dates'] != self.dates
                or list(self.labels) != self.dates or len(collection['days']) != 683
                or collection['science']['collection_sha256'] != sources.COLLECTION_SHA
                or len(collection['h13']['windows']) != 1
                or any(not {'morning', 'close'} <= r['artifacts'].keys() for r in self.labels.values())):
            raise ContractError('沪市完整标签集合或周期覆盖不同')
        self.collection = dict(collection, contract_publication=False, feature_source=self.feature_ref)
        self.factors = open_collection(self.source.collection,
            store_loader=lambda item: collection_store(item, exchange='XSHG', hot_root=hot/'panels'))
        self.columns = self.factors.columns
        self.feature_rows = {day: dict(date=day, artifacts={'features': dict(
            path=str(sources.COLLECTION), collection_day=day)}) for day in self.dates}
        self.test_end = common_test_end(self.feature_rows, self.labels, self.source.calendar,
                                        completed_through='2026-10-30')
        self.test_dates = [day for day in self.dates if '2025-10-09' <= day <= self.test_end]
        if self.test_end != '2026-10-30' or sum(d <= '2026-06-30' for d in self.test_dates) != 176 or len(self.test_dates) != 258:
            raise ContractError('沪市两段 test 日期覆盖不同')

    def read_frame(self, record, *, columns=None):
        if 'collection_day' in record:
            panel = self.factors.read_day(record['collection_day'])
            return panel if columns is None else panel[columns]
        return sources.read_frame(record, columns=columns)

    def development(self, contract, *, append_day=None, added_columns=()):
        def read_json(path, expected):
            if Path(path) == LABELS/'collection.json' and expected == LABEL_SHA:
                return self.collection
            if Path(path) == sources.COLLECTION and expected == sources.COLLECTION_SHA:
                return dict(days=list(self.feature_rows.values()), columns=self.columns)
            raise ContractError('Development 输入超出沪市签收来源')

        prepare = bind(v4.prepare, read_json=read_json, COLLECTION_SHA=LABEL_SHA,
                       V3=LABELS, sources=SimpleNamespace(read_frame=self.read_frame))
        blocks, folds, receipt = prepare(contract, full_development=True, append_day=append_day,
                                         added_columns=added_columns)
        return {h: blocks[h] for h in ('morning', 'close')}, folds, receipt

    def subsets(self, days):
        manifest = sources.read_json(COMPONENTS/'manifest.json', COMPONENTS_SHA)
        if not manifest['complete'] or 'XSHG' not in manifest['markets']:
            raise ContractError('成分股未完整签收沪市覆盖')
        rows = [sources.read_frame(dict(record, path=str(COMPONENTS/record['path'])),
                                   columns=['date', 'code', 'index_code'])
                for record in manifest['files'] if record['path'].startswith('index_components/')
                and record['path'].endswith('.parquet')]
        snapshots = pd.concat(rows, ignore_index=True)
        snapshots.date = pd.to_datetime(snapshots.date).dt.strftime('%Y-%m-%d')
        return {name: {str(day): index_members(snapshots, day, code) for day in days}
                for name, code in (('zz500', '000905.XSHG'), ('zz1000', '000852.XSHG'))}

    def controls(self, days):
        months = sorted({day[:7] for day in self.dates if day <= max(days)})
        records = [dict(self.source.month_record(month), month=month) for month in months]
        binding = logical_hash(records)
        synthetic = sources.BASE/'manifest.json'
        l1 = dict(complete=True, days=[day for day in self.dates if day <= max(days)], files=records)

        def read_json(path, expected):
            if path == synthetic and expected == binding:
                return l1
            return sources.read_json(path, expected)

        def cap_frame(record, *, columns):
            frame = sources.read_frame(record, columns=columns)
            for column in ('close', 'circulation_a'):
                frame[column] = pd.to_numeric(frame[column], errors='raise')
            return frame

        v4_market = SimpleNamespace(read_json=read_json, sources=SimpleNamespace(
            read_frame=sources.read_frame, L1_ROOT=sources.BASE, L1_MANIFEST_SHA=binding))
        capitalization = bind(report.capitalization, sources=SimpleNamespace(
            read_frame=cap_frame, L1_MANIFEST_SHA=binding))
        market = SimpleNamespace(v4=v4_market)
        industry_for_days = bind(report.industry_for_days, REFERENCE=REFERENCE, w5=market)
        return bind(report.industry_and_size, REFERENCE=REFERENCE, capitalization=capitalization,
                    industry_for_days=industry_for_days, w5=market)(days)
