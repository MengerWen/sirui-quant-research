"""Synthetic, no market data; frozen clock, label and cross-sectional contracts."""
from pathlib import Path
import sys
import numpy as np
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from research import wave1_phi as p

def test_minute_alignment_strict_and_lunch():
    a,b,c,d=p.alignment("09:35","3m")
    assert (p.CLOCK[a],p.CLOCK[b],c,p.CLOCK[d])==("09:34","09:36",0,"09:39")
    assert p.alignment("09:31","3m")[0]==-1
    a,b,c,d=p.alignment("11:00","60m")
    assert p.CLOCK[d]=="13:31"
    a,b,c,d=p.alignment("13:01","3m")
    assert (p.CLOCK[a],p.CLOCK[b],p.CLOCK[d])==("11:30","13:02","13:05")
    assert p.alignment("14:30","30m")[2:] == (None,None)
    assert p.alignment("13:01","11:25")[2:] == (None,None)

def test_frozen_window_and_minute_labels():
    assert p.trading_slots(np.array(["2026-06-30T11:30","2026-06-30T13:01"],dtype="datetime64[m]"),"2026-06-30").tolist()==[119,120]
    for day in ("2026-07-01","2023-12-29"):
        with pytest.raises(ValueError): p.require_day(day)
    for stamps in (["2026-07-01T09:31"],["2026-06-30T12:00"],["2026-06-30T09:31:01"]):
        with pytest.raises(ValueError):p.trading_slots(stamps,"2026-06-30")

def fixture():
    a=np.ones((6,3,240))
    a[:4]*=10; a[4]*=100; a[5]*=1000
    return a

def test_future_bar_poison_and_empty_open():
    a=fixture(); x,vol,_=p.features(a,np.full(3,9.))
    poison=a.copy()
    poison[:,:,4:]=10000
    y,vol2,_=p.features(poison,np.full(3,9.))
    assert np.array_equal(x[:,3],y[:,3],equal_nan=True)
    assert np.array_equal(vol[:,3],vol2[:,3],equal_nan=True)
    assert np.isnan(x[:,0]).all()  # no delivered same-session bars at 09:31

def test_factor_event_and_cross_day_censor():
    factor=p.adjustment_ratio(np.array([2.,2.,np.nan,np.nan]),np.array([4.,np.nan,4.,np.nan]))
    np.testing.assert_allclose(factor,[2,1,np.nan,1],equal_nan=True)
    r=p.cross_return(np.array([10.,10.,10.,10.]),np.array([5.,11.,5.,11.]),factor,np.isfinite(factor))
    np.testing.assert_allclose(r,[0,1000,np.nan,1000],atol=1e-10,equal_nan=True)
    assert p.alignment("09:35","N09:31")[2]==1
    assert p.require_day(p.END)==p.END
    with pytest.raises(ValueError):p.require_day("2026-07-01")

def test_suspension_lock_and_unobserved_not_zero():
    a=fixture()
    a[4:,0,2]=0
    a[:4,1,2]=11
    a[1,2,2]=11; a[2,2,2]=10
    price,lock,touch,known=p.endpoints(a,np.full(3,11),np.full(3,9))
    assert np.isnan(price[0,2])
    assert lock[:,2].tolist()==[False,True,False]
    assert touch[:,2].tolist()==[False,True,True]
    masks=np.ones((6,3),bool);sig=np.ones((3,5))
    halt=np.array([True,False,False]); no_halt=np.zeros(3,bool);yes=np.ones(3,bool)
    entry=tuple(x[:,2] for x in (price,lock,touch,known))
    exit=tuple(x[:,3] for x in (price,lock,touch,known))
    out=p.evaluate_cell(masks,entry,exit,np.ones(3),(halt,yes,no_halt,yes),sig,np.full(3,1000.))
    assert out[0,p.COLS.index("valid")]==1
    assert out[0,p.COLS.index("halt")]==1
    assert out[0,p.COLS.index("entry_lock")]==1
    assert np.isnan(out[0,p.COLS.index("std_bp")])

def test_rank_and_ties():
    r=np.arange(100.)
    ic,spread,n=p.ic_spread(r,r)
    assert ic==pytest.approx(1) and spread==pytest.approx(90) and n==100
    ic,spread,n=p.ic_spread(np.ones(100),r)
    assert np.isnan(ic) and np.isnan(spread)

def test_adv_strata_lag_unknown():
    c=np.array(["A.XSHG","B.XSHE","C.XSHE","D.XSHE"])
    masks=p.groups(c,np.array([1.,2.,3.,np.nan]))
    assert masks[0].sum()==4 and masks[3:].sum()==3
    assert not masks[3:,3].any()

def test_name_conflict_unknown_not_false():
    import pandas as pd
    result=p.st_name_counts([0,1,1,0,np.nan],pd.Series(["*ST example","normal",None,"normal","ST example"]))
    assert result==dict(pool=5,comparable=3,missing_name=1,missing_status=1,
                        name_st_status_not_st=1,status_st_name_not_st=1)
