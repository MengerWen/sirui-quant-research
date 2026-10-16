"""登记G1三值分支和270列v2定义，保留v1的全部原文件。"""
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / '因子/algobench/src'))
from algobench.sse_visible_g1_v2 import branch_inventory, definition_v2, VERSION


def build():
    report = ROOT / 'reports/2026-10'
    source = pd.read_csv(report/'2026-10-16-sse-factor-static-dependencies.csv').fillna('')
    v1 = pd.read_csv(report/'2026-10-16-sse-visible-g1-definitions.csv').fillna('').set_index('column').to_dict('index')
    inventory = branch_inventory()
    branch_rows = [dict(member=name, **asdict(branch)) for name, branches in inventory.items() for branch in branches]
    digest = hashlib.sha256(json.dumps(branch_rows, ensure_ascii=False, sort_keys=True,
        separators=(',', ':')).encode()).hexdigest()
    rows = [definition_v2(row, v1=v1[row['column']], union_sha256=digest)
        for row in source.to_dict('records') if row['column'] in v1 and v1[row['column']]['decision'] != '停用']
    if len(rows) != len({r['column'] for r in rows}) or len(rows) != 270:
        raise ValueError('expected 270 unique active G1 definitions')
    if len({r['definition_sha256'] for r in rows}) != 270:
        raise ValueError('column definitions must bind distinct directional identities')
    return branch_rows, rows


def main():
    branches, rows = build()
    report = ROOT/'reports/2026-10'
    for name, values in [('sse-visible-g1-v2-branches', branches), ('sse-visible-g1-v2-definitions', rows)]:
        (report/f'2026-10-16-{name}.csv').write_bytes(pd.DataFrame(values).to_csv(index=False,
            lineterminator='\n').encode('utf-8-sig'))
    print(json.dumps(dict(version=VERSION, members=len({r['member'] for r in branches}),
        branches=len(branches), active_columns=len(rows)), ensure_ascii=False))


if __name__ == '__main__':
    main()
