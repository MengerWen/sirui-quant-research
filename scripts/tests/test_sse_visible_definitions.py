from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'因子/algobench/src'))
from algobench.visible_factor_contract import dependency_groups
from algobench.sse_visible_definitions import g0_definition
from algobench.sse_visible_definitions import g1_definition, visible_union_inventory


def test_every_G0_column_has_a_distinct_definition_registration():
    source = pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-static-dependencies.csv').fillna('')
    candidates = source.loc[dependency_groups(source).eq('G0')]
    result = [g0_definition(row) for row in candidates.to_dict('records')]
    assert len(result) == len({r['registration_identity'] for r in result}) == 80
    assert all(r['decision'] == '可见口径精确' and r['visible_definition'] for r in result)
    assert all(r['parameter_contract'] for r in result)
    assert all('纯成交单原始限价/类型未知' in r['common_contract'] for r in result)


def test_every_G1_column_has_an_explicit_visible_definition_or_disabled_status():
    source = pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-static-dependencies.csv').fillna('')
    candidates = source.loc[dependency_groups(source).eq('G1')]
    result = [g1_definition(row) for row in candidates.to_dict('records')]
    assert len(result) == len({r['registration_identity'] for r in result}) == 276
    assert sum(r['decision'] == '停用' for r in result) == 6
    assert sum(r['decision'] == '重新设计' for r in result) == 270
    assert all(r['visible_definition'] and r['removed_P_branch'] for r in result)
    assert not any(r['needs_user_decision'] for r in result)
    ratios = {r['column'].split('__')[0]:r for r in result if r['column'].startswith(('f131_','f132_','f133_'))}
    assert all('不除Nv' in r['visible_denominator'] for k,r in ratios.items() if not k.startswith('f132_'))
    assert all('≥0.8' in r['visible_denominator'] for k,r in ratios.items() if k.startswith('f132_'))


def test_visible_union_covers_all_original_members_in_four_families():
    inventory = visible_union_inventory()
    assert sum(len(v['retained']) for v in inventory.values()) == 63
    assert sum(len(v['removed']) for v in inventory.values()) == 0
    assert sum(len(v['G0_retained']) for v in inventory.values()) == 6
    assert sum(len(v['G1_visible']) for v in inventory.values()) == 57
    assert set(k for k,v in inventory.items() if v['retained']) == {'L','P','C','R'}
    assert not any('f02_' in name or 'f04_fastcancel_3s' in name for v in inventory.values() for name in v['retained'])


def test_consensus_keeps_family_breadth_second_and_third_family_meanings():
    source = pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-static-dependencies.csv').fillna('')
    records = {r['column'].split('_')[0]:g1_definition(r) for r in source.loc[
        source.column.str.startswith(('f55_','f56_','f57_'))].to_dict('records')}
    assert '/4' in records['f55']['visible_numerator']
    assert '第二强(L_v(i),P_v(i),C_v(i),R_v(i))' in records['f56']['visible_numerator']
    assert '第三强(L_v(i),P_v(i),C_v(i),R_v(i))' in records['f57']['visible_numerator']
    assert all(not r['needs_user_decision'] and r['registration_identity'] for r in records.values())
