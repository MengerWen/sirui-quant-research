from pathlib import Path
import sys

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from compare_sse_native_calibration import tree_comparison,maximum_relative_error


def test_structural_tree_uses_column_tolerance_and_preserves_discrete_contract():
    before=[dict(code='600584',median=1.,candidate_count=2**54+1)]
    after=[dict(code='600584',median=float(np.nextafter(1.,2.)),candidate_count=2**54+1)]
    result=tree_comparison(before,after)
    assert result['passed'] and 0<maximum_relative_error(result)<1e-12
    after[0]['candidate_count']+=1
    assert not tree_comparison(before,after)['passed']


def test_structural_tree_rejects_missing_state_and_float_count_changes():
    assert not tree_comparison({'value':None},{'value':0.})['passed']
    assert not tree_comparison({'eligible_count':1e15},{'eligible_count':1e15+1.})['passed']
    assert not tree_comparison({'value':[1.]},{'value':[1.,1.]})['passed']
