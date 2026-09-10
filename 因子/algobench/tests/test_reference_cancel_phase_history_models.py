from pathlib import Path
import sys
import numpy as np
import pytest

ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'scripts'))
from reference_cancel_phase_history_models import reference_transform,design,metrics


def test_training_transform_and_shape_columns():
    x=np.array([[1.,5.],[3.,5.],[5.,5.]])
    s=np.array([0.,2.,4.]);d=np.array([-2.,0.,2.])
    t=reference_transform(x,s,d,[.5])
    assert t['x_center']==[3.,5.]
    assert t['x_scale'][1]==1.
    assert t['shape_cuts']==[2.]
    vx=np.array([[7.,5.]]);vs=np.array([6.]);vd=np.array([4.])
    shape=np.array([4.,4.])/np.std(s)
    expected=np.r_[1.,(vx[0]-[3.,5.])/t['x_scale'],shape,shape*4/np.std(d)]
    np.testing.assert_allclose(design(vx,vs,vd,t,'X+S+S*D')[0],expected)
    np.testing.assert_allclose(design(vx,vs,vd,t,'S')[0],np.r_[1.,shape])
    assert t['shape_cuts']==[2.]


def test_reference_metrics_and_small_cells():
    x=np.arange(40.)
    result=metrics(-2*x,x)
    assert result['pearson']==pytest.approx(-1.)
    assert result['spearman']==pytest.approx(-1.)
    assert result['mean_squared_error']==pytest.approx(np.mean(9*x*x))
    assert all(np.isnan(v) for v in metrics(x[:2],x[:2]).values())
    assert np.isnan(metrics(np.ones(40),x)['pearson'])
