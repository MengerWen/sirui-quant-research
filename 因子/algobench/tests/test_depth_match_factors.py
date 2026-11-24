import math

import numpy as np
import pandas as pd
import pytest

from algobench.depth_match_factors import aggregate_depth_match, score_depth_match
from algobench.depth_match_registry import depth_match_columns


def order(**kw):
    r = dict(order_key='1', channel_no=1, seq=1, submit_ns=pd.Timestamp('2026-04-01 09:30').value,
             side=1, Q=200, D1=200, D2=300, p1=101, p2=102, A=1, R2=1, B1=0,
             E=1, excess_cancel=0, active_qty=200, lag_D1=100, lag_p1=101,
             lag_observable=True, state_reason='observed')
    r.update(kw)
    return r


def test_all_twelve_definitions_and_sides():
    rows = pd.DataFrame([order(), order(order_key='2', seq=2, Q=300, D1=300,
                                       submit_ns=pd.Timestamp('2026-04-01 09:30:00.500').value)])
    score, reasons = score_depth_match(rows)
    assert score.shape == (2, 12)
    assert score[0, :7].tolist() == [1, 1, 1, 0, 1, 1, 1]
    assert score[:, 7].tolist() == [0, 1]
    assert score[0, 8:10].tolist() == [0, 0]
    assert score[0, 10] == 1/32
    values, diag = aggregate_depth_match(rows)
    assert tuple(values) == depth_match_columns()
    assert values['dm12_persistent_buy'] == 0
    assert values['dm01_exact_buy'] == 1
    assert values['dm01_exact_sell'] == 0
    assert diag['N'] == 2


@pytest.mark.parametrize('q,d,expected', [(1300,1350,1), (100,199,1), (99,99,0), (1350,1350,0)])
def test_grid_floor(q,d,expected):
    assert score_depth_match(pd.DataFrame([order(Q=q,D1=d)]))[0][0,4] == expected


@pytest.mark.parametrize('q,expected', [(10000,1),(9950,.5),(9900,0),(1,0),(10001,0)])
def test_soft_support(q,expected):
    assert score_depth_match(pd.DataFrame([order(Q=q,D1=10000)]))[0][0,5] == expected


def test_two_levels_excess_and_price_cap():
    score, _ = score_depth_match(pd.DataFrame([order(Q=500), order(Q=300,R2=0,B1=1,excess_cancel=1),
                                              order(R2=0,B1=1)]))
    assert score[0,8] == 1
    assert score[1,9] == 1
    assert score[2,3] == 1
    with pytest.raises(ValueError, match='overflow'):
        score_depth_match(pd.DataFrame([order(D1=np.iinfo(np.int64).max,D2=1)]))


def test_adjacent_marketable_order_cannot_be_skipped():
    rows = [order(), order(order_key='2',seq=2,Q=199), order(order_key='3',seq=3,Q=300,D1=300)]
    assert score_depth_match(pd.DataFrame(rows))[0][2,7] == 0
    rows[1]['A'] = -1
    assert np.isnan(score_depth_match(pd.DataFrame(rows))[0][2,7])
    rows[1]['A'] = 0
    assert score_depth_match(pd.DataFrame(rows))[0][2,7] == 1


def test_missing_aggregation_and_empty_side():
    rows = pd.DataFrame([order(A=-1),order(order_key='2',seq=2)])
    values, diag = aggregate_depth_match(rows)
    assert values['dm01_exact_buy'] == .5
    assert diag['dm01_exact_buy__observable'] == 1
    assert diag['dm01_exact_buy__unknown'] == 1
    values, _ = aggregate_depth_match(rows.iloc[:1])
    assert math.isnan(values['dm01_exact_buy'])
    assert values['dm01_exact_sell'] == 0
    values, diag = aggregate_depth_match(pd.DataFrame())
    assert all(math.isnan(v) for v in values.values())
    assert diag['N'] == 0


def test_persistence_and_recency():
    rows = pd.DataFrame([order(order_key=str(i),seq=i,submit_ns=pd.Timestamp(f'2026-04-01 09:3{i}').value) for i in range(5)])
    values, _ = aggregate_depth_match(rows)
    assert values['dm12_persistent_buy'] == pytest.approx(1)
    assert score_depth_match(rows)[0][:,10].tolist() == [1/32,1/16,1/8,1/4,1/2]


@pytest.mark.parametrize('identified', [False, True])
def test_depth_values_keep_observability_while_omitting_row_reasons(identified):
    start = pd.Timestamp('2026-04-01 09:30').value
    frame = pd.DataFrame([
        order(seq=1, submit_ns=start, origin_observable=False, Q_observable=True),
        order(seq=2, submit_ns=start + 10, Q=250, D1=250, origin_observable=True, Q_observable=True),
        order(seq=3, submit_ns=start + 60_000_000_010, A=-1, side=-1,
            origin_observable=True, Q_observable=False, state_reason='missing_book'),
        order(seq=4, submit_ns=start + 60_000_000_020, Q=350, D1=350,
            origin_observable=True, Q_observable=True),
    ])
    frame.attrs.update(requires_identified_aggregate=identified, population_observable=True)
    expected, _ = aggregate_depth_match(frame)
    observed, diagnostics = aggregate_depth_match(frame.drop(columns='state_reason'), collect_diagnostics=False)
    assert diagnostics == {} and list(observed) == list(expected)
    assert np.array(list(observed.values())).tobytes() == np.array(list(expected.values())).tobytes()


def test_random_known_rows_against_scalar_reference():
    rng = np.random.default_rng(34)
    rows=[]
    for i in range(1000):
        d = int(rng.choice([100,199,200,300,1350,10000]))
        q = int(rng.choice([d,max(1,d-1),d+100,d//100*100 or 1]))
        a = int(rng.integers(2)); room = int(rng.integers(2)); e = int(rng.integers(2))
        rows.append(order(order_key=str(i),seq=i,Q=q,D1=d,A=a,R2=room,B1=a*(1-room),E=e,
                          side=int(rng.choice([-1,1])),submit_ns=order()['submit_ns']+i*1_000_000))
    frame = pd.DataFrame(rows)
    actual, _ = score_depth_match(frame)
    prior = {}
    for i,r in enumerate(rows):
        a,q,d = r['A'],r['Q'],r['D1']; exact = int(a and q==d)
        previous = prior.get(r['side'])
        repeat = int(exact and previous is not None and previous['Q']==previous['D1'] and q!=previous['Q'])
        expected = [exact,exact*r['E'],exact*r['R2'],exact*r['B1'],int(a and d>=100 and q==d//100*100),
                    (max(0.,1-(d-q)/(0.01*d)) if a and q<=d else 0.),exact*int(d!=r['lag_D1']),repeat,
                    int(a and r['R2'] and q==d+r['D2']),0,
                    exact*2**(-(300-i/1000)/60),exact]
        np.testing.assert_allclose(actual[i],expected,rtol=1e-12,atol=1e-14)
        if a:
            prior[r['side']] = r
    values, _ = aggregate_depth_match(frame)
    for side in ('buy','sell'):
        exact=values[f'dm01_exact_{side}']
        for name in ('dm02_confirmed','dm03_price_room','dm04_price_cap','dm07_fresh_match','dm08_adaptive_repeat','dm11_recent','dm12_persistent'):
            assert values[f'{name}_{side}'] <= exact+1e-14
        assert values[f'dm06_soft_under_{side}'] >= exact
