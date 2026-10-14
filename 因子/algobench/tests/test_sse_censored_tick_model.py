import numpy as np
import pytest
from scipy.optimize._numdiff import approx_derivative
from algobench.sse_censored_tick_model import TickHazard,likelihood_gradient,fit_tick_hazard


def geometric(p=.25):
    return TickHazard((0,1,2,5),np.full(4,np.log(p/(1-p))),np.empty(0),(),np.empty(0),np.empty(0),'XSHG',('2024-01-02',),{})


def test_interval_mass_matches_sum_of_discrete_stopping_probabilities():
    model=geometric()
    lo,hi=np.array([0,2,7]),np.array([0,5,9])
    actual=np.exp(model.interval_log_probability(lo,hi,np.empty((3,0))))
    expected=np.array([sum(.25*.75**k for k in range(a,b+1)) for a,b in zip(lo,hi)])
    assert np.allclose(actual,expected)


def test_interval_likelihood_analytic_gradient():
    x=np.array([[.2,-.5],[.8,.1],[-.3,.4]])
    lo,hi=np.array([0,2,5]),np.array([0,4,9])
    knots=(0,1,3)
    theta=np.array([-1.,-2.,-.5,.4,-.2])
    loss,gradient=likelihood_gradient(theta,x,lo,hi,knots)
    numerical=approx_derivative(lambda t:likelihood_gradient(t,x,lo,hi,knots)[0],theta).ravel()
    assert np.isfinite(loss) and np.allclose(gradient,numerical,rtol=1e-5,atol=1e-7)


def test_conditional_draws_reproducible_and_inside_rule_bounds():
    model=geometric()
    lo,hi=np.array([2,8]),np.array([6,8]);x=np.empty((2,0))
    first=model.sample(lo,hi,x,seed=17)
    assert first.shape==(2,20)
    assert np.array_equal(first,model.sample(lo,hi,x,seed=17))
    assert ((first>=lo[:,None])&(first<=hi[:,None])).all()
    assert model.conditional_quantile(0,lo,hi,x).tolist()==lo.tolist()
    assert model.conditional_quantile(1,lo,hi,x).tolist()==hi.tolist()


def test_low_hazard_conditioning_retains_tick_resolution():
    model=geometric()
    model.intercept[:]=-40
    x=np.empty((3,0));lo=np.array([1000,1000,1000]);hi=np.array([1009,1009,1009])
    assert model.conditional_quantile(np.array([.1,.5,.9]),lo,hi,x).tolist()==[1000,1004,1008]
    assert np.isfinite(model.interval_log_probability(lo,hi,x)).all()


def test_mle_recovers_known_geometric_hazard_and_roundtrips_identity():
    rng=np.random.default_rng(8)
    truth=rng.geometric(.25,8000)-1
    lo=np.where(np.arange(len(truth))%3==0,truth,(truth//3)*3)
    hi=np.where(np.arange(len(truth))%3==0,truth,lo+2)
    model=fit_tick_hazard(np.empty((len(truth),0)),lo,hi,feature_names=(),market='XSHE',fitting_dates=('2024-01-02',),knots=(0,),max_iterations=100)
    assert model.optimizer['success']
    assert abs(1/(1+np.exp(-model.intercept[0]))-.25)<.01
    restored=TickHazard.from_dict(model.to_dict())
    assert restored.parameter_hash==model.parameter_hash
    with pytest.raises(ValueError,match='training-only'):
        fit_tick_hazard(np.empty((len(truth),0)),lo,hi,feature_names=(),market='XSHE',fitting_dates=('2026-01-05',),knots=(0,))


def test_accepted_order_likelihood_conditions_on_rule_support():
    rng=np.random.default_rng(12)
    truth=rng.geometric(.25,20000)-1
    truth=truth[truth<=10]
    lo=np.minimum(truth,3);hi=np.where(truth<3,truth,10)
    model=fit_tick_hazard(np.empty((len(truth),0)),lo,hi,feature_names=(),market='XSHE',
                          fitting_dates=('2024-01-02',),knots=(0,),
                          support_lower=np.zeros(len(truth),int),support_upper=np.full(len(truth),10))
    assert model.optimizer['success'] and model.optimizer['conditional_entry_support']
    assert abs(1/(1+np.exp(-model.intercept[0]))-.25)<.01


def test_full_rule_interval_does_not_identify_a_stopping_hazard():
    lo=np.zeros(20,int);hi=np.full(20,12)
    model=fit_tick_hazard(np.empty((20,0)),lo,hi,feature_names=(),market='XSHG',
                          fitting_dates=('2024-01-02',),knots=(0,),support_lower=lo,support_upper=hi)
    assert model.optimizer['loss']==0 and model.optimizer['gradient_max']==0
    with pytest.raises(ValueError,match='outside accepted-order'):
        fit_tick_hazard(np.empty((20,0)),lo,hi,feature_names=(),market='XSHG',
                        fitting_dates=('2024-01-02',),support_lower=lo,support_upper=hi-1)


def test_conditional_mode_checks_hazard_band_boundaries():
    model=geometric();model.knots=(0,3);model.intercept=np.log(np.array([.01,.9])/(1-np.array([.01,.9])))
    assert model.conditional_mode(np.array([0,4]),np.array([8,8]),np.empty((2,0))).tolist()==[3,4]


def test_parallel_likelihood_preserves_optimizer_and_model_identity():
    rng=np.random.default_rng(21);truth=rng.geometric(.3,4096)-1
    kwargs=dict(feature_names=(),market='XSHE',fitting_dates=('2024-01-02',),knots=(0,1,3),batch_rows=256)
    models=[fit_tick_hazard(np.empty((len(truth),0)),truth,truth,workers=w,**kwargs) for w in (1,4)]
    assert models[0].to_dict()==models[1].to_dict()


def test_prepared_quantiles_reuse_eta_and_match_discrete_mass(monkeypatch):
    model=geometric();calls=[];original=model.eta
    monkeypatch.setattr(model,'eta',lambda x:(calls.append(len(x)),original(x))[1])
    lo,hi=np.array([0,2,5]),np.array([8,9,5]);prepared=model.prepare(lo,hi,np.empty((3,0)))
    for u in (.1,.5,.9):
        expected=[]
        for a,b in zip(lo,hi):
            mass=np.array([.25*.75**k for k in range(a,b+1)])
            expected.append(a+np.searchsorted(np.cumsum(mass)/mass.sum(),u))
        assert prepared.quantile(u).tolist()==expected
    assert calls==[3]
