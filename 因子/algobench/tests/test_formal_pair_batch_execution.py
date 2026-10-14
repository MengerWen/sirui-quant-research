from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_pair_batch_execution import PairBatchExecution, pair_batch_execution, parallel_batch_slot
from algobench.formal_pair_reducers import PairReducerSink, PairReductionPlan, PairScoreSignature, TransformReductionSpec
from algobench.formal_bbo_matching import BboResponseCollector, BboResponseInputs


def test_extra_pair_cpu_slot_is_nonblocking_across_processes_and_released(tmp_path):
    settings = PairBatchExecution(3, str(tmp_path / "pair.lock"), minimum_rows=1)
    code = """import sys
from algobench.formal_pair_batch_execution import PairBatchExecution,parallel_batch_slot
with parallel_batch_slot(PairBatchExecution(3,sys.argv[1],1),1) as held: print(held)
"""
    def probe():
        result = subprocess.run([sys.executable, "-c", code, settings.parallel_lock], text=True,
            capture_output=True, timeout=20, env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()
    with parallel_batch_slot(settings, 1) as held:
        assert held and probe() == "False"
    assert probe() == "True"
    with parallel_batch_slot(settings, 0) as held:
        assert not held
    with parallel_batch_slot(PairBatchExecution(), 10**9) as held:
        assert not held


def source_fixture():
    from test_formal_bbo_matching import _fixture, _ts, PARAMS
    artifacts = _fixture()
    artifacts.lifecycle.loc[artifacts.lifecycle.order_id.ne(1), "submit_ts"] = _ts(2) + pd.Timedelta(milliseconds=10)
    artifacts.event_prestate = pd.DataFrame(dict(event_pos=[0, 1, 2, 3], seq=[20, 21, 22, 23],
        channel_no=[1]*4, ts=[_ts(1), _ts(1.001), _ts(1.5), _ts(1.501)],
        best_bid_tick_pre=[100, 101, 101, 101], best_ask_tick_pre=[104, 104, 104, 105]))
    shared = BboResponseInputs(artifacts)
    signature = PairScoreSignature.from_parameters(PARAMS, include_price=False)
    collectors = {}
    for index, logic in enumerate(("best_quote_response_own_bbo", "best_quote_response_opposite_bbo")):
        params = replace(PARAMS, registered_logic=logic)
        spec = TransformReductionSpec((logic,), logic, signature, params)
        collectors[spec] = BboResponseCollector(artifacts, params, inputs=shared)
        assert collectors[spec]._accumulator.prefer_direct_ranges
    return shared, signature, collectors


def test_parallel_pair_sources_keep_complete_bbo_graph_ties_and_counts(tmp_path, monkeypatch):
    from test_formal_bbo_matching import _pairs
    shared, signature, collectors = source_fixture()
    reference_shared, _, references = source_fixture()
    sink = PairReducerSink(PairReductionPlan((signature,)), response_execution_mode="optimized")
    sink._bbo_inputs, sink._bbo_collectors = shared, collectors
    barrier = threading.Barrier(3)
    counts = []
    for collector in collectors.values():
        original = collector.consume
        def consume(arrays, original=original):
            barrier.wait(timeout=10)
            original(arrays)
            counts.append("bbo")
        monkeypatch.setattr(collector, "consume", consume)
    def evaluate(view, arrays):
        barrier.wait(timeout=10)
        return {"score": float(arrays[signature].array("edge_score").sum())}
    sink._response_evaluator = SimpleNamespace(evaluate=evaluate)
    with pair_batch_execution(PairBatchExecution(3, str(tmp_path / "parallel.lock"), 1)):
        for weight in (.4, .9, .9):
            arrays = _pairs(edge_score=[weight])
            assert sink._consume_response_sources(SimpleNamespace(num_rows=1), {signature: arrays}, {signature: arrays}) == {"score": weight}
            for collector in references.values(): collector.consume(arrays)
            reference_shared.clear_batch()
    assert counts == ["bbo"]*6 and shared._cached_batch is None
    for actual, reference in zip(collectors.values(), references.values()):
        observed, expected = actual.finish(), reference.finish()
        pd.testing.assert_frame_equal(observed.matches, expected.matches, check_exact=True)
        np.testing.assert_array_equal(observed.best_positive, expected.best_positive)
        for key in ("positive_response_candidates", "penalty_rejected_candidates", "matching_graph_edges"):
            assert observed.telemetry[key] == expected.telemetry[key]


@pytest.mark.parametrize("failed", ["response", "first_bbo"])
def test_parallel_source_error_joins_all_work_without_serial_reconsumption(tmp_path, monkeypatch, failed):
    from test_formal_bbo_matching import _pairs
    shared, signature, collectors = source_fixture()
    sink = PairReducerSink(PairReductionPlan((signature,)), response_execution_mode="optimized")
    sink._bbo_inputs, sink._bbo_collectors = shared, collectors
    barrier, completed = threading.Barrier(3), []
    for position, collector in enumerate(collectors.values()):
        def consume(arrays, position=position):
            barrier.wait(timeout=10)
            completed.append(position)
            if failed == "first_bbo" and position == 0: raise ValueError("first BBO failed")
        monkeypatch.setattr(collector, "consume", consume)
    def evaluate(view, arrays):
        barrier.wait(timeout=10)
        if failed == "response": raise ValueError("response failed")
        return {}
    sink._response_evaluator = SimpleNamespace(evaluate=evaluate)
    settings = PairBatchExecution(3, str(tmp_path / "pair.lock"), 1)
    arrays = _pairs()
    with pair_batch_execution(settings), pytest.raises(ValueError, match="failed"):
        sink._consume_response_sources(SimpleNamespace(num_rows=1), {signature: arrays}, {signature: arrays})
    assert sorted(completed) == [0, 1] and shared._cached_batch is None
    with parallel_batch_slot(settings, 1) as held: assert held
