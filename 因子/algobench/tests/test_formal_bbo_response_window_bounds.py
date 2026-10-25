import numpy as np
import pytest

from algobench.formal_bbo_response_features import _window_tree,_window_counts,_pruned_ranges,_response_upper


def test_response_upper_covers_original_numpy_exponential_at_step_and_underflow_boundaries():
    boundary=np.arange(1,1024)*.14
    values=np.r_[0.,np.nextafter(0.,1.),np.logspace(-18,5,4001),boundary,
        np.nextafter(boundary,0.),np.nextafter(boundary,np.inf),np.inf]
    actual=np.asarray([_response_upper(float(x)) for x in values])
    assert np.all(actual>=np.exp(-values))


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
def test_pruned_ranges_keep_every_response_that_can_improve_either_variant(buy):
    rng=np.random.default_rng(9451)
    n,g=403,97
    ts=np.arange(n,dtype=np.int64)*1_000_000
    seq=np.arange(n,dtype=np.int64)*2+100
    quotes=rng.integers(100,110,n).astype(float)
    strength=rng.uniform(.001,1,n)
    best=rng.uniform(.1,.9,(2,n))*strength
    first=rng.integers(0,n,g,dtype=np.int64)
    last=np.maximum(first,rng.integers(0,n+1,g,dtype=np.int64))
    price=rng.integers(99,111,g).astype(float)
    action_ts=np.full(g,ts[-1]+10_000_000,dtype=np.int64)
    action_seq=np.full(g,seq[-1]+20,dtype=np.int64)
    amplitudes=rng.uniform(0,1,(2,g))
    low,high,minimum,leaves=_window_tree(quotes,best/strength)
    group,start,stop=_pruned_ranges(first,last,price,buy,action_ts,action_seq,amplitudes,
        ts,seq,quotes,low,high,minimum,leaves,2.5,30_000.)
    retained=np.zeros((g,n),dtype=bool)
    for key,a,b in zip(group,start,stop):
        retained[key,a:b]=True
    possible=np.zeros((g,n),dtype=bool)
    for key in range(g):
        events=np.arange(first[key],last[key])
        passive=price[key]<quotes[events] if buy else price[key]>quotes[events]
        exponent=-.5*((action_ts[key]-ts[events])/1e9/2.5)-.5*((action_seq[key]-seq[events]-1)/30_000.)
        weighted=strength[events]*np.exp(exponent)
        improves=np.any(weighted*amplitudes[:,key,None]>best[:,events],axis=0)
        possible[key,events]=passive & improves
    assert not np.any(possible & ~retained)
    assert retained.sum()<sum(last-first)
