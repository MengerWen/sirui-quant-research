from types import SimpleNamespace
import numpy as np
import pytest
from algobench.sse_order_validation import PreparedMatchingDepth,match_order,forward_scenarios


def test_prepared_depth_matches_all_types_boundaries_and_exact_large_quantities():
    rng=np.random.default_rng(20261014)
    types=('L','five_ioc','five_to_limit','opposite_best','own_best','all_ioc','fill_or_kill')
    for side in ('B','S'):
        for size in (0,1,4,5,6,20,120):
            prices=sorted(rng.choice(np.arange(50,1000),size,replace=False).tolist(),reverse=side=='S')
            for large in (False,True):
                depth=rng.integers(1,1000,size=size).tolist()
                if large and size:depth[0]=2**63-1
                prepared=PreparedMatchingDepth(side,prices,depth)
                quantities={1,sum(depth)+1,*depth[:2],*np.cumsum(depth[:2],dtype=object).tolist()}
                for kind in types:
                    for quantity in quantities:
                        for boundary in (None,0,prices[0] if prices else 100,prices[-1] if prices else 999,1001):
                            arguments=dict(limit=boundary if boundary is not None else 300,protection=boundary,own_best=prices[0] if prices else None)
                            actual=prepared.match(kind,quantity,**arguments)
                            expected=match_order(side,kind,quantity,prices,depth,**arguments)
                            assert actual==expected,(side,kind,quantity,prices,depth,arguments)


@pytest.mark.parametrize('side,prices,depth',[('?',[],[]),('B',[100],[0]),('S',[100,101],[1,2]),('B',[100,100],[1,2]),('B',[100],[])])
def test_prepared_depth_rejects_invalid_books(side,prices,depth):
    with pytest.raises(ValueError):PreparedMatchingDepth(side,prices,depth)


def test_unavailable_draws_preserve_unknown_without_requesting_book_validation():
    record=SimpleNamespace(executed=0,residual_qty=0,residual_price=-1,worst_price=-1,side='B',
        sample_quantity=[-1]*20,sample_limit_conditional_L=[-1]*20,sample_type_feasible=[1]*20)
    assert forward_scenarios(record,[1],[0],())==[dict(available=False)]*20
