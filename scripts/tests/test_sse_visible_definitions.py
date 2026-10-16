from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'因子/algobench/src'))
from algobench.visible_factor_contract import dependency_groups
from algobench.sse_visible_definitions import g0_definition


def test_every_G0_column_has_a_distinct_definition_registration():
    source = pd.read_csv(ROOT/'reports/2026-10/2026-10-16-sse-factor-static-dependencies.csv').fillna('')
    candidates = source.loc[dependency_groups(source).eq('G0')]
    result = [g0_definition(row) for row in candidates.to_dict('records')]
    assert len(result) == len({r['registration_identity'] for r in result}) == 80
    assert all(r['decision'] == '可见口径精确' and r['visible_definition'] for r in result)
    assert all(r['parameter_contract'] for r in result)
    assert all('纯成交单原始限价/类型未知' in r['common_contract'] for r in result)
