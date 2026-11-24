from types import SimpleNamespace
import numpy as np
import pandas as pd
import pytest
from algobench.formal_sse_pair_dispatch import sse_pair_workload
from algobench.formal_sse_pair_dispatch import sse_pair_dispatch_execution,sse_pair_backend,load_sse_pair_policy
from algobench.formal_pair_native import PairNativeExecution, current_pair_native_execution, pair_native_execution


@pytest.mark.parametrize('threads', [4, 8, 16])
def test_parallel_stock_probe_reserves_first_partition_and_final_graph(threads):
    from algobench.formal_sse_pair_dispatch import stock_probe_settings, stock_stream_settings

    identity = dict(path='/frozen/BUILD.json', max_input_rows=24_000)
    ledger = object()
    execution, parent_bytes = stock_probe_settings(identity, threads, ledger)
    assert execution.ledger is ledger
    assert execution.logical_partitions == 16 and execution.threads == threads
    assert execution.partition_graph_bytes <= execution.partition_state_bytes
    assert parent_bytes == (execution.root_state_bytes + execution.partition_state_bytes
                            + execution.finalization_state_bytes + 2*execution.maximum_workspace_bytes)
    assert stock_stream_settings(identity, 24_001) is None


def test_single_stock_probe_reuses_bounded_ordinary_execution():
    from algobench.formal_sse_pair_dispatch import stock_probe_settings, stock_stream_settings

    identity = dict(path='/frozen/BUILD.json', max_input_rows=24_000, memory_reservation_bytes=1536*1024**2)
    usual = stock_stream_settings(identity, 24_000)
    execution, reservation = stock_probe_settings(identity, 1, ledger=object())
    assert execution == usual
    assert execution.direct_stock
    assert reservation == execution.maximum_state_bytes + 2*execution.maximum_workspace_bytes
    assert stock_stream_settings(identity, 24_001) is None


def value(submit,cancel):
    return SimpleNamespace(lifecycle=pd.DataFrame({'submit_ts':pd.to_datetime(submit)}),
        event_prestate=pd.DataFrame({'event_leg':['cancel']*len(cancel),'ts':pd.to_datetime(cancel)}))


def test_workload_reuses_inclusive_symmetric_time_window_and_retains_repeated_cancels():
    day=pd.Timestamp('2026-06-30 09:30:00')
    submitted=[day,day+pd.Timedelta(seconds=3.11),day+pd.Timedelta(seconds=6.22,nanoseconds=1)]
    cancels=[day+pd.Timedelta(seconds=3.11)]*2
    assert sse_pair_workload(value(submitted,cancels))==4
    assert sse_pair_workload(value(list(reversed(submitted)),cancels))==4


def test_workload_preserves_empty_axis_and_rejects_missing_clocks():
    assert sse_pair_workload(value([],[]))==0
    with pytest.raises(ValueError,match='complete'):
        sse_pair_workload(value([pd.NaT],[]))


def test_sse_backend_separates_h2_threshold_from_h3_and_restores_after_failure():
    date=pd.Timestamp('2026-06-30 09:30:00')
    public=value([date,date],[date,date])
    configuration=dict(policy=dict(minimum_workload=dict(kernel=4,structural=None)),
        native_options=dict(enabled=True,production_algorithms=True,threads=1,logical_partitions=1,
            build_manifest='/frozen/BUILD.json'))
    with sse_pair_dispatch_execution(configuration) as routes:
        with sse_pair_backend(public,structural=False):
            assert current_pair_native_execution().enabled
            assert current_pair_native_execution().production_algorithms
        with sse_pair_backend(public,structural=True):
            assert not current_pair_native_execution().enabled
        with sse_pair_backend(value([date],[date]),structural=False):
            assert not current_pair_native_execution().enabled
        with pytest.raises(RuntimeError),sse_pair_backend(public,structural=False):
            raise RuntimeError('collection error')
        assert not current_pair_native_execution().enabled
    assert [r['native_selected'] for r in routes]==[True,False,False,True]
    with sse_pair_dispatch_execution(None),sse_pair_backend(public,structural=False):
        assert not current_pair_native_execution().enabled


def test_kernel_dispatch_leaves_frozen_structural_backend_in_place():
    outer = PairNativeExecution(enabled=True, fused_stock=True,
                                build_manifest='/frozen/structural/BUILD.json')
    configuration = dict(policy=dict(minimum_workload=dict(kernel=4, structural=None)),
                         native_options=dict(enabled=True, production_algorithms=True,
                                             build_manifest='/frozen/kernel/BUILD.json'))
    with pair_native_execution(outer), sse_pair_dispatch_execution(configuration) as routes:
        with sse_pair_backend(None, structural=True):
            assert current_pair_native_execution() is outer
    assert routes == [dict(phase='structural', workload=None, minimum_workload=None, native_selected=False)]


def test_policy_binds_execution_thresholds_and_rejects_scientific_gates(tmp_path):
    import json,hashlib
    policy=dict(schema_version='sse-pair-dispatch-v1',
        workload_proxy='public_order_cancel_time_window_upper_bound_3p11s',
        minimum_workload=dict(kernel=80_000_000,structural=None),component_evidence='component.json')
    path=tmp_path/'policy.json'
    path.write_text(json.dumps(policy),encoding='utf-8')
    assert load_sse_pair_policy(path)==dict(policy=policy,sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    policy['quantity_gate_fraction']=.2
    path.write_text(json.dumps(policy),encoding='utf-8')
    with pytest.raises(ValueError,match='execution contract'):
        load_sse_pair_policy(path)
