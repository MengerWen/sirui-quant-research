import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from compare_sse_production_runs import compare_day


def test_comparison_preserves_signed_zero_nan_and_scientific_evidence():
    panel=pd.DataFrame(dict(date=['2026-03-12'],code=['601868'],a=[-0.],b=[np.nan]))
    rows=[dict(code='601868',status='computed',audit={'content_sha256':'audit'},pair_counts={'edges':3})]
    result=compare_day(panel,panel.copy(),rows,list(rows))
    assert result['values_exact'] and result['nan_positions_exact'] and result['compared_columns']==2
    changed=panel.copy();changed['a']=0.
    with pytest.raises(ValueError,match='符号零'):
        compare_day(panel,changed,rows,rows)
    with pytest.raises(ValueError,match='科学审计'):
        compare_day(panel,panel,rows,[dict(rows[0],pair_counts={'edges':4})])
