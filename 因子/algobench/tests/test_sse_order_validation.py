from algobench.sse_order_validation import match_order,auc


def test_protection_stops_ioc_at_last_trade_and_to_limit_rests_there():
    a=match_order('B','five_ioc',300,[250,251],[100,200],protection=250)
    b=match_order('B','five_to_limit',300,[250,251],[100,200],protection=250)
    assert a.executed==100 and a.cancelled==200 and a.residual==0
    assert b.executed==100 and b.residual==200 and b.residual_price==250
    assert a.exhausted_levels==1 and a.consumed==((250,100),)


def test_five_level_limit_own_best_and_fill_or_kill_are_independent_matching_rules():
    p=list(range(250,257));q=[100]*7
    assert match_order('B','five_ioc',700,p,q).executed==500
    assert match_order('B','L',700,p,q,limit=256).executed==700
    assert match_order('B','fill_or_kill',800,p,q).executed==0
    assert match_order('B','own_best',200,p,q,own_best=249).residual_price==249
    assert match_order('B','opposite_best',200,p,q).residual_price==250
    assert match_order('B','opposite_best',200,p,q,protection=249).cancelled==200


def test_auc_ties_and_positive_negative_ordering():
    assert auc([0,1],[.1,.9])==1
    assert auc([0,1],[.5,.5])==.5
    assert auc([1,1],[.1,.2]) is None


def test_type_brier_bounds_cover_coarse_vendor_classes_and_nonfinite_probability():
    import numpy as np
    import pandas as pd
    from types import SimpleNamespace
    from algobench.sse_order_validation import score_estimates
    masks=[1,2|4,16,1|2,2|16,1|16]
    truth=['L','M','U','L','M','L'];probability=[0.,0.,0.,.2,.3,np.inf]
    f=pd.DataFrame(dict(types=masks,true_type=truth,hidden_remainder_probability=probability,
        estimate_unavailable=False,v1_computable=True,limit_point_conditional_L=1000,true_price=1000,
        quantity_point=100,true_qty=100,v1_qty=100,v1_price=1000,executed=100,residual_qty=0,
        proof_qty=100,active=False,lower_k=0,upper_k=0,side='B',opposite_best=1000,
        limit_q10_conditional_L=1000,limit_q90_conditional_L=1000))
    result=score_estimates(f,SimpleNamespace())
    assert result['type_probability_identified']==3 and result['type_identified_hits']==3
    assert np.isclose(result['v2_type_brier_lower_sum'],.08)
    assert np.isclose(result['v2_type_brier_upper_sum'],4.98)


def test_forward_draws_keep_unidentified_types_as_observable_bounds():
    from types import SimpleNamespace
    from algobench.sse_order_validation import forward_scenarios
    r=SimpleNamespace(side='B',active=True,executed=100,residual_qty=0,residual_price=-1,
        worst_price=250,own_best=249,sample_quantity=[100]*20,
        sample_limit_conditional_L=[251]*20,sample_type_feasible=[1|2|4]*20)
    outcomes=forward_scenarios(r,[250,251],[100,200],((250,100),))
    assert len(outcomes)==20 and all(o['exact_all'] for o in outcomes)
    r.sample_quantity=[200]*20
    outcomes=forward_scenarios(r,[250,251],[100,200],((250,100),))
    assert all(o['exact_any'] and not o['exact_all'] for o in outcomes)
    assert outcomes[0]['statistics_lower'][0]==0 and outcomes[0]['statistics_upper'][0]==1
    assert len({id(o) for o in outcomes})==1
