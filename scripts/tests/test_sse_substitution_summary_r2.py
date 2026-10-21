from pathlib import Path
import sys

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from summarize_sse_substitution_acceptance_r2 import metrics, pooled_union, attribution


def test_statistics_report_bit_changes_and_missing_changes_separately():
    result=metrics([1.,np.nan,0.],[np.nextafter(1.,2.),2.,0.],['a','b','c'])
    assert result['bitwise_changed_stock_days']==2
    assert result['bitwise_changed_share']==2/3
    assert result['missing_changes']==1


def test_union_exclusion_changes_use_positive_member_denominator():
    row=dict(moments=dict(n=3,x=3.,y=3.,xx=5.,yy=5.,xy=5.),family_winner_changed=1,
        exclusion_eligible=2,exclusion_winner_changed=1,
        family_member_winners={f:dict(eligible=2,changed=1,exclusion_eligible=2,exclusion_changed=1)
            for f in ('L','P','C','R')})
    result=pooled_union([dict(union={'px':row})],'px')
    assert result['order_correlation']==1.
    assert result['exclusion_winner_changed_share']==.5
    assert result['families']['R']['exclusion_changed_share']==.5


def test_attribution_never_auto_approves_an_unidentified_root():
    assert attribution('f40_iceberg_c__side_buy',[])[0]=='待核对'


def test_family_winner_distinguishes_no_evidence_from_a_positive_l_family():
    from run_sse_visible_v3_acceptance import compare_union
    from algobench.formal_consensus import FORMAL_SCORER_MEMBER_ORDER
    reference=dict(ids=np.array([1]),union=np.array([0.]),families=np.zeros((1,4)),
        scores={name:np.zeros(1) for name in FORMAL_SCORER_MEMBER_ORDER})
    visible=dict(ids=np.array([1]),union=np.array([1.]),families=np.array([[1.,0.,0.,0.]]),
        scores={name:np.zeros(1) for name in FORMAL_SCORER_MEMBER_ORDER})
    visible['scores']['f03_curg_hybrid_c'][:]=1.
    result=compare_union(reference,visible)
    assert result['family_winner_changed']==1
    assert result['family_winner_eligible']==1
