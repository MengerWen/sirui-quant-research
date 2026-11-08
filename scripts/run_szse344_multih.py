"""深市344：准备、获批清单、Development、独立选优、最终重训与冻结test。"""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / '因子/algobench/src'))
sys.path.insert(0, str(REPO / 'lv2_snapshot_workspace/src'))

from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_contract import load_contract, immutable_json, require_authorization
from algobench.ml.szse344_data import common_test_end
from algobench.ml.szse344_evaluation import evaluate_excess_checkpoint as evaluate_checkpoint, split_test_report
from algobench.ml.szse344_inputs import PreparedInputs, prepare_inputs
from algobench.ml.szse344_runtime import run_development, final_refit, sha256
from algobench.ml.szse344_search import build_stage_manifest, select_results, training_units, validate_stage_manifest


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def frozen_test(contract, manifest, frozen, inputs, output, *, authorization, threshold, completed_through):
    require_authorization(authorization, phase='test', contract_hash=contract.contract_hash(), input_hash=manifest['input_hash'], threshold=threshold)
    if (frozen.get('status') != 'frozen' or frozen.get('horizon') != manifest['horizon']
            or frozen.get('input_hash') != manifest['input_hash'] or frozen.get('contract_hash') != contract.contract_hash()
            or frozen.get('sharpe_threshold') != threshold or authorization.get('frozen_hash') != logical_hash(frozen)):
        raise ContractError('test 需要同输入、周期、门槛的已确认冻结模型')
    validate_stage_manifest(contract, manifest)
    if not frozen.get('models'):
        raise ContractError('冻结清单无模型，不能评价test')
    import lightgbm as lgb
    root = Path(authorization['frozen_root'])
    units = {u['unit_id']: u for u in training_units(manifest)}
    calendar = inputs.document['calendar']
    end = common_test_end(inputs.document['factor_dates'], inputs.document['minute_dates'], calendar, completed_through=completed_through)
    if end != inputs.document['test_end']:
        raise ContractError('test截止日与准备输入的冻结边界不同')
    dates = [d for d in calendar if '2025-10-09' <= d <= end]
    if not set(dates) <= set(inputs.document['dates']):
        raise ContractError('test准备输入缺少规范日历中的日期')
    subsets = inputs.subsets(dates)
    rows = []
    for item in frozen['models']:
        selected = item['selection']
        unit = units[selected['unit_id']]
        models = []
        active_candidates = []
        candidates_by_id = {c['candidate_id']: c for c in unit['candidates']}
        for artifact in item['models']:
            name = artifact['name']
            if Path(name).name != name or sha256(root / name) != artifact['sha256']:
                raise ContractError('冻结模型路径或内容不同')
            models.append(lgb.Booster(model_file=str(root / name)))
            active_candidates.append(candidates_by_id[artifact['candidate_id']])
        required_sides = (['long','short'] if selected['strategy'] == 'A'
            else ['long' if selected['strategy'] == 'L' else 'short'])
        if len(unit['candidates']) == 2 and [c['side'] for c in active_candidates] != required_sides:
            raise ContractError('冻结模型没有覆盖该策略的实际方向')
        trees_before = [m.current_iteration() for m in models]
        daily = []
        for d in dates:
            block = inputs.block(d)
            predictions = [[m.predict(block.features, num_threads=16)] for m in models]
            _, detail = evaluate_checkpoint(active_candidates[0], predictions[0], [block],
                paired_scores=predictions[1] if len(models) == 2 else None, subsets=subsets)
            daily.extend(r for r in detail if r['strategy'] == selected['strategy'] and r['q'] == selected['q'])
        if [m.current_iteration() for m in models] != trees_before:
            raise ContractError('test 改变了冻结树数')
        rows.append(dict(selection=selected, segments=split_test_report(pd.DataFrame(daily), end=end)))
    result = dict(status='test_complete', end=end, frozen_hash=logical_hash(frozen), rows=rows, training_calls=0)
    immutable_json(Path(output) / 'test.json', result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=['prepare', 'manifest', 'development', 'select', 'final-refit', 'test'])
    parser.add_argument('--config', type=Path)
    parser.add_argument('--request', type=Path, required=True, help='当前阶段的输入路径及身份JSON；不是授权本身')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--authorization', type=Path)
    parser.add_argument('--sharpe-threshold', type=float)
    args = parser.parse_args(argv)
    contract = load_contract(args.config) if args.config else load_contract()
    request = read(args.request)
    approval = read(args.authorization) if args.authorization else None
    if args.phase in {'final-refit', 'test'}:
        require_authorization(approval, phase=args.phase, contract_hash=contract.contract_hash(),
            input_hash=request.get('input_hash'), threshold=args.sharpe_threshold)
    if args.phase == 'prepare':
        from algobench.formal_factor_run_schedule import ReceiptStore
        from algobench.formal_corrected344_manifest import CURRENT_METHOD_SCOPE, load_corrected344_manifest
        scope = load_corrected344_manifest(CURRENT_METHOD_SCOPE)
        columns = [r['model_column'] for r in scope['features']]
        stores = []
        if request.get('collection'):
            from algobench.ml.artifacts import sha256_file
            from build_factor_result_collection import load_collection
            if sha256_file(Path(request['collection']))!=request['collection_sha256']:
                raise ValueError('模型输入结果集合文件SHA-256不一致')
            stores=[load_collection(request['collection'],hot_root=request['collection_hot_root']),None]
        else:
            for key in ('history', 'incremental'):
                root = Path(request[key]['root'])
                identity = read(root / 'run_identity.json')
                stores.append(ReceiptStore(root, request[key]['hot_root'], identity, scope))
        result = prepare_inputs(contract, *stores, request['minutes'], request['references'], request['dates'], columns, args.output,
            calendar_record=request['calendar'], minute_root=request['minute_root'],
            completed_through=request['completed_through'], constituents=request['constituents'])
    elif args.phase == 'manifest':
        result = build_stage_manifest(contract, **request, approval=approval)
        immutable_json(args.output, result)
    elif args.phase == 'select':
        result = select_results(read(request['development']), args.sharpe_threshold)
        immutable_json(args.output, result)
    else:
        manifest = read(request['manifest'])
        runtime=request.get('runtime',{}) if args.phase=='development' else {}
        allowed={'model_threads','advance_workers','day_cache_days','bin_cache_root','bin_threads','temporary_root'}
        if not isinstance(runtime,dict) or set(runtime)-allowed:
            raise ContractError('未知Development执行配置')
        inputs = PreparedInputs(contract, request['inputs'], manifest['horizon'], expected_hash=manifest['input_hash'],
            cache_days=runtime.get('day_cache_days',8))
        days = [date.fromisoformat(d) for d in inputs.document['dates']]
        if args.phase == 'development':
            folds = contract.folds(days)
            bins=None
            if runtime.get('bin_cache_root'):
                from algobench.ml.szse344_dataset_cache import DatasetCache
                if not runtime.get('temporary_root'):
                    raise ContractError('分箱缓存需要已登记的任务热目录')
                bins=DatasetCache(runtime['bin_cache_root'],manifest['input_hash'],
                    bin_threads=runtime.get('bin_threads',16),temporary_root=runtime['temporary_root'])
            elif 'bin_threads' in runtime or 'temporary_root' in runtime:
                raise ContractError('独立分箱配置需要显式缓存根')
            try:
                result = run_development(contract, manifest, folds, inputs.block, args.output, authorization=approval,
                    subsets=inputs.subsets([d for f in folds for d in f.validation_dates]),
                    threads=runtime.get('model_threads',1),workers=runtime.get('advance_workers',16),
                    input_cache_days=inputs.cache_days,dataset_cache=bins)
            finally:
                if bins is not None:bins.close()
        elif args.phase == 'final-refit':
            result = final_refit(contract, manifest, read(request['selection']), inputs.block, days, args.output,
                authorization=approval, threshold=args.sharpe_threshold, development=read(request['development']))
        else:
            result = frozen_test(contract, manifest, read(request['frozen']), inputs, args.output,
                authorization=approval, threshold=args.sharpe_threshold, completed_through=request['completed_through'])
    print(json.dumps(dict(status=result.get('status', 'complete'), phase=args.phase), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
