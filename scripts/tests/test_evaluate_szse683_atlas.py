import sys
import json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import evaluate_szse683_atlas as atlas
import evaluate_szse_model328_factors as core
from algobench.formal_corrected344_manifest import CURRENT_METHOD_REGISTRY, CURRENT_METHOD_SCOPE, load_corrected344_manifest


def test_current_registry_and_segment_periods():
    rows = core.metadata(load_corrected344_manifest(CURRENT_METHOD_SCOPE), registry_path=CURRENT_METHOD_REGISTRY, expected_count=344)
    assert len(rows) == 344
    assert sum(r['source'] == 'old' for r in rows) == 272
    periods = atlas.period_list(['2026-06-30', '2026-07-01', '2026-10-30'])
    assert periods[0] == dict(id='full', start='2026-06-30', end='2026-10-30')
    assert [r['id'] for r in periods if 'Q' in r['id']] == ['2026Q2', '2026Q3', '2026Q4']


def test_segment_scatter_and_distribution_use_same_rows(tmp_path):
    x = np.array([.1, .2, .3, .8, .9])
    np.save(tmp_path/'matrix.npy', x[:, None])
    np.save(tmp_path/'custom-labels.npy', [1., 2., 3., 80., 90.])
    core.STATE.clear()
    core.STATE.update(scratch=tmp_path, metadata=[{}], masks=[np.array([True])],
        row_mask=np.array([True, True, True, False, False]), label_path=tmp_path/'custom-labels.npy',
        daily=dict(ic=np.zeros((1,1,2)), health=np.array([[[3,3,0,3,3]]]),
            groups=np.zeros((1,1,50,3)), spreads=np.zeros((1,1,3)), bins=np.zeros((1,1,100,4)),
            diagnostics=np.zeros((1,1,10,7)), under=np.zeros((1,1)), over=np.zeros((1,1))))
    result = core.factor_worker(0)
    assert result['details']['ols']['n'] == 3
    np.testing.assert_allclose(result['details']['ols']['beta'], 10.)
    np.testing.assert_allclose(result['details']['distribution']['mean'], .2)
    assert result['details']['scatter']['full']['included'] == 3


def test_daily_correlation_export_keeps_missing_pairs(tmp_path):
    correlations=np.array([[[1.,.2],[.2,np.nan]],[[1.,.6],[.6,np.nan]]])
    path=tmp_path/'overlap.json'
    atlas.write(path,{'segments':{'full':atlas.mean_daily_correlation(correlations)}})
    result=json.loads(path.read_text())['segments']['full']
    assert result['valid_days']==[[2,2],[2,0]]
    assert result['mean'][1][1] is None
    np.testing.assert_allclose(result['mean'][0],[1.,.4])
