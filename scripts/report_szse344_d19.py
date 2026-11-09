"""Evaluate frozen SZSE344 D19 predictions under the label-v2 contract."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pyarrow as pa

import run_szse344_d19 as run
from run_szse344_d19 import w5
from algobench.formal_style_evaluation import _residualise
from algobench.ml.contracts import ContractError, logical_hash
from algobench.ml.szse344_evaluation import checkpoint_summary, evaluate_excess_checkpoint as evaluate_checkpoint
from algobench.ml.szse344_stopping import standard_errors
from produce_szse344_quotes import capitalization
from run_factor_candidates_batch2 import REFERENCE


INDUSTRY_SHA = '1abaae96ad2a2d604b84801a0468b77ceade80d0e4df2ce559534137ebdcc0db'


def check_time(check):
    if check():
        raise w5.W5TimeLimit()


def stage_object(record, local, *, maximum=64 << 20):
    path = Path(record['path'])
    w5.ObjectPublication.for_path(path).stage_verified(path, local,
        expected_sha256=record['sha256'], maximum_bytes=maximum)


def keys_for_blocks(blocks):
    return pa.table(dict(
        date=pa.array([str(block.trade_date) for block in blocks]).take(
            pa.array(np.repeat(np.arange(len(blocks)), [b.size for b in blocks]))).dictionary_encode(),
        code=pa.array(np.concatenate([np.asarray(block.stock_codes, dtype=str) for block in blocks])).dictionary_encode()))


def read_oof(receipt, expected):
    record = receipt['prediction']
    data = w5.v4.sources.read_frame(record)
    if (data['score'].dtype != np.float32 or not np.isfinite(data['score']).all()
            or len(data) != receipt['prediction_rows']
            or not np.array_equal(data['date'].to_numpy(), expected['date'].to_numpy())
            or not np.array_equal(data['code'].to_numpy(), expected['code'].to_numpy())):
        raise ContractError('OOF 预测与冻结日股键不同')
    return data['score'].to_numpy()


def industry_for_days(dates):
    dates = sorted(set(map(str, dates)))
    manifest = w5.v4.read_json(REFERENCE/'manifest.json', INDUSTRY_SHA)
    if not manifest['complete'] or manifest['cutoff'] < dates[-1]:
        raise ContractError('已签收的申万一级参考未覆盖评价日期')
    snapshots = {row['snapshot_date']: row for row in manifest['files'] if row['kind'] == 'industry'}
    # 与已签收的因子引用规则一致，T-1 当天的快照等下一日才进入。
    previous = {day: max(stamp for stamp in snapshots
                         if stamp < (pd.Timestamp(day)-pd.Timedelta(days=1)).date().isoformat())
                for day in dates}
    series = {}
    for stamp in sorted(set(previous.values())):
        row = snapshots[stamp]
        frame = w5.v4.sources.read_frame(dict(row, path=str(REFERENCE/row['path'])),
                                         columns=['code', 'industry', 'mode'])
        if not frame['mode'].isin(['historical', 'missing']).all() or frame['code'].duplicated().any():
            raise ContractError('申万快照包含非历史分类或重复证券')
        series[stamp] = frame.set_index('code')['industry']
    return {day: series[previous[day]] for day in dates}, previous


def industry_and_size(dates):
    dates = sorted(set(map(str, dates)))
    industry, previous = industry_for_days(dates)
    sources = w5.v4.sources
    l1 = w5.v4.read_json(sources.L1_ROOT/'manifest.json', sources.L1_MANIFEST_SHA)
    if not l1['complete'] or not set(dates).issubset(l1['days']):
        raise ContractError('签收 L1 未覆盖市值计算')
    l1 = dict(l1, days=[d for d in l1['days'] if d <= dates[-1]],
              files=[r for r in l1['files'] if r['month'] <= dates[-1][:7]])
    caps, receipt = capitalization(dict(l1_manifest=l1, features={'dates': dates}))
    return industry, caps, dict(
        industry_manifest_sha256=INDUSTRY_SHA, snapshots=previous, cap=receipt,
        method='raw ensemble score OLS on Shenwan L1 indicators and log lagged float A market cap')


def neutralized_scores(block, scores, industry, cap):
    codes = block.stock_codes
    industries = industry.reindex(codes)
    sizes = cap.reindex(codes).to_numpy(dtype=float)
    valid = industries.notna().to_numpy() & np.isfinite(sizes) & (sizes > 0.)
    if valid.sum() < 3:
        raise ContractError(f'{block.trade_date} 行业、市值完整记录不足')
    # 全套行业虚拟变量已包含常数空间。
    design = np.column_stack((pd.get_dummies(industries[valid]).to_numpy(dtype=float),
                              np.log(sizes[valid])))
    residual = _residualise(np.asarray(scores, dtype=float)[valid], design)
    values = {name: getattr(block, name)[valid] for name in
              ('stock_codes', 'raw_return', 'short_return', 'mid_return', 'no_long', 'no_short')}
    return SimpleNamespace(**values, trade_date=block.trade_date, size=int(valid.sum())), residual


def split_scores(scores, blocks):
    return np.split(scores, np.cumsum([b.size for b in blocks])[:-1])


def score_report(blocks, scores, subsets, *, controls=None):
    rows, _ = evaluate_checkpoint({'family': 'regression'}, scores, blocks, subsets=subsets)
    result = dict(days=len(blocks), metrics=checkpoint_summary(rows))
    if controls is not None:
        industries, caps, _ = controls
        neutral = [neutralized_scores(b, score, industries[str(b.trade_date)], caps.loc[str(b.trade_date)])
                   for b, score in zip(blocks, scores, strict=True)]
        neutral_blocks, residuals = zip(*neutral, strict=True)
        totals, _ = evaluate_checkpoint({'family': 'regression'}, residuals, neutral_blocks, subsets=subsets)
        result['neutralized'] = [r for r in checkpoint_summary(totals) if r['strategy'] in ('L', 'A')]
        result['neutralization_coverage'] = dict(
            eligible=sum(b.size for b in blocks), complete=sum(b.size for b in neutral_blocks),
            days=len(neutral_blocks))
    return result


def l5(metrics):
    return next(r for r in metrics if (r['subset'], r['strategy'], r['q']) == ('all', 'L', .05))


def development_report(store, members, data, folds, subsets, check, *, expected_replay_rows=None):
    oof = store.read('oof.json')
    jobs = list(run.member_jobs(members, data, folds, subsets))
    received = {r['id']: r for r in oof['receipts']}
    if (oof['status'] != 'complete' or oof['members_hash'] != logical_hash(members)
            or len(received) != len(oof['receipts']) or set(received) != {j['id'] for j in jobs}):
        raise ContractError('T3 缺少完整签收的 OOF 或原种子对照')
    if expected_replay_rows is None:
        replay_valid = sum(r['replay_rows'] == 15*36 for r in received.values()) == 10
    else:
        replay_valid = all(received[j['id']]['replay_rows'] == (
            expected_replay_rows(j) if j['seed'] == run.SEEDS[0] else None) for j in jobs)
    if not replay_valid:
        raise ContractError('T3 原种子逐折累计量覆盖不同')
    days = [str(d) for f in folds for d in f.validation_dates]
    controls = industry_and_size(days)
    results = {}
    for horizon in w5.HORIZONS:
        check_time(check)
        blocks = [data[horizon][d] for d in days]
        keys = keys_for_blocks(blocks)
        current = [j for j in jobs if j['horizon'] == horizon]
        with ThreadPoolExecutor(max_workers=4) as pool:
            predictions = list(pool.map(lambda j: read_oof(received[j['id']], keys), current))
        ensemble = np.mean(predictions, axis=0, dtype=np.float64)
        members_results = []
        for job in current:
            check_time(check)
            receipt = received[job['id']]
            record = receipt['totals']
            records = w5.v4.read_json(Path(record['path']), record['sha256'])
            legs = records.get('daily_legs') if isinstance(records, dict) else None
            if legs is not None:
                records = records['records']
            metrics = checkpoint_summary(records)
            members_results.append(dict(id=job['id'], tree_id=job['member']['tree_id'],
                iteration=job['fixed_rounds'], seed=job['seed'], metrics=metrics,
                **({'daily_legs_source': record} if legs is not None else {})))
        spread = {}
        for member in members['members'][horizon]:
            scores = [l5(r['metrics']) for r in members_results if r['tree_id'] == member['tree_id']]
            spread[member['tree_id']] = dict(seed_sd_bp=float(np.std([r['mean_bp'] for r in scores], ddof=1)),
                w5_se_bp=member['se_bp'], se_bp_by_seed=[standard_errors(r)['mean_bp'] for r in scores])
        results[horizon] = dict(ensemble=score_report(blocks, split_scores(ensemble, blocks),
            subsets, controls=controls), models=members_results, seed_spread=spread)
    return dict(status='complete', members_hash=logical_hash(members), oof_hash=logical_hash(oof),
        days=len(days), controls=controls[2], horizons=results)
