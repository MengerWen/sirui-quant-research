from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_factor_input import FactorInputOptions, public_response_profiles
from algobench.formal_response_engine import (
    CancelColumnarLookup, IntColumnarLookup, ResponseActionProfileSignature,
)


@pytest.mark.parametrize('definition',['v3','v4','v5'])
@pytest.mark.parametrize('variant',['px','act'])
@pytest.mark.parametrize('displayed',[True,False])
def test_public_profiles_preserve_independent_pair_results(definition,variant,displayed):
    ids=np.array([1,2,2**53+1,2**53+2],dtype=np.int64)
    lifecycle=IntColumnarLookup.from_frame(pd.DataFrame(dict(order_id=ids,
        submit_price_tick=[99900.,100000.,100100.,99900.],submit_qty=[100.,250.,0.,np.nan])),
        key_column='order_id')
    orders=IntColumnarLookup.from_frame(pd.DataFrame(dict(order_id=ids,
        visible_has_add=[displayed,False,displayed,False],visible_side_sign=[1.,1.,-1.,-1.],
        best_bid_tick_pre=[99800.,99900.,100000.,99800.],
        best_ask_tick_pre=[100000.,100100.,100200.,100000.])),key_column='order_id')
    cancels=CancelColumnarLookup.from_event_prestate(pd.DataFrame(dict(event_leg=['cancel']*4,
        action_order_id=ids,seq=[8,8,8,8],qty=[20.,0.,100.,np.nan])))
    context=SimpleNamespace(input_options=FactorInputOptions(public_order_behavior=True,
        response_variant=variant,public_definition=definition),lifecycle=lifecycle,
        order_prestate=orders,cancel_prestate=cancels,quote_tick_metadata=SimpleNamespace(raw_units_per_tick=100))
    signature=ResponseActionProfileSignature('replacement_action_profile_v1',2.,1.,2.,theta_marketability_ticks=2.)
    rng=np.random.default_rng(68191)
    old=rng.choice(np.r_[ids,999],129)
    new=rng.choice(np.r_[ids,999],129)
    remaining=rng.choice([0.,50.,100.,1000.,np.nan],129)
    profiles=tuple(rng.choice([0.,.1,.5,1.,np.nan],129) for _ in range(3))
    def evaluate(index):
        return public_response_profiles(context,signature,cancel_ids=old[index],
            cancel_sequences=np.full(len(old[index]),8),replacement_ids=new[index],
            cancel_remaining=remaining[index],profiles=tuple(p[index] for p in profiles))
    with np.errstate(invalid='ignore'):
        actual=evaluate(slice(None))
        expected=np.concatenate([np.asarray(evaluate(slice(i,i+1))) for i in range(len(old))],axis=1)
    np.testing.assert_array_equal(np.asarray(actual).view(np.uint64),expected.view(np.uint64))
