"""截面尺度、零尺度和并列秩的误差合同。"""
import importlib.util
from pathlib import Path
import sys

import numpy as np
import pytest


def error_table():
    scripts=Path(__file__).resolve().parents[3]/'scripts'
    sys.path.insert(0,str(scripts))
    spec=importlib.util.spec_from_file_location('closure_market_metrics',scripts/'run_sse_adapter_closure_market.py')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.error_table


def test_cross_section_scale_is_not_each_stocks_near_zero_value():
    result=error_table()(np.array([[0.],[1.],[2.],[3.]]),np.array([[.1],[1.1],[2.1],[3.1]]),['x']).iloc[0]
    assert result.scale==pytest.approx(1.5/1.349)
    assert result.scaled_p99==pytest.approx(.1/(1.5/1.349))
    assert result.relative_abs_S_max==pytest.approx(1e11)
    assert result.spearman==pytest.approx(1.)


def test_zero_iqr_falls_back_to_standard_deviation_and_constant_is_marked():
    s=np.column_stack(([0.,0.,0.,0.,0.,0.,0.,0.,10.],np.zeros(9)))
    h=s.copy();h[-1,1]=1.
    result=error_table()(s,h,['tail','constant']).set_index('column')
    assert result.loc['tail','scale_rule']=='standard_deviation_ddof0'
    assert result.loc['tail','scale']==pytest.approx(np.std(s[:,0]))
    assert result.loc['constant','zero_scale']
    assert np.isnan(result.loc['constant','scaled_p99'])
    assert np.isnan(result.loc['constant','spearman'])
