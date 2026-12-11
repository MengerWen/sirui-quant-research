"""Causality and accounting tests; synthetic data only."""
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from wave1_szse_1b_data import read_projection
from wave1_szse_1b_core import (
    date_bound, evaluate_day, event_pool, full_slots, lagged_volatility, lagged_cost,
    residual_labels, strict_quote, target_for_fold
)
from wave1_szse_1b import column_set, rounds_for, month_folds


def test_mixed_container_predicate_and_hard_cutoff():
    t=pa.table({"date":["2026-06-29","2026-06-30","2026-07-01"],"factor":[.1,.2,1e7]})
    b=pa.BufferOutputStream()
    pq.write_table(t,b,row_group_size=3)
    raw=b.getvalue()
    got=read_projection(pa.BufferReader(raw),mixed=True).to_pandas()
    assert got.date.tolist()==["2026-06-29","2026-06-30"]
    assert got.factor.tolist()==[.1,.2]
    with pytest.raises(ValueError,match="cutoff"):
        read_projection(pa.BufferReader(raw),mixed=False)
    with pytest.raises(ValueError,match="cutoff"):
        date_bound(pd.DataFrame({"date":["2026-07-01"]}))


def test_event_pool_fail_closed_and_independent_of_post_entry():
    halted=pd.Series([False,True,None,False],dtype="boolean")
    start=pd.Series([True,True,True,False],dtype="boolean")
    known,pool=event_pool(halted,start)
    assert known.tolist()==[True,True,False,True]
    assert pool.tolist()==[True,False,False,False]
    # Old selection could depend on observed in-window quote. It is not an input.
    for old in ([True]*4,[False]*4):
        _,p=event_pool(halted,start)
        assert np.array_equal(p,pool)


def test_lagged_vol_and_cost_future_poison():
    r=pd.DataFrame({"a":np.arange(30)/1000,"b":np.arange(30)[::-1]/1000})
    v,_=lagged_volatility(r)
    c,_=lagged_cost(r)
    poison=r.copy()
    poison.iloc[22:]=1e10
    vp,_=lagged_volatility(poison)
    cp,_=lagged_cost(poison)
    pd.testing.assert_frame_equal(v.iloc[:23],vp.iloc[:23])
    pd.testing.assert_frame_equal(c.iloc[:23],cp.iloc[:23])
    assert (v>=.005).all().all()


def test_cross_fold_maturity_and_normalization_poison():
    pool=np.ones((4,4),bool)
    x=np.array([[.02,.03,.04,.09],[.1,.2,.3,.4],[.05,-.05,.01,.02],[-.1,2.,3.,4.]])
    mat=np.array([[0,0,3,0],[1,1,2,3],[2,3,3,3],[3,3,3,3]])
    sigma=np.ones_like(x)*.01
    for is_new in (False,True):
        y=target_for_fold(x,mat,pool,sigma,2,is_new)
        assert np.isnan(y[0,2]) and np.isnan(y[1,2:]).all() and np.isnan(y[2:]).all()
        poison=x.copy()
        poison[(mat>=2)]=1e12
        np.testing.assert_array_equal(y,target_for_fold(poison,mat,pool,sigma,2,is_new))


def test_vacant_side_limit_backfill_not_fill():
    q=pd.DataFrame(dict(bid_mean=[10.,10.,10.,10.,10.],ask_mean=[11.,11.,11.,11.,11.],
        bid_qty_mean=[100.,0.,100.,100.,100.],ask_qty_mean=[100.,100.,100.,100.,100.],
        no_bid_seconds=[0,0,60,0,0],no_ask_seconds=[0,0,0,60,0],both_missing_seconds=[0,0,0,0,1],
        uncovered_seconds=[0,0,0,0,0],crossed_count=[0,0,0,0,0],
        start_search_complete=[True]*5,missing_quote=[False]*5))
    assert strict_quote(q,"bid").tolist()==[True,False,False,True,False]
    assert strict_quote(q,"ask").tolist()==[True,True,True,False,False]


def synthetic_slots(sell):
    shape=(4,5)
    pool=np.ones(shape,bool)
    entered=np.ones(shape,bool)
    entered[0,0]=False
    entry_px=np.ones(shape)*10
    exit_real=np.ones(shape,bool)
    exit_real[0,1:4]=False
    exit_real[3,4]=False
    exit_px=np.ones(shape)*10.1
    next_px=np.ones(shape)*11
    next_px[1,2]=np.nan
    next_px[1:3,3]=np.nan
    next_px[3,4]=np.nan
    f=np.ones(shape)
    f[1:,1]=2.
    p=np.zeros(shape,bool)
    p[2,2]=True
    return full_slots(eligible=pool,entry_real=entered,entry_px=entry_px,entry_mid=entry_px,
        exit_real=exit_real,exit_px=exit_px,exit_mid=exit_px,next_px=next_px,next_mid=next_px,
        next_proxy=p,factor=f,terminal_mark=np.ones(shape)*12,sell=sell)


def test_sell_untruncated_accounting_adjustments_tail_and_censoring():
    s=synthetic_slots(True)
    assert s.maturity[0,0]==0 and s.actual[0,0]==0 and not s.entered[0,0]
    assert s.maturity[0,1:4].tolist()==[1,2,3]
    assert s.via_proxy[0,2]
    assert s.actual[0,1]==pytest.approx(1-22/10-.00068)
    assert s.actual[0,2]==pytest.approx(1-11/10-.00068)
    assert s.marked[3,4] and s.maturity[3,4]==-1
    assert s.actual[3,4]==pytest.approx(1-12/10-.00068)
    assert np.isnan(target_for_fold(s.gross,s.maturity,np.ones((4,5),bool),
                                   np.ones((4,5)),2,False)[0,2])


def test_buy_d1_cash_and_tail_full_book():
    s=synthetic_slots(False)
    assert s.actual[0,0]==0.
    assert s.actual[0,1]==pytest.approx(22/10-1-.00068)
    assert s.marked[3,4] and s.maturity[3,4]==-1
    score=np.array([9.,1.,0.,-1.,-2.])
    r=evaluate_day(score,s,0,np.ones(5,bool))
    assert r[0]["selected"]==1 and r[0]["cash"]==1 and r[0]["real_book_bp"]==0.


def test_strict_inner_oof_residual_rejects_in_sample_fit():
    y=np.ones((5,2))
    pred=np.full((5,2),np.nan)
    pred[2:4]=.5
    cutoff=np.array([-1,-1,2,2,-1])
    out=residual_labels(y,(pred,cutoff),4)
    assert np.isnan(out[:2]).all() and np.isnan(out[4:]).all()
    np.testing.assert_array_equal(out[2:4],.5)
    cutoff[2]=3
    with pytest.raises(ValueError,match="In-sample"):
        residual_labels(y,(pred,cutoff),4)


def test_equal_ensemble_round_budget_and_family_sampling():
    for n in (49,50,251,500):
        m={"iteration":n}
        assert rounds_for(m,"full")==rounds_for(m,"basehalf")+rounds_for(m,"residualhalf")
    members=[column_set("balanced",i) for i in range(25)]
    assert all(len(c)==68 and len([x for x in c if x>=344])==34 for c in members)
    assert set().union(*map(set,members))==set(range(378))
    assert len(column_set("base",0))==344 and len(column_set("joint",0))==378


def test_month_folds_no_gaps():
    dates=["2024-06-28","2024-07-01","2024-07-02","2024-08-01"]
    assert month_folds(dates,"2024-07")==[("2024-07",1,3),("2024-08",3,4)]


def test_minute_coverage_routes_prior_and_full_without_escape():
    from wave1_szse_1b_data import routed_minute_objects
    d="2026-06-30"
    full=f"stocks/XSHE/000/{d}.parquet"
    prior=f"stocks/{d}.parquet"
    roots={"full":("/full/",{full:{"sha256":"a"}}),
           "prior":("/prior/",{prior:{"sha256":"b"}})}
    coverage=pd.DataFrame(dict(date=[d]*3,rq_code=["000001.XSHE","000002.XSHE","000003.XSHE"],
         status=["returned","prior","missing"],run_id=["full","prior",None],path=[full,prior,None]))
    routed=list(routed_minute_objects(coverage,coverage.rq_code,d,roots))
    assert [x[1]["path"] for x in routed]==["/full/"+full,"/prior/"+prior]
    coverage.loc[1,"path"]="stocks/2026-07-01.parquet"
    with pytest.raises(ValueError,match="Unregistered"):
        list(routed_minute_objects(coverage,coverage.rq_code,d,roots))


def test_robust_matrix_float32_is_bitwise_scalar_on_all_fallbacks():
    from wave1_szse_1b_data import robust_scale_matrix
    from algobench.ml.open5m_330_data import robust_scale

    rng = np.random.default_rng(541)
    x = rng.normal(size=(301, 378))
    x[rng.random(x.shape) < .2] = np.nan
    x[:, 0] = np.nan
    x[:, 1] = -0.
    x[:, 2] = 4.
    x[:, 3] = 0.
    x[-100:, 3] = 3.      # MAD zero, IQR usable
    x[:, 4] = 0.
    x[-1, 4] = 1.e10     # both MAD and IQR zero, exact std fallback
    x[:, 5] *= 1.e-14
    x[:, 6] += 1.e10
    x[1:, 7] = np.nan
    x[0, 8] = -1.e8
    ref = np.column_stack([robust_scale(x[:, i], threshold=6).values
                           for i in range(x.shape[1])]).astype(np.float32)
    got = robust_scale_matrix(x)
    np.testing.assert_array_equal(got.view(np.uint32), ref.view(np.uint32))


def test_minute_shard_reads_bounded_and_consumed_in_signed_order():
    from threading import Lock
    from time import sleep
    from wave1_szse_1b_data import read_minute_shards

    class Reader:
        def __init__(self):
            self.lock = Lock()
            self.active = self.maximum = 0

        def frame(self, rec, columns, *, day):
            with self.lock:
                self.active += 1
                self.maximum = max(self.active, self.maximum)
            sleep(.005 * (4-rec["i"] % 4))
            with self.lock:
                self.active -= 1
            return rec["i"]

    r = Reader()
    routes = [("source", {"i": i}, [i]) for i in range(13)]
    seq = list(read_minute_shards(r, "2024-07-01", routes, workers=1))
    concurrent = list(read_minute_shards(r, "2024-07-01", routes, workers=4))
    assert seq == concurrent
    assert 1 < r.maximum <= 4


def test_stacking_uses_complete_oof_and_strict_lagged_state():
    from wave1_szse_1b import stacking_inputs
    X = np.arange(5*3*378, dtype=np.float32).reshape(5, 3, 378)
    y = np.full((5,3), np.nan)
    y[:3] = 1.
    base = np.full_like(y, np.nan)
    base[1:4] = .25
    provenance = np.array([-1, 1, 2, 3, -1])
    sigma, cost = np.ones_like(y) * .02, np.ones_like(y) * .001
    features, labels = stacking_inputs(X, y, base, provenance, sigma, cost, 3, 4)
    assert features.shape == (5, 3, 37)
    np.testing.assert_array_equal(features[1:4,:,0], base[1:4].astype(np.float32))
    np.testing.assert_array_equal(features[:4,:,1:35], X[:4,:,344:])
    np.testing.assert_array_equal(features[:4,:,35], sigma[:4].astype(np.float32))
    np.testing.assert_array_equal(features[:4,:,36], cost[:4].astype(np.float32))
    assert np.isnan(features[4:]).all()
    assert np.isnan(labels[0]).all() and np.isnan(labels[3:]).all()
    np.testing.assert_array_equal(labels[1:3], y[1:3])
    provenance[1] = 2
    with pytest.raises(ValueError, match="In-sample"):
        stacking_inputs(X, y, base, provenance, sigma, cost, 3, 4)


def test_member_receipt_resume_and_fail_closed(tmp_path):
    from wave1_szse_1b_engine import save_member, read_member
    a = np.arange(16, dtype=np.float32).reshape(2,8)
    key = "morning--Arm-00--tree--20260918"
    assert read_member(tmp_path, key, "science", a.shape) is None
    np.testing.assert_array_equal(save_member(tmp_path, key, "science", a, {}), a)
    with pytest.raises(ValueError, match="overwrite"):
        save_member(tmp_path, key, "science", a, {})
    with pytest.raises(ValueError, match="identity"):
        read_member(tmp_path, key, "other", a.shape)
    f = tmp_path / (key + ".npy")
    f.write_bytes(f.read_bytes()[:-1] + b"x")
    with pytest.raises(ValueError, match="SHA"):
        read_member(tmp_path, key, "science", a.shape)


def frozen_member(seed=20260918, bin_seed=7):
    p = dict(max_bin=63, data_random_seed=bin_seed, device_type="cpu", num_threads=1,
             bin_construct_sample_cnt=200000, min_data_in_bin=3, verbosity=-1,
             feature_pre_filter=0, zero_as_missing=0, use_missing=1, enable_bundle=1,
             is_enable_sparse=1, learning_rate=.09, num_leaves=7, max_depth=4,
             min_data_in_leaf=5, feature_fraction=.7, bagging_fraction=.7, bagging_freq=1,
             lambda_l1=0., lambda_l2=0., objective="regression", seed=seed,
             bagging_seed=seed, feature_fraction_seed=seed, boosting="gbdt",
             deterministic=1, force_col_wise=1, force_row_wise=0,
             use_quantized_grad=0, boost_from_average=1)
    return dict(tree_id="tree", seed=seed, iteration=8, effective_parameters=p)


def test_native_bin_reuse_prefix_and_member_increment(tmp_path):
    pytest.importorskip("lightgbm")
    from wave1_szse_1b_engine import Fit, run_fits, params_for, bin_signature
    from wave1_szse_1b import compare_members

    rng = np.random.default_rng(123)
    X = rng.normal(size=(5, 80, 378)).astype(np.float32)
    pool = np.ones(X.shape[:2], bool)
    y = np.full(pool.shape, np.nan)
    y[:4] = X[:4,:,0] + .1 * X[:4,:,1]
    first, last = 4, 5
    m1, m2 = frozen_member(), frozen_member(20260919, 9)
    # Execution threads do not affect bin identity; sampling seeds do.
    assert bin_signature(params_for(m1, 1)) == bin_signature(params_for(m1, 16))
    assert bin_signature(params_for(m1, 1)) != bin_signature(params_for(m2, 1))

    def fits(members):
        return [Fit("morning", "base", X, y, "features", "base", "full", members, half=True),
                Fit("morning", "other", X, -y, "features", "base", "full", members)]
    cache = tmp_path / "members"
    a, _, r = run_fits(fits([(0,m1)]), pool, first, last, cache, "input", backend="lpt")
    assert r["dataset_groups"] == 1 and r["projection_groups"] == 1
    assert r["new_members"] == 2 and r["cache_hits"] == 0
    b, _, r = run_fits(fits([(0,m1),(1,m2)]), pool, first, last, cache, "input", backend="lpt")
    assert r["new_members"] == 2 and r["cache_hits"] == 2
    for k in a:
        np.testing.assert_array_equal(a[k][0].view(np.uint32), b[k][0].view(np.uint32))
    c, _, r = run_fits(fits([(0,m1),(1,m2)]), pool, first, last, tmp_path/"reference",
                       "input", backend="reference3")
    for k in b:
        proof = compare_members(b[k], c[k])
        assert proof["exact_components"] == proof["total_components"], proof
    _, _, r = run_fits(fits([(0,m1),(1,m2)]), pool, first, last, cache, "input",
                       backend="lpt", cache_only=True)
    assert r["new_members"] == 0 and r["cache_hits"] == 4


def test_different_training_rows_do_not_share_native_bins(tmp_path):
    pytest.importorskip("lightgbm")
    from wave1_szse_1b_engine import Fit, run_fits
    rng = np.random.default_rng(54)
    X = rng.normal(size=(5, 32, 378)).astype(np.float32)
    pool = np.ones(X.shape[:2], bool)
    y = np.full(pool.shape, np.nan)
    y[:4] = X[:4,:,0]
    z = y.copy()
    z[0,0] = np.nan
    jobs = [Fit("morning","one",X,y,"feature","base","full",[(0,frozen_member())]),
            Fit("close","two",X,z,"feature","base","full",[(0,frozen_member())])]
    _, _, r = run_fits(jobs,pool,4,5,tmp_path/"different","inputs",backend="lpt")
    assert r["dataset_groups"] == r["projection_groups"] == 2
