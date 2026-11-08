"""用签收标签核对 D8/D20 接口；不训练、不读取 test 预测。"""
from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import numpy as np

import sse340_sources as sources
import sse340_search as search
from audit_sse340_reference import CONTROL
from run_sse340_labels import put_json
from algobench.ml.szse344_contract import V2_CONFIG, load_contract
from algobench.ml.szse344_evaluation import evaluate_checkpoint, checkpoint_summary, tracked_lanes


def diagnostic_block(frame):
    frame = frame.loc[frame.selection_eligible].sort_values('code').reset_index(drop=True)
    block = SimpleNamespace(trade_date=frame.date.iloc[0], size=len(frame),
        stock_codes=frame.code.to_numpy(), raw_return=frame.raw_return.to_numpy(float),
        short_return=frame.short_return.to_numpy(float), mid_return=frame.mid_return.to_numpy(float),
        no_long=frame.no_long.to_numpy(bool), no_short=frame.no_short.to_numpy(bool))
    # 唯一、确定性的诊断分数把已有不可买股票排在头部；不是模型预测。
    scores = np.arange(block.size, dtype=float) + block.no_long*block.size
    return block, scores


def main():
    state = json.loads((CONTROL/'l3-state.json').read_text())
    ref = state.get('collection') or state['partial_collection']
    collection = sources.read_json(ref['path'], ref['sha256'])
    base = load_contract(V2_CONFIG)
    design = search.prepared_design(base, sources.COLLECTION_SHA, ref['sha256'])
    proofs = []
    candidate = dict(family='regression')
    for horizon in ('morning', 'close'):
        blocks, scores, bindings = [], [], []
        for record in collection['days']:
            if record['date'] not in collection['development']:
                continue
            receipt = sources.read_json(record['receipt']['path'], record['receipt']['sha256'])
            label_audit, = [r for r in receipt['label_audit'] if r['horizon'] == horizon]
            if not label_audit['no_long']:
                continue
            block, score = diagnostic_block(sources.read_frame(record['artifacts'][horizon]))
            if not block.no_long.any():
                continue
            blocks.append(block); scores.append(score); bindings.append(record['artifacts'][horizon])
            if len(blocks) == 2:
                break
        if len(blocks) != 2:
            raise ValueError('不足两日的已签收 no_long 接口诊断材料')
        records, daily = evaluate_checkpoint(candidate, scores, blocks)
        try:
            search.validate_stopping_scores(candidate, records)
        except search.StoppingDecisionRequired as error:
            status, reason = 'decision_required', str(error)
        else:
            status, reason = 'passed', None
        proofs.append(dict(horizon=horizon, status=status, reason=reason,
            sources=bindings, dates=[str(b.trade_date) for b in blocks],
            tracked_lanes=tracked_lanes(candidate), metrics=checkpoint_summary(records),
            daily_legs=[dict(date=r['date'], strategy=r['strategy'], q=r['q'],
                L=r['L'], S=r['S'], L_trades=r['L_trades'], S_trades=r['S_trades'],
                A_pending=r['A_pending']) for r in daily if r['strategy'] == 'A']))
    result = dict(schema='sse340-search-admission-v1', label_collection=ref,
        label_collection_complete=collection['complete'], deferred_days=collection.get('deferred_days', []),
        preparation=design, proofs=proofs, training_calls=0, test_predictions_read=0,
        scores='deterministic diagnostic ordering of signed Development labels; no fitted model',
        contract_published=False, revision=subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip())
    target = put_json('search-admission.json', result)
    print(json.dumps(dict(artifact=target, status=[r['status'] for r in proofs], training_calls=0)), flush=True)


if __name__ == '__main__':
    main()
