import itertools

import numpy as np
import pytest

from algobench.formal_calibration_quantiles import (
    minimum_quantile_certificate,reduce_stock_day,merge_equal_stock_days,right_continuous_quantiles,
)


@pytest.mark.parametrize('known',[
    [[1],[1],[1]],
    [[1,1,2],[1],[1],[1]],
    [[],[1],[1],[1]],
])
def test_minimum_certificate_covers_every_remaining_support_completion(known):
    remaining=2
    counts=[(sample.count(1),len(sample)) for sample in known]
    proof=minimum_quantile_certificate(counts,population_size=len(known)+remaining,
        maximum_observations=100,probability=.5,lower_bound=1.)
    assert proof is not None and proof['remaining_stock_days']==remaining
    choices=([],[1],[2],[100],[1,2,2],[1,1,100])
    for extra in itertools.product(choices,repeat=remaining):
        runs=[reduce_stock_day(np.asarray(sample,dtype=float)) for sample in (*known,*extra)]
        exact=right_continuous_quantiles([merge_equal_stock_days(runs)],[.5])[.5]
        assert exact==proof['value']==1.


@pytest.mark.parametrize('counts,population',[
    ([],4),([(0,0)],4),([(1,1),(1,1)],4),([(1,2),(1,2)],4),
    ([(1,1)],4),([(0,2)]*4,4),
])
def test_minimum_certificate_keeps_computing_at_or_below_the_probability_boundary(counts,population):
    assert minimum_quantile_certificate(counts,population_size=population,
        maximum_observations=100,probability=.5,lower_bound=1.) is None


def test_minimum_certificate_preserves_strict_rounding_margin_and_observation_bound():
    assert minimum_quantile_certificate([(500000001,1000000000)],population_size=1,
        maximum_observations=1000000000,probability=.5,lower_bound=1.) is None
    with pytest.raises(ValueError,match='complete population bound'):
        minimum_quantile_certificate([(5,6)],population_size=1,maximum_observations=5,
            probability=.5,lower_bound=1.)
    with pytest.raises(ValueError,match='exact integer frequencies'):
        minimum_quantile_certificate([(1.,1)],population_size=1,maximum_observations=5,
            probability=.5,lower_bound=1.)
