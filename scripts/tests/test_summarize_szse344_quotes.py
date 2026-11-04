from pathlib import Path
import sys
import numpy as np
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from summarize_szse344_quotes import paired_moments,combine_moments


def test_pooled_correlation_and_mean_difference_merge_unequal_day_sizes():
    x=np.array([.1,.2,-.1,.03,.05,.4]);y=np.array([.11,.18,-.12,.02,.07,.5])
    rows=[paired_moments(x[:2],y[:2]),paired_moments(x[2:],y[2:])]
    result=combine_moments(rows)
    assert result['paired_rows']==6
    assert result['mid_vwap_correlation']==pytest.approx(np.corrcoef(x,y)[0,1])
    assert result['mid_minus_vwap_bp']==pytest.approx((x-y).mean()*1e4)
    assert combine_moments([paired_moments([],[])])['mid_vwap_correlation'] is None
    assert paired_moments([1.,np.nan],[2.,3.])['n']==1
