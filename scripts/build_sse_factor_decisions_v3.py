"""合并已验收G0及G1定义登记，保持356列原始顺序与证据身份。"""
from __future__ import annotations

from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'因子/algobench/src'))
from algobench.sse_visible_definitions import g0_definition, g1_definition
from algobench.visible_factor_contract import dependency_groups

REPORTS = ROOT/'reports/2026-10'
EVIDENCE = REPORTS/'2026-10-16-sse-visible-factor-evidence'
OUTPUT = REPORTS/'2026-10-16-sse-factor-decisions-v3.csv'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_verified(name, expected):
    path = REPORTS/name
    if sha(path) != expected:
        raise ValueError(f'registration receipt hash differs: {name}')
    return pd.read_csv(path,keep_default_na=False)


def main():
    static_path = REPORTS/'2026-10-16-sse-factor-static-dependencies.csv'
    source = pd.read_csv(static_path,keep_default_na=False)
    g0_receipt = json.loads((EVIDENCE/'G0-registration-validation.json').read_bytes())
    g1_receipt = json.loads((EVIDENCE/'G1-registration-validation.json').read_bytes())
    if not g0_receipt['static_sha256'] == g1_receipt['static_sha256'] == sha(static_path):
        raise ValueError('static source identity differs')
    g0 = read_verified('2026-10-16-sse-visible-g0-register.csv',g0_receipt['register_sha256'])
    g1 = read_verified('2026-10-16-sse-visible-g1-definitions.csv',g1_receipt['g1_sha256'])
    union = read_verified('2026-10-16-sse-visible-union-members.csv',g1_receipt['union_sha256'])
    definitions = pd.concat([g0,g1],ignore_index=True).fillna('')
    if len(definitions) != 356 or definitions.column.duplicated().any() or source.column.duplicated().any():
        raise ValueError('356-column inventory is not unique')
    if set(source.column) != set(definitions.column):
        raise ValueError('source and registered inventories differ')
    by_column = definitions.set_index('column').to_dict('index')
    groups = dependency_groups(source)
    rows = []
    for index, original in enumerate(source.to_dict('records')):
        definition = dict(column=original['column'],**by_column[original['column']])
        group = groups.iloc[index]
        expected = (g0_definition if group=='G0' else g1_definition)(original)
        if any(definition[key] != expected[key] for key in ('P_group','registration_identity','visible_definition','decision','parameter_contract')):
            raise ValueError(f'signed definition has changed: {original["column"]}')
        row = dict(column=original['column'],P_group=group,bank=original['bank'],family=original['family'],
            logical_factor=original['logical_factor'],direction=original['direction'])
        row.update(definition)
        for name in ('numerator_definition','population_definition','denominator_definition','weight_definition',
                     'numerator_sources','population_sources','denominator_sources','weight_sources'):
            row['source_'+name] = original[name]
        if group == 'G0':
            row['szse_difference_status']='已测：2026-06-30，2887个合格股票日，仅作定义差记录'
        row['sse_production_enabled'] = False
        row['original_G1_invariance_claimed'] = False
        row['needs_user_decision'] = False
        rows.append(row)
    identities = {r['column']:r['registration_identity'] for r in rows}
    if len(union)!=63 or union.member.duplicated().any() or set(union.family)!=set('LPCR'):
        raise ValueError('visible union coverage is incomplete')
    for member in union.to_dict('records'):
        for side in ('buy','sell'):
            if member[side+'_registration_identity'] != identities[member[side+'_column']]:
                raise ValueError(f'union directional identity mismatch: {member["member"]}')
    decisions = Counter(r['decision'] for r in rows)
    if decisions != {'可见口径精确':80,'重新设计':270,'停用':6}:
        raise ValueError('unexpected admission decisions')
    frame = pd.DataFrame(rows)
    OUTPUT.write_bytes(frame.to_csv(index=False,lineterminator='\n').encode('utf-8-sig'))
    restored = pd.read_csv(OUTPUT,keep_default_na=False)
    if list(restored.column) != list(source.column) or restored.registration_identity.nunique()!=356:
        raise ValueError('CSV roundtrip changed inventory or identities')
    result = dict(schema='sse-factor-decisions-v3-validation-v1', columns=len(rows),
        P_groups=dict(Counter(r['P_group'] for r in rows)),decisions=dict(decisions),
        unique_registration_identities=356,source_order_preserved=True,
        G0_perturbation_stock_days=50,G0_mismatched_columns=0,G0_szse_difference_stock_days=2887,
        G1_original_invariance_claims=0,G1_redesigned_definitions=270,disabled_columns=[r['column'] for r in rows if r['decision']=='停用'],
        union_members=63,union_families=4,union_member_conclusions=union.conclusion.value_counts().to_dict(),
        unresolved_user_decisions=0,G1_numeric_computation=False,sse_production_enabled=False,
        frozen_szse_panels_modified=False,CSV_sha256=sha(OUTPUT),
        source_static_sha256=sha(static_path),G0_register_sha256=g0_receipt['register_sha256'],
        G1_definitions_sha256=g1_receipt['g1_sha256'],union_members_sha256=g1_receipt['union_sha256'])
    (EVIDENCE/'v3-validation.json').write_bytes((json.dumps(result,ensure_ascii=False,indent=2)+'\n').encode())
    print(json.dumps(result,ensure_ascii=False))


if __name__ == '__main__':
    main()
