"""Expand the frozen factor definitions and record deterministic SSE decisions."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import inspect
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '因子/algobench/src'))

from algobench.cancel_phase_registry import expand_cancel_phase_specs, render_cancel_phase_column
from algobench.depth_match_registry import depth_match_contract
from algobench.formal_preregister_loader import load_count_proxy_registry, load_preregister_document
from algobench.formal_scorers import build_formal_scorer_registry

REGISTRY = ROOT / 'PLAN/factor_preregister_intraday_open5m_raw_bank_v5.yaml'
REL = '因子/algobench/src/algobench/'
POPULATION_REASON = ('全部有效新委托分母无法由沪市行情唯一认证：零成交即撤订单可能完全不发布；'
                     '不能将可见逻辑委托数静默替代全部原始新委托数。')
POPULATION_DESIGN = ('另设沪市可观测委托域与独立列名；逐项证明分子不依赖未知原始属性，'
                     '无法证明的分子分支排除或另立定义，同时公开新分母。')


def source_ref(function):
    path = Path(inspect.getsourcefile(function)).resolve()
    _, line = inspect.getsourcelines(function)
    return f'{path.relative_to(ROOT).as_posix()}:{line}'


def old_rows():
    registry = load_count_proxy_registry(REGISTRY)
    document = load_preregister_document(REGISTRY)
    records = {record['record_id']: record for record in document['records']}
    scorers = build_formal_scorer_registry()
    rows = []
    for entry in registry.manifest:
        if entry['factor_id'] not in registry.formal_factor_ids:
            continue
        family = entry['kind']
        row = dict(column=entry['factor_id'], bank='old', family=family,
                   logical_factor=entry['logical_factor_id'], direction=entry['projection'],
                   decision='重新设计', certification='原定义不认证；尚未发布新沪市因子',
                   denominator=entry['denominator'], reason=POPULATION_REASON,
                   proposed_definition=POPULATION_DESIGN,
                   formula='', clock='', sequence='', input_contract='', source='')
        if family == 'base_scorer_projection':
            record = records[entry['source_record_id']]
            registration = scorers[record['base_logic']]
            row.update(formula=record['logic'], clock=record['clock'], sequence=record['sequence'],
                       input_contract=';'.join(record['dependencies']), source=source_ref(registration.scorer))
        elif family == 'continuous_consensus':
            row.update(formula=entry['definition'], clock='继承全部入选底层评分核',
                       input_contract='底层评分;连续共识合成;全部新委托分母', source=REL+'formal_consensus.py')
        elif family in ('order_context_interaction', 'window_state_interaction'):
            row.update(formula='algo_union × '+entry['context'], clock='继承底层评分核；上下文使用事件前态/窗口状态',
                       input_contract=entry['context']+';algo_union;全部新委托分母', source=REL+'formal_contexts.py')
            if entry['context'] == 'z06_trade_price_concentration':
                row['reason'] += ' 成交价集中度本身来自实际成交价，不以隐藏原始限价为输入；仍受共识权重和分母限制。'
                row['source'] += ':618'
        elif family == 'algorithm_purpose':
            row.update(formula=entry['component_id'], clock='继承底层评分核及各机制的时间窗口',
                       input_contract='algo_union;机制分支;'+entry['component_id']+';全部新委托分母',
                       source=REL+'algorithm_purpose_factors.py:212')
        else:
            raise ValueError(f'unreviewed factor family: {family}')
        rows.append(row)
    if len(rows) != len(registry.formal_factor_ids):
        raise ValueError('old-bank manifest coverage differs')
    return rows, list(registry.diagnostic_factor_ids)


def phase_rows():
    rows = []
    for side in ('buy', 'sell'):
        for spec in expand_cancel_phase_specs():
            all_orders = spec.denominator == 'all_orders_squared'
            rows.append(dict(column=render_cancel_phase_column(spec)+'__side_'+side, bank='cancel_phase',
                             family=spec.family_id, logical_factor=spec.family_id.split('_')[0], direction=side,
                             decision='重新设计' if all_orders else '原样保留',
                             certification=('原定义不认证；尚未发布新沪市因子' if all_orders else
                                            '定义可保留；逐股票日仍须通过数据与提交时间资格检查'),
                             denominator=spec.denominator,
                             reason=(POPULATION_REASON if all_orders else
                                     '只使用已挂单订单在提交后[1s,10s)的公开撤单时差及事件/跨周期/跨订单归一；'
                                     '零成交即撤及初始即时撤余年龄为零，不进入该事件集合。'),
                             proposed_definition=('将注意力分母另立为可观测逻辑委托数平方，独立命名和验证。'
                                                  if all_orders else '保持原公式、[1s,10s)年龄范围、方向和核参数。'),
                             formula=f'{spec.family_id}; period_ms={spec.period_ms}; kernel={spec.kernel}',
                             clock='源业务时间之差；10ms离散格；500/1000ms周期', sequence='仅用于身份与事件排序，不作为距离核',
                             input_contract='公开撤单;可证明提交时间;同日同通道订单身份;严格时间截止',
                             source=REL+'cancel_phase_factors.py:201;'+REL+'cancel_phase_factors.py:338'))
    return rows


def depth_rows():
    reasons = {
        'dm01_exact': 'Q==D1使用原始提交量；部分纯成交订单存在未公开即时撤余，Q只能有下界。',
        'dm02_confirmed': '执行确认E可从成交和严格前态核对，但原定义仍包含dm01的原始Q资格。',
        'dm03_price_room': '原始限价能否达到第二档在可行集内可变；不预测价格、不用成交极值冒充限价。',
        'dm04_price_cap': '原始限价是否封顶第一档在可行集内可变；第一档成交不能证明限价封顶。',
        'dm05_lot_floor': '百股网格条件作用于原始Q；可见成交量不等于所有订单的原始Q。',
        'dm06_soft_under': 'Q<=D1及其连续软权重会随未公开即时撤余改变。',
        'dm07_fresh_match': '严格1s滞后深度可以复用；匹配资格仍继承dm01的原始Q。',
        'dm08_adaptive_repeat': '相邻可成交订单及前后原始Q可能受不可见零成交即撤订单影响。',
        'dm09_two_level': 'Q==D1+D2及R2同时需要原始提交量和到达第二档的价格资格。',
        'dm10_excess_cancel': 'Q>D1、B1和完整撤余共同依赖原始提交量、原始限价及撤余完整性。',
        'dm11_recent': '60s衰减使用源提交时间，可以复用；匹配资格仍继承dm01的原始Q。',
        'dm12_persistent': '每分钟匹配计数继承dm01资格，C/N中的全部新委托N无法认证。',
    }
    rows = []
    for spec in depth_match_contract()['specs']:
        stopped = spec['name'] in ('dm03_price_room', 'dm04_price_cap')
        rows.append(dict(column=f"{spec['name']}_{spec['side']}", bank='depth_match', family=spec['name'],
                         logical_factor=spec['name'].split('_')[0], direction=spec['side'],
                         decision='停用' if stopped else '重新设计',
                         certification='原定义不认证；未接入沪市正式因子', denominator=spec['denominator'],
                         reason=reasons[spec['name']]+' '+POPULATION_REASON,
                         proposed_definition=('停用该原始限价信号；不以价格下界或模型填补。' if stopped else
                                              '改为可证明的可见成交/挂单行为与明确可观测分母，独立命名；不直接筛掉未知后沿用原列名。'),
                         formula=spec['formula'], clock='源业务时间；1s前态/邻单、100ms撤余、60s衰减按具体公式',
                         sequence='进场、初始撮合、残量归并及严格前态切点',
                         input_contract=';'.join(spec['observable_dependencies']),
                         source=REL+'depth_match_registry.py;'+REL+'depth_match_panel.py;'+REL+'sse_reconstruction.py:333'))
    return rows


def build():
    old, diagnostics = old_rows()
    rows = old + phase_rows() + depth_rows()
    columns = [row['column'] for row in rows]
    if len(columns) != len(set(columns)) or len(rows) != 356:
        raise ValueError('expected exactly 356 distinct formal factor columns')
    manifest = json.loads((ROOT / '因子/algobench/configs/szse_model328_feature_manifest_v1.json').read_text(encoding='utf-8'))
    selected = {(item['source'], item['original_column']) for item in manifest['features']}
    represented = set()
    for row in rows:
        if row['bank'] == 'cancel_phase':
            key = ('cancel_'+row['direction'], row['column'].removesuffix('__side_'+row['direction']))
        else:
            key = ('depth' if row['bank'] == 'depth_match' else row['bank'], row['column'])
        row['selected_in_frozen_328'] = key in selected
        if key in selected:
            represented.add(key)
    if represented != selected or len(selected) != 328:
        raise ValueError(f'frozen manifest coverage differs: {selected-represented}')
    return rows, diagnostics


def contract_input_files():
    """审计输入同时保留兼容入口与当前执行的预注册实现。"""
    return [REGISTRY, ROOT / (REL+'formal_scorers.py'), ROOT / (REL+'formal_aggregation.py'),
            ROOT / (REL+'cancel_phase_factors.py'), ROOT / (REL+'depth_match_registry.py'),
            ROOT / (REL+'formal_contexts.py'), ROOT / (REL+'algorithm_purpose_factors.py'),
            ROOT / (REL+'sse_reconstruction.py'), ROOT / (REL+'cancel_phase_registry.py'),
            ROOT / (REL+'formal_preregister_loader.py'), ROOT / (REL+'formal/preregister.py'),
            ROOT / '因子/algobench/configs/szse_model328_feature_manifest_v1.json', Path(__file__)]


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    rows, diagnostics = build()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    inputs = contract_input_files()
    summary = dict(schema='sse-deterministic-factor-contract-audit-v1', rows=len(rows),
                   decisions=dict(Counter(row['decision'] for row in rows)),
                   banks=dict(Counter(row['bank'] for row in rows)),
                   selected_in_frozen_328=sum(row['selected_in_frozen_328'] for row in rows),
                   diagnostic_columns_not_factors=diagnostics,
                   input_sha256={path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                                 for path in inputs})
    args.output.with_suffix('.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    main()
