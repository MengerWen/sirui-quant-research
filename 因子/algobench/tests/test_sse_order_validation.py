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
