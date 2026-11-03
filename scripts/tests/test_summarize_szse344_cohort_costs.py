"""共同停止与删失不能混为同一观测。"""
from pathlib import Path
import sys
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from summarize_szse344_cohort_costs import stopping_estimate,ContractError


def test_completed_and_censored_have_distinct_cost_bounds():
    rows=[dict(id='a',censored=False,stopped_iteration=550),
          dict(id='b',censored=True,stopped_iteration=None,last_common_completed_iteration=300)]
    result=stopping_estimate(rows)
    assert result['completed_mean']==.55 and result['censored']==1
    assert result['lower_mean']==pytest.approx(.425)
    assert result['point_fraction']==result['upper_mean']==pytest.approx(.775)
    rows[1]['stopped_iteration']=300
    with pytest.raises(ContractError,match='删失'):stopping_estimate(rows)


def test_missing_observation_does_not_become_early_stopping():
    result=stopping_estimate([dict(id='a',censored=True,stopped_iteration=None,last_common_completed_iteration=0,path_progress=[])])
    assert result['completed_mean'] is None and result['point_fraction']==1
    assert result['lower_mean']==0 and result['censored']==result['unstarted']==1
