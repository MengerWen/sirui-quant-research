import numpy as np
import pandas as pd
import pytest
from algobench.sse_channel_effect import causal_kappa,adopt_kappa,corrected_event_distance,channel_regression


def test_causal_load_uses_available_prior_days_and_scales_corrected_distance():
    days=['2026-06-26','2026-06-29','2026-06-30']
    f=pd.DataFrame([dict(date=d,channel_no=c,reconstructed_window_messages=c*(999 if d==days[-1] else 10)) for d in days for c in range(1,7)])
    k,used=causal_kappa(f,days[-1],days)
    assert used==days[:2] and k[1]==pytest.approx(3.5)
    assert corrected_event_distance([1],[5],2).tolist()==[6]
    assert all(np.isnan(v) for v in causal_kappa(f,days[0],days)[0].values())
    with pytest.raises(ValueError,match='unique date/channel'):
        causal_kappa(pd.concat([f,f.iloc[:1]],ignore_index=True),days[-1],days)


def test_adoption_requires_every_explicit_threshold():
    assert adopt_kappa(.3,.1,.09)
    assert not adopt_kappa(.2,.1,.09)
    assert not adopt_kappa(.3,.1,.11)
    assert not adopt_kappa(np.nan,.1,.09)


def test_channel_regression_controls_board_and_activity_with_clustered_errors():
    pytest.importorskip('statsmodels')
    rng=np.random.default_rng(1);rows=[]
    for ch in range(1,7):
        for i in range(36):
            rows.append(dict(code=f'{ch}{i:05}',channel_no=ch,board_type='STAR' if i%2 else 'Main',
                log_trades_20d=float(i),window_trades=i+1,theta_events__median=np.exp(.2*ch+rng.normal(0,.01))))
    result=channel_regression(pd.DataFrame(rows))
    assert result['spread']==pytest.approx(1,abs=.02) and result['clusters']==216
