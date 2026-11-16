"""复用冻结 G2 OOF，完成同特征最终模型与完整历史 Test。"""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

import _bootstrap
import numpy as np
import pyarrow as pa

import finish_szse344_d19 as finish
import prepare_szse344_d24 as preparation
import report_szse344_d19 as report
import run_szse344_d19 as d19
import recompute_szse344_absolute_returns as timing
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_comparison import append_features
from run_baseline_fill_rules import verify_context
from run_baseline_g2_comparison import D24, read_g2
from baseline_fill_inputs import FillInputs
from sse340_evaluation import bind
from szse344_d24_bins import IsolatedBins
from szse344_d24_inventory import metadata, read_period
from verify_szse344_d24_development import registered_inputs

ROOT = Path(__file__).resolve().parents[1]


def frozen_g2(document, registry):
    scheme = document['dedup']['frozen']['schemes']['G2']
    columns = document['dedup']['frozen']['base_columns']
    if len(columns) != 344 or len(set(columns)) != 344 or len(scheme['columns']) != 34:
        raise ContractError('G2 冻结列覆盖不同')
    from run_baseline_g2_comparison import member_records
    for horizon in ('morning', 'close'):
        member_records(document, registry, horizon)
    return scheme, [*columns, *(r['variant_id'] for r in scheme['columns'])]


class G2Inputs:
    def __init__(self, directory, hot, document, registry, calendar):
        self.scheme, self.columns = frozen_g2(document, registry)
        inventory = metadata()
        names = [row['variant_id'] for row in self.scheme['columns']]
        candidates = {row['variant_id']: row for row in inventory['candidates']}
        self.added = [candidates[name] for name in names]
        audits = [json.loads((directory / f'native-{account}.json').read_bytes()) for account in ('wangly', 'wenjie')]
        self.values, self.sources, errors = preparation.load_candidates(
            audits, directory, self.added, hot, set(calendar), reader=read_period)
        if errors or set(self.values) != set(names):
            raise ContractError(f'G2 全期签收输入不完整：{errors}')
        # 历史 OOF 的全部输入对象保持原身份，Test 仅增加来源。
        for name, expected in self.scheme['sources'].items():
            found = {(row['path'], row['sha256']) for row in self.sources[name]}
            if not {(row['path'], row['sha256']) for row in expected} <= found:
                raise ContractError(f'G2 Development 来源变化：{name}')
        self.slices = preparation.daily_slices(self.values)
        self.source_hash = logical_hash(self.sources)
        self.hot = hot

    def append(self, panel):
        day = str(panel.date.iloc[0])
        daily = {name: series.iloc[self.slices[name].get(day, slice(0, 0))]
                 for name, series in self.values.items()}
        return append_features(panel, daily, self.added)

    def test_inputs(self, days, factors, labels, check):
        original_read = finish.w5.v4.sources.read_frame

        def read(record):
            frame = original_read({key: value for key, value in record.items() if key != 'comparison_day'})
            return self.append(frame) if 'comparison_day' in record else frame

        tagged = {day: dict(row, artifacts={**row['artifacts'], 'features': dict(
            row['artifacts']['features'], comparison_day=day)}) for day, row in factors.items()}
        market = SimpleNamespace(HORIZONS=finish.w5.HORIZONS,
                                 v4=SimpleNamespace(sources=SimpleNamespace(read_frame=read)))
        return bind(finish.prepare_test, w5=market)(days, tagged, labels, self.columns, check)


def g2_members(members, scheme, source_hash, columns, *, version_id='G2'):
    result = deepcopy(members)
    result['comparison'] = dict(version_id=version_id, parent_version_id='B0',
        development_input_hash=scheme['input_hash'], full_source_hash=source_hash,
        feature_columns=columns)
    for rows in result['members'].values():
        for row in rows:
            row['candidate']['categorical_indices'] = scheme['categorical_indices']
            row['candidate']['comparison_columns'] = tuple(range(len(columns)))
    return result


def read_test_predictions(record, *, expected_frozen_hash, dates, read_frame, frozen_models=None):
    if record['status'] != 'complete' or record['frozen_hash'] != expected_frozen_hash:
        raise ContractError('G2 Test 冻结身份不同')
    rows, seen = [], set()
    for part in record['rows']:
        horizon, segment = part['horizon'], part['segment']
        if (horizon, segment) in seen or part['frozen_hash'] != expected_frozen_hash:
            raise ContractError('G2 Test 分段重复或身份不同')
        seen.add((horizon, segment))
        frame = read_frame(part['prediction'])
        expected = [d for d in dates if (d <= '2026-06-30') == (segment == 'seen')]
        if (sorted(set(frame.date)) != expected or frame.duplicated(['date','code']).any()
                or len(frame) != part['prediction_rows']):
            raise ContractError('G2 Test 日期或日股键不同')
        member_columns = [r['id'] for r in part['models']]
        if len(member_columns) != 25 or len(set(member_columns)) != 25:
            raise ContractError('G2 Test 需要每周期 25 成员')
        if list(frame.columns) != ['date', 'code', 'ensemble', *member_columns]:
            raise ContractError('G2 Test 列序不同')
        if frozen_models is not None:
            expected_models = {r['id']: r for r in frozen_models if r['horizon'] == horizon}
            if set(member_columns) != set(expected_models) or any(
                    any(row[key] != expected_models[row['id']][key] for key in ('tree_id','seed','iteration'))
                    for row in part['models']):
                raise ContractError('G2 Test 成员或轮数不同')
        values = frame[member_columns].to_numpy()
        if values.dtype != np.float32 or not np.isfinite(values).all():
            raise ContractError('G2 Test 成员精度或数值不同')
        mean = np.mean(values, axis=1, dtype=np.float64)
        if not np.array_equal(mean, frame.ensemble.to_numpy()):
            raise ContractError('G2 Test 集成必须是 float32 成员的 float64 均值')
        rows.append(frame[['date','code']].assign(score=mean, horizon=horizon))
    if seen != {(h, s) for h in ('morning','close') for s in ('seen','unseen')}:
        raise ContractError('G2 Test 分段或周期缺失')
    import pandas as pd
    return pd.concat(rows, ignore_index=True)


def run(args):
    account, control, output, objects, admission = verify_context(
        args, run_name='factor-strategy-comparison', output_limit=1 << 30)
    if account != 'wangly':
        raise ContractError('G2 最终模型在 wangly 运行')
    if shutil.disk_usage('/tmp').free < 16 << 30:
        raise ContractError('G2 需要 16 GiB 热暂存余量')
    pa.set_cpu_count(4)
    pa.set_io_thread_count(1)
    hot = control / 'hot'
    hot.mkdir(exist_ok=True)
    (hot / 'reads').mkdir(exist_ok=True)
    d19.w5.v4.sources.HOT = hot
    document = json.loads(D24.read_bytes())
    phases = []
    check = lambda: None
    monitor = SimpleNamespace(completed=0, rounds=0)
    store = d19.w5.first.Store(root=output, control=control / 'receipts', hot=hot)
    def optional(_, name):
        return None if store.absent(output / name) else store.read(name)

    with timing.phase('input_identity', phases):
        baseline, members, _, contract, collection, oof_dates = registered_inputs()
        end, test_dates, factors, labels, original_columns, _ = finish.test_inventory()
        if len(test_dates) != 258 or end != '2026-10-30':
            raise ContractError('G2 必须覆盖完整 258 日 Test')
        calendar = [r['date'] for r in collection['days']]
        source = G2Inputs(control / 'input', hot, document, baseline, calendar)
        if original_columns != source.columns[:344]:
            raise ContractError('Test 原 344 列顺序不同')
        members = g2_members(members, source.scheme, source.source_hash, source.columns)
        if args.probe:
            days = [test_dates[0], test_dates[175], test_dates[176], test_dates[-1]]
            blocks = source.test_inputs(days, factors, labels, check)
            print(json.dumps(dict(event='test_input_probe', days=days,
                columns=len(source.columns), valid_rows=[b['morning'].size for b in blocks],
                source_hash=source.source_hash, admission=admission)), flush=True)
            return
        store.put('inputs.json', dict(schema='factor-comparison-input-v1', version_id='G2', sources=source.sources,
            source_hash=source.source_hash, members=members, test_dates=test_dates,
            oof_dates=oof_dates, development_dates=collection['development']))
    with timing.phase('oof_reuse_verification', phases):
        _, receipts = read_g2(FillInputs('wangly', hot), document, oof_dates)
        store.put('oof-reused.json', dict(receipts=receipts, days=oof_dates, training_calls=0))
    frozen = optional(store, 'frozen.json')
    if frozen is None:
        with timing.phase('prepare_development', phases):
            data, folds, prepared = d19.w5.v4.prepare(contract, full_development=True,
                horizons=('morning','close'), workers=4, append_day=source.append,
                added_columns=source.columns[344:])
            if prepared['columns'] != source.columns or len(data['morning']) != 425:
                raise ContractError('G2 最终训练列序或覆盖不同')
        with timing.phase('final_refits', phases):
            recover = bind(d19.recover, OUTPUT=output)
            refit = bind(finish.final_refits, HOT=hot, CONTROL=control, OUTPUT=output,
                optional=optional, run=SimpleNamespace(recover=recover, fixed_cohort=d19.fixed_cohort))
            with TemporaryDirectory(dir=hot, prefix='bin-') as tmp:
                cache = IsolatedBins(data, Path(tmp), workers=2, threads=4)
                try:
                    frozen = refit(contract, members, store, cache, monitor, check, data,
                        prepared['development_dates'], args.revision)
                finally:
                    cache.close()
                    data.clear()
        data.clear()
    elif frozen['member_hash'] != logical_hash(members) or len(frozen['models']) != 50:
        raise ContractError('G2 最终模型冻结身份不同')
    frozen_hash = logical_hash(frozen)
    with timing.phase('final_model_readback', phases):
        from algobench.artifact_io import ObjectPublication
        for row in frozen['models']:
            if ObjectPublication.for_path(row['model']['path']).readback_sha256(row['model']['path']) != row['model']['sha256']:
                raise ContractError('G2 最终模型完整回读不同')
    with timing.phase('test_prediction_and_evaluation', phases):
        previous = optional(store, 'test.json')
        if previous is None:
            # Test 评价使用原成分与控制读取入口，冻结模型只评分。
            original = d19.w5.v4.read_json(d19.w5.v4.sources.OUTPUT / 'inputs.json', finish.INPUTS_SHA)
            record = original['constituents']
            snapshots = d19.w5.v4.sources.read_frame(dict(record, path=record.get('persistent_path', record['path'])))
            from algobench.ml.szse344_data import index_members
            subsets = {name: {day: index_members(snapshots, day, code) for day in test_dates}
                       for name, code in (('zz500','000905.XSHG'),('zz1000','000852.XSHG'))}
            controls = report.industry_and_size(test_dates)
            test_segment = bind(finish.test_segment, HOT=hot, CONTROL=control, OUTPUT=output,
                optional=optional, test_predictions=bind(finish.test_predictions, HOT=hot))
            rows = []
            store.put('test-inputs.json', dict(frozen_hash=frozen_hash, days=test_dates, source_hash=source.source_hash))
            for segment, first, last in finish.SEGMENTS:
                days = [d for d in test_dates if first <= d <= (last or end)]
                blocks = source.test_inputs(days, factors, labels, check)
                for horizon in ('morning','close'):
                    models = [r for r in frozen['models'] if r['horizon'] == horizon]
                    rows.append(test_segment(store, check, frozen_hash, horizon, segment,
                        [b[horizon] for b in blocks], models, subsets, controls))
                del blocks
            previous = dict(status='complete', end=end, days=258, frozen_hash=frozen_hash,
                            rows=rows, training_calls=0, version_id='G2')
            store.put('test.json', previous)
        predictions = read_test_predictions(previous, expected_frozen_hash=frozen_hash,
            dates=test_dates, read_frame=d19.w5.v4.sources.read_frame, frozen_models=frozen['models'])
    complete = dict(schema='factor-model-comparison-v1', status='complete',
        version_id='G2', parent_version_id='B0',
        member_hash=logical_hash(members), frozen_hash=frozen_hash, models=50,
        oof_days=308, test_days=258, test_rows=len(predictions), source_hash=source.source_hash)
    store.put('complete.json', complete)
    store.put(f'rounds/{uuid4().hex}.json', dict(code_revision=args.revision, admission=admission,
        phases=phases, scope=timing.scope_sample(), complete=complete))
    print(json.dumps(dict(event='complete', models=50, oof_days=308, test_days=258,
                         output=str(output), frozen_hash=frozen_hash)), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--control', type=Path, required=True)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--probe', action='store_true')
    run(parser.parse_args())
