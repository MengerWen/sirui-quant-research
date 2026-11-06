"""D18/D19 selection from the signed B6 W5 checkpoints."""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess

import run_szse344_w5 as w5
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_contract import V2_CONFIG, immutable_json, load_contract
from algobench.ml.szse344_evaluation import checkpoint_summary
from algobench.ml.szse344_search import training_units
from algobench.ml.szse344_stopping import standard_errors


SOURCE_EVIDENCE = w5.costs.REPORTS / '2026-11-06-model-szse344-b6-w5-resume2-evidence.json'
SEEDS = tuple(range(20260918, 20260923))
THRESHOLD = 3.
LANE = ('all', 'L', .05)


def best_checkpoint(records):
    grouped = defaultdict(list)
    for row in records:
        if (row['subset'], row['strategy'], row['q']) == LANE:
            grouped[row['iteration']].append(row)
    qualified = []
    for iteration, rows in grouped.items():
        score, = checkpoint_summary(rows)
        if score['sharpe'] is not None and score['sharpe'] >= THRESHOLD:
            qualified.append(dict(iteration=iteration, mean_bp=score['mean_bp'],
                                  sharpe=score['sharpe'], days=score['days'],
                                  se_bp=standard_errors(score)['mean_bp']))
    return min(qualified, key=lambda row: (-row['mean_bp'], row['iteration']), default=None)


def source_payload(binding):
    path = Path(binding['path'])
    receipt = w5.ObjectPublication.for_path(path).read_json(path)
    if (receipt['path'] != binding['payload_path'] or receipt['sha256'] != binding['payload_sha256']
            or receipt['through'] != binding['through']):
        raise ContractError('W5 收据与已核对的末次累计量不同')
    value = w5.v4.read_json(Path(receipt['path']), receipt['sha256'])
    if 'rebound_manifest_hash' in receipt:
        value = dict(value, manifest_hash=receipt['rebound_manifest_hash'])
        if logical_hash(value) != receipt['rebound_payload_hash']:
            raise ContractError('W5 继承累计量重绑定身份不同')
    return value


def freeze_members(contract, revision, evidence):
    root = Path(evidence['retention']['root'])
    plan = w5.v4.read_json(root / 'plan.json', evidence['hashes']['plan.json'])
    result = w5.v4.read_json(root / 'result.json', evidence['hashes']['result.json'])
    inputs = w5.v4.read_json(root / 'input-receipt.json', evidence['hashes']['input-receipt.json'])
    if (plan['revision'] != evidence['revision'] or logical_hash(plan) != evidence['plan_hash']
            or result['plan_hash'] != evidence['plan_hash']
            or result['status'] != 'await_sharpe_threshold' or result['test_payloads_read'] != 0
            or inputs['source']['collection_sha256'] != w5.v4.COLLECTION_SHA):
        raise ContractError('W5 完成状态或输入身份不同')
    folds = contract.folds(inputs['source']['development_dates'])
    expected = {fold.fold_id: len(fold.validation_dates) for fold in folds}
    if len(expected) != 15 or sum(expected.values()) != 308:
        raise ContractError('W5 折或 OOF 日期数不同')

    members, payload_hashes, eligible = {}, {}, {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for horizon in w5.HORIZONS:
            manifest = plan['manifests'][horizon]
            units = {unit['unit_id']: unit for unit in training_units(manifest)}
            sources = evidence['latest_metrics'][horizon]
            signed = result['metrics_receipts'][horizon]
            survivor_ids = {row['candidate_id'] for row in result['survivors'][horizon]}
            if (len(units) != 31 or set(units) != set(sources) or set(units) != set(signed)
                    or manifest['contract_hash'] != contract.contract_hash()
                    or manifest['input_hash'] != w5.v4.COLLECTION_SHA
                    or len(survivor_ids) != 2
                    or any(root / signed[uid] != Path(sources[uid]['path']) for uid in units)):
                raise ContractError('W5 第二段冻结单元或收据覆盖不同')
            ranked = []
            for uid, value in zip(units, pool.map(source_payload, (sources[uid] for uid in units)), strict=True):
                unit, binding = units[uid], sources[uid]
                candidate, = unit['candidates']
                if candidate['method_id'] != w5.METHOD or candidate['tree_id'] != binding['tree']:
                    raise ContractError('W5 冻结树或方法不同')
                w5.verify_unit(manifest, unit, value, expected, through=binding['through'])
                payload_hashes[uid] = binding['payload_sha256']
                best = best_checkpoint(value['records'])
                if best is not None:
                    ranked.append(dict(**best, unit_id=uid, tree_id=unit['tree_id'], candidate=candidate,
                        halving_eliminated=candidate['candidate_id'] not in survivor_ids,
                        source={key: binding[key] for key in ('path', 'payload_path', 'payload_sha256', 'through')}))
            eligible[horizon] = len(ranked)
            if len(ranked) < 5:
                raise ContractError('D18 门槛下不足五套冻结树')
            members[horizon] = sorted(ranked, key=lambda row: (-row['mean_bp'], row['tree_id']))[:5]

    return dict(schema='szse344-d19-members-v1', selection_revision=revision,
                contract_hash=contract.contract_hash(), input_hash=w5.v4.COLLECTION_SHA,
                b6_revision=plan['revision'], b6_plan_hash=evidence['plan_hash'],
                b6_payload_hash=logical_hash(payload_hashes), b6_payload_hashes=payload_hashes,
                sharpe_threshold=THRESHOLD, seeds=list(SEEDS), eligible=eligible, members=members)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
    document = freeze_members(load_contract(V2_CONFIG), revision, w5.costs.read_json(SOURCE_EVIDENCE))
    immutable_json(args.output, document)
    print(logical_hash(document), flush=True)


if __name__ == '__main__':
    main()
