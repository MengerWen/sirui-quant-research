from pathlib import Path
import sys

import numpy as np
import pytest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts'))
from analyze_visible_factor_ranks import checked_frame, paired_rank_summary, rank_band
from build_visible_factor_decisions_v5 import recommendation


def test_spearman_ranks_only_finite_pairs_and_averages_ties():
    result=paired_rank_summary([0.,1.,1.,3.,np.nan,99.],[0.,2.,3.,3.,4.,np.inf])
    assert result['paired_stocks']==4
    assert result['rho']==pytest.approx(5/6)
    assert result['both_zero_fraction']==.25
    assert result['equal_value_fraction']==.5


def test_constant_zero_cross_section_has_no_correlation():
    result=paired_rank_summary(np.zeros(120),np.zeros(120))
    assert result['rho'] is None
    assert result['both_zero_fraction']==1.
    assert rank_band(None,120,True)=='常数截面'
    assert rank_band(.999,99)=='样本不足'


@pytest.mark.parametrize('rho,band',[(.99,'ρ≥0.99'),(.95,'0.95≤ρ<0.99'),(.9,'0.90≤ρ<0.95'),(.7,'0.70≤ρ<0.90'),(-.2,'ρ<0.70')])
def test_rank_bands_include_lower_boundary(rho,band):
    assert rank_band(rho,100)==band


def test_stock_identity_is_aligned_and_duplicates_rejected():
    frame=checked_frame([['000002',2.],['000001',1.]],['factor'],['000001','000002'])
    assert frame.factor.tolist()==[1.,2.]
    with pytest.raises(ValueError,match='股票集合'):
        checked_frame([['000001',1.],['000001',2.]],['factor'],['000001','000002'])


def test_recommendation_keeps_sparse_and_missingness_changes_for_user_decision():
    row=dict(paired_stocks=2887,rho=.97,constant_cross_section=False,
        original_missing_to_finite=0,finite_to_missing=0,observations=2887)
    assert recommendation(row)=='可见口径忠实版本'
    assert recommendation({**row,'paired_stocks':51,'rho':.998})=='需用户裁定'
    assert recommendation({**row,'original_missing_to_finite':29})=='需用户裁定'
    assert recommendation(row,explained=False)=='需用户裁定'
    assert recommendation({**row,'rho':.89})=='沪市新因子'
