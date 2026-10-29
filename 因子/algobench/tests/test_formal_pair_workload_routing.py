from types import SimpleNamespace

import numpy as np
import pytest

from algobench.formal_pair_native import PairNativeExecution, current_pair_native_execution, pair_native_execution
from algobench.formal_pair_workload_routing import pair_stock_native_scope, route_stock_pairs, current_stock_pair_route


@pytest.mark.parametrize('threshold,selected', [(6,True),(7,False)])
def test_stock_route_reuses_prepared_axes_and_restores_context(threshold, selected):
    prepared = SimpleNamespace(
        orders=np.rec.array([(1,), (2,)],dtype=[('submit_ts_ns','<i8')]),
        cancels=np.rec.array([(1,), (2,), (3,)],dtype=[('cancel_ts_ns','<i8')]))
    settings=PairNativeExecution(enabled=True,build_manifest='explicit',production_algorithms=True,
        minimum_stock_workload=threshold)
    with pair_native_execution(settings):
        with pytest.raises(RuntimeError,match='scope exit'):
            with pair_stock_native_scope():
                assert not current_pair_native_execution().enabled
                actual,record=route_stock_pairs(None,prepared,3.)
                assert actual is prepared and record['workload']==6
                assert record['native_selected'] is selected
                assert current_pair_native_execution().enabled is selected
                assert current_stock_pair_route()==record
                raise RuntimeError('scope exit')
        assert current_pair_native_execution()==settings
        assert current_stock_pair_route() is None
    assert not current_pair_native_execution().enabled


def test_disabled_route_has_no_preparation_or_scope_state():
    prepared=object()
    with pair_stock_native_scope():
        actual,record=route_stock_pairs(None,prepared,3.)
        assert actual is prepared and record is None


def test_production_native_pairs_keep_the_shared_single_worker_budget():
    from algobench.formal_factor_native_execution import native_factor_settings
    resources=dict(shared_compute_budget=True,pair_batch_workers=1,
        native_pair_engine=dict(enabled=True,build_manifest='explicit',production_algorithms=True,
            minimum_stock_workload=123,threads=1))
    ledger=object()
    settings,parent_bytes=native_factor_settings(resources,ledger=ledger)
    assert settings.ledger is ledger and settings.production_algorithms
    assert not settings.fused_stock and parent_bytes==0
    resources['native_pair_engine']['parent_memory_bytes']=1
    with pytest.raises(ValueError,match='parent reservations'):
        native_factor_settings(resources)
