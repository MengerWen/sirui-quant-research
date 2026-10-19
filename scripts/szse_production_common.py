"""三日回放复核的固定范围、精确比较与有界结果复用。"""
from __future__ import annotations

from collections import Counter
from copy import copy
from dataclasses import replace
import hashlib
import json
import subprocess
from pathlib import Path
import time

import numpy as np
import pandas as pd

# 从当前检出直接启动，优先使用此检出的业务包。
import sys as _sys
from pathlib import Path as _Path
_sys.path.insert(0, str(_Path(__file__).resolve().parents[1] / "因子/algobench/src"))
from algobench.audits.server_inputs import ROOT, OLD, load_raw, sha, universe
from algobench.audits.visible_factors import read_receipt, save_receipt
from quantify_szse_replay_factors import column_inventory
from summarize_szse_replay_factors import load_records, comparison_rows
from algobench.audits.visibility_reuse import LEGACY, PARAMETERS, matching_resources
from algobench.replay_options import ReplayOptions, LIMIT_EPISODES_REPLAY, MATCHING_EPISODES_REPLAY

DATES = ('2024-07-08', '2025-06-30', '2026-06-30')
VARIANTS = dict(original=ReplayOptions(), A=ReplayOptions(LIMIT_EPISODES_REPLAY),
    AC=ReplayOptions(MATCHING_EPISODES_REPLAY), ACB=ReplayOptions(MATCHING_EPISODES_REPLAY, True),
    B=ReplayOptions(post_event_hold=True))
RUN = Path('/home/wenjie/hdd-store/outputs/sirui/szse-replay-production-multiday-20261018')
HOT = Path('/tmp/wenjie-szse-production-20261018')
AUDIT = Path('/home/wenjie/hdd-store/outputs/sirui/szse-replay-rule-verification-20261017')
HISTORY = Path('/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02')
IMPORTED = Path('/home/wenjie/hdd-store/outputs/sirui/imported/wangly')


def scientific_code_identity(revision='HEAD'):
    """用已提交的因子、逐笔转换、盘口及注册表树绑定可复用数值。"""
    payload = subprocess.check_output(['git', '-c', 'core.quotepath=false', 'ls-tree', '-r', revision, '--',
        '因子/algobench/src/algobench', '因子/lowlat/src', 'lv2_snapshot_workspace/src',
        'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml',
        '因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml'])
    if not payload:
        raise ValueError('scientific source tree is unavailable')
    return hashlib.sha256(payload).hexdigest()


def verify_prior_identity(prior, current, *, producer_code_identity):
    old = {key: value for key, value in prior.items() if key != 'scientific_code_sha256'}
    new = {key: value for key, value in current.items() if key != 'scientific_code_sha256'}
    source = prior.get('scientific_code_sha256', producer_code_identity)
    if old != new or source != current['scientific_code_sha256']:
        raise ValueError('accepted production sample scientific identity differs')


def execution_contract(inventory):
    return dict(columns_manifest=inventory, scientific_code_sha256=scientific_code_identity(),
        parameters_sha256=sha(PARAMETERS),
        replay_options={name: value.metadata() for name, value in VARIANTS.items()})


def accepted_review(day, contract, columns, frozen):
    """核对签收结果后直接续用，不依赖已到期的输入或编译暂存。"""
    path = RUN/f'{day}-review.json.gz'
    if not path.exists():
        return None
    review = read_receipt(path)
    if review.get('status') != 'complete' or review.get('date') != day:
        raise ValueError('existing day review is not accepted; inspect it before another run')
    for reference in [review['factor_receipt'], review['comparison_receipt']]:
        if sha(reference['path']) != reference['sha256']:
            raise ValueError('accepted result checksum differs; recomputation is disabled')
    factor = read_receipt(review['factor_receipt']['path'])
    if (factor.get('status') != 'passed' or factor.get('date') != day
            or any(factor['identity'].get(key) != value for key, value in contract.items())
            or tuple(factor['columns']) != tuple(columns) or tuple(factor['frozen_columns']) != tuple(frozen)):
        raise ValueError('accepted result scientific contract differs; recomputation is disabled')
    records = load_records(factor)
    diagnostics = load_records(dict(parts=review['diagnostics_parts']))
    if len(records) != factor['stocks'] or len(records) != factor['source_stocks']:
        raise ValueError('accepted result stock coverage differs')
    if set(records) != set(diagnostics):
        raise ValueError('accepted diagnostic stock coverage differs')
    comparison = read_receipt(review['comparison_receipt']['path'])
    if (review['frozen_mismatch_stocks'] != factor['frozen_mismatch_stocks']
            or review['factor_comparison_valid'] != (not factor['frozen_mismatch_stocks'])
            or comparison['valid'] != review['factor_comparison_valid']):
        raise ValueError('accepted result baseline status differs')
    return dict(status='reused_complete_review', date=day, stocks=len(records),
        factor_comparison_valid=review['factor_comparison_valid'],
        review=dict(path=str(path), sha256=sha(path)))


def numeric_comparison(actual, expected, columns):
    a, b = np.asarray(actual, float), np.asarray(expected, float)
    finite = np.isfinite(a) & np.isfinite(b)
    equal = (np.isnan(a) & np.isnan(b)) | (finite & np.isclose(a, b, rtol=1e-10, atol=1e-12))
    return dict(passed=bool(equal.all()), compared=len(a),
        missing_changes=int(np.count_nonzero(np.isfinite(a) != np.isfinite(b))),
        different_columns=[column for column, ok in zip(columns, equal) if not ok],
        maximum_absolute_error=float(np.max(np.abs(a[finite]-b[finite]))) if finite.any() else None)


def assert_state_values(actual, expected, *, label):
    try:
        pd.testing.assert_frame_equal(actual, expected, check_exact=True, check_dtype=True)
    except AssertionError:
        differences = [name for name in actual if name not in expected or not actual[name].equals(expected[name])]
        raise ValueError(f'{label} exact state parity differs: {differences}') from None


def frozen_reference(day, columns, frozen):
    old = HISTORY / f'panel_win0930_0935/shards/date={day}.parquet'
    paths = [old]
    paths.extend(IMPORTED / 'open5m-cancel-phase-directions/cancel-phase-bs-63e21702470e-20260909T033315Z'
        / side / f'panel/days/{day}/factors.parquet' for side in ('buy', 'sell'))
    paths.append(IMPORTED / f'open5m-depth-match/20260908T100452Z-full-history-i01-147ab55/panel/days/{day}/factors.parquet')
    absent = [str(path) for path in paths if not path.exists()]
    if absent:
        return None, dict(status='frozen_panel_unavailable', absent=absent)
    frames = []
    for i, path in enumerate(paths):
        frame = pd.read_parquet(path)
        frame['code'] = frame.code.astype(str).str.zfill(6)
        frame = frame.set_index('code')
        if i in (1, 2):
            side = ('buy', 'sell')[i-1]
            frame = frame.rename(columns={c: c+f'__side_{side}' for c in frame if c.startswith('cph')})
        frames.append(frame[[c for c in frozen if c in frame]])
    combined = pd.concat(frames, axis=1).reindex(frames[0].index)
    missing = set(frozen)-set(combined)
    if missing:
        raise ValueError('frozen panel missing registered columns: '+str(sorted(missing)))
    return combined[list(frozen)], dict(status='available', stocks=len(combined),
        sources=[dict(path=str(path), sha256=sha(path), bytes=path.stat().st_size) for path in paths])


def build_engine(day, options=ReplayOptions()):
    from algobench.formal_panel import _cached_engine
    from algobench.formal_evaluation_specs import load_formal_evaluation_specs
    from algobench.formal_engine import load_frozen_gate_bundle
    window = load_formal_evaluation_specs(ROOT/'因子/algobench/configs/formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml').factor_windows['open5m_v1']
    gate = load_frozen_gate_bundle(PARAMETERS, window_spec=window)
    output_root = LEGACY/'orig-2026-06-30' if day == '2026-06-30' else HISTORY
    original = _cached_engine(str(output_root), str(ROOT/'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml'),
        str(PARAMETERS), 'evaluation', 'sufficient', 'stream', 'fused', 'optimized', window, False,
        gate.gate.pair_horizon_seconds, gate.gate.event_horizon, gate.gate.quantity_gate_fraction,
        gate.gate.limit_price_gate_ticks, gate.gate.response_lookback_seconds, gate.bundle_sha256)
    engine = copy(original)
    engine.config = replace(original.config, replay_options=options)
    return engine


def f40_resources(day, code):
    from algobench.formal_f40_execution import F40Execution
    from algobench.formal_f40_cache import F40MatchingMemo
    memo = F40MatchingMemo()
    if day == '2026-06-30':
        resources, _ = matching_resources(LEGACY/f'orig-{day}', code)
        return replace(resources, candidate_memory_bytes=1024**3, cache_entries=dict(resources.cache_entries), matching_memo=memo)
    return F40Execution(stock=f'{day}/{code}', candidate_memory_bytes=1024**3, matching_memo=memo)


def read_audit_values():
    result = {}
    sources = []
    for filename in ('baseline-full-r02.json.gz', 'impact-full-r02.json.gz'):
        path = AUDIT/filename
        receipt = read_receipt(path)
        if tuple(receipt['columns']) != column_inventory()[0]:
            raise ValueError('accepted audit column order differs from the production inventory')
        records = load_records(receipt)
        for code, row in records.items():
            result.setdefault(code, {}).update(row['values'])
        sources.append(dict(path=str(path), sha256=sha(path), columns=receipt.get('columns')))
    return result, sources


def stratified_sample(raw, count=30):
    """两板块分别覆盖低、中、高活跃，身份不依赖并行完成顺序。"""
    chosen = []
    for chinext in (False, True):
        codes = sorted((c for c in raw if c.startswith('3') == chinext and any(len(frame) for frame in raw[c])),
            key=lambda c: (sum(len(f) for f in raw[c]), c))
        if not codes:
            continue
        for section in np.array_split(np.asarray(codes, object), 3):
            if len(section):
                positions = np.linspace(0, len(section)-1, min(5, len(section))).round().astype(int)
                chosen.extend(section[positions].tolist())
    return sorted(dict.fromkeys(chosen))[:count]


def factor_comparisons(records, columns, frozen):
    mapping = {row['code']: row for row in records}
    gaps = {row['code'] for row in records if row.get('unknown_trade_references', 0)}
    static = pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-static-dependencies.csv').set_index('column')
    return comparison_rows(mapping, mapping, columns, frozen, static, gaps)


def aggregate_rules(records):
    output = dict(versions={}, continuity=Counter(), closures=Counter(), unknown_stocks=[])
    for row in records:
        output['closures'].update(row.get('closure', {}))
        if row.get('unknown_trade_references'):
            output['unknown_stocks'].append(row['code'])
        for group in (row.get('continuity') or {}).get('groups', []):
            for name in ('active_orders', 'trade_messages', 'first_adjacent', 'internally_adjacent', 'same_time', 'invalid_blocks'):
                output['continuity'][name] += group[name]
        for name, block in (row.get('snapshot') or {}).get('validation', {}).items():
            counts = output['versions'].setdefault(name, Counter())
            counts.update(block['counts'])
            for key in ('conservation_violations', 'source_orders', 'source_quantity', 'traded_legs_quantity',
                        'cancelled_quantity', 'final_resting_quantity', 'final_unrested_quantity', 'missing_refs'):
                counts[key] += block[key]
    candidates = output['closures'].get('terminal_candidates', 0)
    output['closure_rate'] = output['closures'].get('terminal_closed', 0)/candidates if candidates else None
    return output
