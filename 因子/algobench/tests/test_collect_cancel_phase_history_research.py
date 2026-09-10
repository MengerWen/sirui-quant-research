from pathlib import Path
import sys
import pandas as pd
import numpy as np
import pytest
ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'scripts'))
from collect_cancel_phase_history_research import accumulate,finish


def test_date_equal_mean_preserves_missing_cells_and_year_weights():
    first=pd.DataFrame({'k':['a','b'],'x':[2.,np.nan]})
    second=pd.DataFrame({'k':['a','c'],'x':[4.,8.]})
    state=accumulate(None,first,['k'],['x'])
    state=accumulate(state,second,['k'],['x'])
    next_year=accumulate(None,pd.DataFrame({'k':['a'],'x':[12.]}),['k'],['x'])
    result=finish({'2024':state,'2025':next_year}).set_index(['period','k'])
    assert result.loc[('all','a'),'x']==pytest.approx(6.)
    assert result.loc[('all','a'),'x_days']==3
    assert np.isnan(result.loc[('all','b'),'x'])
    assert result.loc[('all','c'),'x']==8.
