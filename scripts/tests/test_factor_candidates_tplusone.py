from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import factor_candidates_tplusone as m


def test_price_scale_and_share_units():
    f = pd.DataFrame(dict(volume=[100.,200.,0.],total_turnover=[1000.,2400.,0.]))
    mass,fraction,shares = m.costs(f,6.,.5)
    assert mass == pytest.approx(.2/3)
    assert fraction == pytest.approx(1/3)
    assert shares == 100


def test_cents_use_decimal_rounding_without_extra_tolerance():
    assert m.factor_reference_cents(10.01,1.,2.) == 501
    assert m.cents(5.004) == 500
    assert m.cents(5.005) == 501


def test_audit_preserves_unknown_anchor_and_exact_non_action_difference():
    f = pd.DataFrame(dict(date=['2024-01-02','2024-01-03','2024-01-04','2024-01-05'],
        close=[10.,10.,5.,5.],prev_close=[9.,10.00000001,5.,5.],
        ex_cum_factor=[np.nan,1.,2.,2.],circulation_a=[1000.]*4))
    out = m.audit_stock(f)
    assert not out.audit_known.iloc[1]
    assert out.action_candidate.iloc[1]
    assert out.factor_changed.iloc[2] and not out.action_mismatch.iloc[2]
    assert out.normal_price_equal.iloc[3]


def test_costs_missing_current_or_weight():
    f = pd.DataFrame(dict(volume=[0.],total_turnover=[0.]))
    assert all(np.isnan(x) for x in m.costs(f,10.,1.))
    f = pd.DataFrame(dict(volume=[100.],total_turnover=[np.nan]))
    with pytest.raises(ValueError,match='unknown or negative'):
        m.costs(f,10.,1.)
