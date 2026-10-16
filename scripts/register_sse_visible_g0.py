"""从已签收的扰动、单日定义差与年龄证据登记80个G0新身份。"""
from __future__ import annotations

from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '因子/algobench/src'))
from algobench.visible_factor_contract import dependency_groups
from algobench.sse_visible_definitions import g0_definition

REPORTS = ROOT / 'reports/2026-10'
EVIDENCE = REPORTS / '2026-10-16-sse-visible-factor-evidence'
STATIC = REPORTS / '2026-10-16-sse-factor-static-dependencies.csv'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_gzip(name):
    return json.loads(gzip.decompress((EVIDENCE / name).read_bytes()))


def main():
    frame = pd.read_csv(STATIC).fillna('')
    groups = dependency_groups(frame)
    sample = read_gzip('G0-sample.json.gz')
    difference = read_gzip('G0-difference.json.gz')
    ages = json.loads((EVIDENCE / 'cancel-ages.json').read_bytes())
    if sample['status'] != 'passed' or sample['complete_stock_days'] != 50 or sample['mismatched_columns'] or sample['failures']:
        raise ValueError('G0 legal P perturbation has not passed')
    if difference['status'] != 'passed' or difference['failures']:
        raise ValueError('full eligible single-day definition comparison incomplete')
    if ages['totals']['R_a'] != 150 or ages['totals']['zero_age'] != 150:
        raise ValueError('automatic remainder cancellation age has not been certified zero')
    if ages['sources'] != difference['sources']:
        raise ValueError('age and factor audits have different certified source manifests')
    candidates = frame.loc[groups.eq('G0')]
    if len(candidates) != 80 or set(candidates.column) != set(sample['columns']) or sample['fingerprint'] != difference['fingerprint']:
        raise ValueError('G0 inventory or scientific identity differs')
    metrics = {row['column']: row for row in difference['metrics']}
    rows = []
    for record in candidates.to_dict('records'):
        definition = g0_definition(record)
        metric = metrics[record['column']]
        index = sample['columns'].index(record['column'])
        values = [r['values'][index] for r in sample['records']]
        definition.update(P_perturbation='50股票日逐位一致；有限值位模式及缺失状态分别比较',
            perturbation_stock_days=50, perturbation_finite_stock_days=sum(v is not None for v in values),
            szse_difference_stock_days=difference['complete_stock_days'],
            szse_affected_stock_day_fraction=metric['affected_stock_day_fraction'],
            szse_p99=metric['p99'], szse_maximum=metric['maximum'], szse_maximum_code=metric['maximum_code'],
            szse_missing_changes=metric['missing_changes'], szse_scale=metric['scale'], szse_scale_rule=metric['scale_rule'],
            evidence='2026-10-16-sse-visible-factor-evidence/G0-sample.json.gz;2026-10-16-sse-visible-factor-evidence/G0-difference.json.gz;2026-10-16-sse-visible-factor-evidence/cancel-ages.json')
        rows.append(definition)
    target = REPORTS / '2026-10-16-sse-visible-g0-register.csv'
    target.write_bytes(pd.DataFrame(rows).to_csv(index=False, lineterminator='\n').encode('utf-8-sig'))
    static = frame.copy()
    static.insert(1, 'P_group', groups)
    static.insert(2, 'grouping_evidence', '四类静态来源及上游union传播')
    static.loc[static.column.str.startswith('f130_'), 'grouping_evidence'] = '1-U继承63成员P依赖；源表sources未显式展开'
    static_target = REPORTS / '2026-10-16-sse-visible-static-groups.csv'
    static_target.write_bytes(static.to_csv(index=False, lineterminator='\n').encode('utf-8-sig'))
    counts = Counter()
    for record in sample['records']:
        counts.update(record['endpoints']['counts'])
    result = dict(schema='sse-visible-g0-registration-validation-v1', columns=len(rows), groups=groups.value_counts().to_dict(),
        static_sha256=sha(STATIC), register_sha256=sha(target), static_groups_sha256=sha(static_target),
        sample_sha256=sha(EVIDENCE/'G0-sample.json.gz'), difference_sha256=sha(EVIDENCE/'G0-difference.json.gz'),
        ages_sha256=sha(EVIDENCE/'cancel-ages.json'), perturbation_counts=dict(counts),
        unique_registration_identities=len({r['registration_identity'] for r in rows}),
        frozen_szse_panels_modified=False, sse_production_enabled=False,
        evidence_code_revision=difference['code_revision'])
    (EVIDENCE/'G0-registration-validation.json').write_bytes((json.dumps(result, ensure_ascii=False, indent=2)+'\n').encode())
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
