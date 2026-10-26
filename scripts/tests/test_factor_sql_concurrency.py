import copy
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import benchmark_factor_sql_concurrency as benchmark


def test_grade_reuses_all_nine_h1_content_identities():
    path=benchmark.verify.REPO/'reports/2026-10/2026-10-26-factor-computation-evidence/h1-inputs-complete.json'
    reference=json.loads(path.read_text(encoding='utf-8'))
    records={day:copy.deepcopy(row['record']) for day,row in reference['days'].items()}
    summary=benchmark.comparison_summary(reference,records)
    assert len(summary['comparisons'])==9
    assert sum(row['rows'] for row in summary['comparisons'])==48_360_281
    records['2026-06-30']['comparisons'][1]['current_sha256']='0'*64
    with pytest.raises(ValueError,match='H1 content SHA differs'):
        benchmark.comparison_summary(reference,records)
