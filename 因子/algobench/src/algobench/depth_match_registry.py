"""Frozen depth-match definitions and their research identity."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml

NAMES = (
    'dm01_exact', 'dm02_confirmed', 'dm03_price_room', 'dm04_price_cap',
    'dm05_lot_floor', 'dm06_soft_under', 'dm07_fresh_match',
    'dm08_adaptive_repeat', 'dm09_two_level', 'dm10_excess_cancel',
    'dm11_recent', 'dm12_persistent',
)
TITLES = ('提交量精确匹配一档', '执行确认的一档匹配', '价格允许第二档',
          '价格封顶第一档', '百股网格匹配', '一档以下软匹配', '新深度匹配',
          '相邻变数量匹配', '两档累计量匹配', '超额提交后撤余量', '近期匹配', '持续匹配')
FORMULAS = (
    'A and Q == D1', 'dm01 and E', 'dm01 and R2', 'dm01 and B1',
    'A and D1 >= 100 and Q == (D1 // 100) * 100',
    'A * I(Q<=D1) * max(0, 1-(D1-Q)/(0.01*D1))',
    'dm01 and D1_now != D1_lag and p1_now == p1_lag',
    'dm01 and adjacent_marketable_dm01 and gap<=1000ms and Q!=previous_Q',
    'A and R2 and D2>0 and Q == D1+D2',
    'Q>D1 and A and B1 and E and full_remainder_cancel<=100ms and no_passive_trade',
    'dm01 * 2**(-(09:35-t_submit)/60s)', 'C/N * (-sum(p_m*log(p_m))/log(5))',
)
DEPENDENCIES = (
    ['submit', 'book'], ['submit', 'book', 'initial_execution'],
    ['submit', 'book', 'second_price'], ['submit', 'book', 'second_price'],
    ['submit', 'book'], ['submit', 'book'], ['submit', 'book', 'strict_lag'],
    ['submit', 'book', 'adjacent_order'], ['submit', 'book', 'second_depth'],
    ['submit', 'book', 'initial_execution', 'remainder_cancel'],
    ['submit', 'book'], ['submit', 'book'],
)
PARAMETERS = dict(quantity_grid=100, soft_under_tolerance=0.01, depth_lag_ms=1000,
                  repeat_gap_ms=1000, excess_cancel_ms=100, recency_half_life_ms=60000,
                  persistence_bin_ms=60000)
MISSING_POLICY = 'observed_evidence_over_all_orders_side_all_unknown_nan'


def depth_match_columns() -> tuple[str, ...]:
    return tuple(f'{name}_{side}' for name in NAMES for side in ('buy', 'sell'))


def parse_depth_match_column(column: str) -> tuple[str, str]:
    name, _, side = column.rpartition('_')
    if name not in NAMES or side not in ('buy', 'sell'):
        raise ValueError(f'unknown depth-match column: {column}')
    return name, side


def render_depth_match_column(name: str, side: str) -> str:
    column = f'{name}_{side}'
    parse_depth_match_column(column)
    return column


def depth_match_contract(*, historical=False) -> dict:
    base = dict(schema_version='open5m-depth-match-v1', formula_version='dm-v1',
                factor_count=24, directions=['buy', 'sell'],
                denominator=('all_valid_deduplicated_new_orders' if historical else 'v6_executed_or_displayed_orders'),
                window={'start': '09:30:00', 'end_exclusive': '09:35:00'},
                timezone='Asia/Shanghai', parameters=dict(PARAMETERS),
                missing_policy=MISSING_POLICY)
    base['columns'] = list(depth_match_columns())
    if not historical:
        base.update(schema_version='open5m-depth-match-v2', formula_version='dm-v2-economic-domain')
    base['specs'] = [dict(name=name, side=side, title=TITLES[i], formula=FORMULAS[i],
                         formula_version=base['formula_version'], denominator=base['denominator'],
                         window=dict(base['window']), parameters=dict(PARAMETERS),
                         observable_dependencies=list(DEPENDENCIES[i]))
                     for i, name in enumerate(NAMES) for side in ('buy', 'sell')]
    return base


def stable_hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def depth_match_registry_hash(contract: dict | None = None) -> str:
    return stable_hash(depth_match_contract() if contract is None else contract)


def load_depth_match_config(path: str | Path) -> dict:
    raw = yaml.safe_load(Path(path).read_text(encoding='utf-8'))
    contract = depth_match_contract()
    for key in ('schema_version', 'factor_count', 'directions', 'denominator',
                'window', 'parameters', 'missing_policy'):
        if raw.get(key) != contract[key]:
            raise ValueError(f'depth-match frozen contract differs: {key}')
    if raw.get('date_range') != dict(start='2024-01-01', end='2026-06-30', expected_trading_days=601):
        raise ValueError('date range differs')
    if raw.get('benchmark') != dict(date='2026-04-01', wall_seconds_limit=30.0, runs_required=1):
        raise ValueError('benchmark differs')
    if raw['runtime']['memory_max'] != '100G':
        raise ValueError('memory_max must be 100G')
    return raw
