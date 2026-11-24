import numpy as np
import pytest

from algobench.formal_bbo_response_features import (
    _window_tree, _window_counts, _pruned_ranges, _response_upper, _response_lower, response_power_table,
)


def test_fragmented_leaf_runs_grow_without_reintroducing_ineligible_or_dominated_events():
    n,g=1024,3
    ts=np.arange(n,dtype=np.int64)*1_000_000
    seq=np.arange(n,dtype=np.int64)+100
    quotes=np.full(n,101.)
    quotes[1::4]=99.
    strength=np.ones(n)
    normalized=np.zeros((2,n))
    normalized[:,2::4]=2.
    low,high,minimum,leaves=_window_tree(quotes,normalized)
    first=np.zeros(g,dtype=np.int64)
    last=np.full(g,n,dtype=np.int64)
    action_ts=np.full(g,ts[-1]+1_000_000,dtype=np.int64)
    action_seq=np.full(g,seq[-1]+2,dtype=np.int64)
    group,start,stop=_pruned_ranges(first,last,np.full(g,100.),True,
        action_ts,action_seq,np.ones((2,g)),ts,seq,quotes,low,high,minimum,leaves,
        2.5,30_000.,normalized,strength,response_power_table())
    assert len(group)>256
    retained=np.zeros((g,n),dtype=bool)
    for key,a,b in zip(group,start,stop):
        assert b>a and not retained[key,a:b].any()
        retained[key,a:b]=True
    assert not retained[:,1::4].any() and not retained[:,2::4].any()
    assert retained[0,0::4].all() and retained[0,3::4].all()


def test_response_upper_covers_original_numpy_exponential_at_step_and_underflow_boundaries():
    boundary=np.r_[np.arange(1,1024)*.0010006,np.arange(1,1024)*.0010004]
    values=np.r_[0.,np.nextafter(0.,1.),np.logspace(-18,5,4001),boundary,
        np.nextafter(boundary,0.),np.nextafter(boundary,np.inf),np.inf]
    powers=response_power_table()
    assert not powers.flags.writeable
    actual=np.asarray([_response_upper(float(x),powers) for x in values])
    assert np.all(actual>=np.exp(-values))
    lower=np.asarray([_response_lower(float(x),powers) for x in values])
    assert np.all(lower<=np.exp(-values))


@pytest.mark.parametrize('buy',[False,True])
@pytest.mark.parametrize('length',[1,19,78,400])
def test_window_tree_counts_match_independent_price_and_range_predicates(buy,length):
    rng=np.random.default_rng(9441+length)
    quotes=rng.integers(100,119,length).astype(float)
    first=rng.integers(0,length+1,91,dtype=np.int64)
    last=np.maximum(first,rng.integers(0,length+1,91,dtype=np.int64))
    prices=rng.integers(99,121,91).astype(float)
    low,high,_,leaves=_window_tree(quotes,np.empty((0,length)))
    actual=_window_counts(first,last,prices,buy,quotes,low,high,leaves)
    expected=[np.count_nonzero(quotes[a:b]>p if buy else quotes[a:b]<p)
        for a,b,p in zip(first,last,prices)]
    np.testing.assert_array_equal(actual,expected)


@pytest.mark.parametrize('buy',[False,True])
@pytest.mark.parametrize('strength_scale',[1.,1e-290,1e-310])
@pytest.mark.parametrize('initial_best',[0.,1.])
def test_pruned_ranges_preserve_complete_numpy_maxima_for_both_variants(buy,strength_scale,initial_best):
    rng=np.random.default_rng(9451)
    n,g=403,97
    ts=np.arange(n,dtype=np.int64)*1_000_000
    seq=np.arange(n,dtype=np.int64)*2+100
    quotes=rng.integers(100,110,n).astype(float)
    strength=rng.uniform(.001,1,n)*strength_scale
    best=rng.uniform(.1,.9,(2,n))*strength*initial_best
    first=rng.integers(0,n,g,dtype=np.int64)
    last=np.maximum(first,rng.integers(0,n+1,g,dtype=np.int64))
    price=rng.integers(99,111,g).astype(float)
    action_ts=np.full(g,ts[-1]+10_000_000,dtype=np.int64)
    action_seq=np.full(g,seq[-1]+20,dtype=np.int64)
    amplitudes=rng.uniform(0,1,(2,g))
    normalized=best/strength
    low,high,minimum,leaves=_window_tree(quotes,normalized)
    group,start,stop=_pruned_ranges(first,last,price,buy,action_ts,action_seq,amplitudes,
        ts,seq,quotes,low,high,minimum,leaves,2.5,30_000.,normalized,strength,response_power_table())
    retained=np.zeros((g,n),dtype=bool)
    for key,a,b in zip(group,start,stop):
        retained[key,a:b]=True
    expected=best.copy();actual=best.copy()
    for key in range(g):
        events=np.arange(first[key],last[key])
        passive=price[key]<quotes[events] if buy else price[key]>quotes[events]
        exponent=-.5*((action_ts[key]-ts[events])/1e9/2.5)-.5*((action_seq[key]-seq[events]-1)/30_000.)
        weighted=strength[events]*np.exp(exponent)
        for variant in range(2):
            response=weighted*amplitudes[variant,key]
            selected=events[passive]
            expected[variant,selected]=np.maximum(expected[variant,selected],response[passive])
            selected=events[passive & retained[key,events]]
            actual[variant,selected]=np.maximum(actual[variant,selected],response[passive & retained[key,events]])
    np.testing.assert_array_equal(actual.view(np.uint64),expected.view(np.uint64))
    assert retained.sum()<sum(last-first)
