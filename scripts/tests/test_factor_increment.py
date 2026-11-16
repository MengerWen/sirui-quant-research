import pandas as pd
import pytest

import _bootstrap
from algobench.ml.contracts import ContractError
from evaluate_factor_increment import diagnose


def test_daily_equal_factor_diagnostics_preserve_missing_zero_and_raw_direction():
    days = ['2025-09-30','2025-10-09']
    frame = pd.DataFrame(dict(date=[days[0]]*10+[days[1]]*2,code=[str(i) for i in range(10)]+['4','9'],
        factor=list(range(10))+[None,0.],ret=[i*.001 for i in range(10)]+[.9,.1]))
    result = diagnose(frame,days,factor='factor',labels=('ret',),min_names=10)['ret']
    first, second = result['daily']
    assert first['ic'] == pytest.approx(1.)
    assert first['spread'] == pytest.approx(.009)
    assert second['constant'] and second['zero']==1 and second['valid']==1
    assert second['ic'] is None and second['groups']==[None]*10
    assert result['periods']['all']['ic']['mean']==pytest.approx(1.)
    assert result['periods']['test_seen']['ic']['mean'] is None
    assert result['periods']['all']['rows']==12 and result['periods']['all']['valid']==11
    with pytest.raises(ContractError,match='身份'):
        diagnose(pd.concat([frame,frame.iloc[:1]]),days,factor='factor',labels=('ret',))
