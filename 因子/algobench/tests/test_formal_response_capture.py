from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from algobench.formal_engine import SharedArtifacts
from algobench.formal_impacts import MARKET_IMPACT_COLUMNS, MARKET_IMPACT_SCHEMA_VERSION, MARKET_IMPACT_STRENGTH_COLUMNS
from algobench.formal_pair_reducers import _response_winner_exactness_evidence
from algobench.formal_response_engine import (
    ResponseActionProfileSignature, ResponseArrayLocalBestReducer, ResponseBatchEvaluator,
    ResponseComputeGroup, ResponseKernelSignature, ResponseOutputSpec, ResponseReductionPlan,
    ResponseRuleSpec, ScoredPairArrays, build_pair_stock_context,
)


def capture_case(seed, mode, count=601):
    rng = np.random.default_rng(seed)
    ids = np.arange(12, dtype=np.int64) + 2**54
    origin = pd.Timestamp("2024-01-02 09:30")
    lifecycle = pd.DataFrame(dict(order_id=ids, submit_seq=np.arange(12, dtype=np.int64),
        submit_ts=origin + pd.to_timedelta(np.arange(12), unit="ms")))
    prestate = pd.DataFrame(dict(event_leg="cancel", action_order_id=ids, seq=np.arange(300, 312),
        qty_ahead_pre=np.arange(12, dtype=float) + 20))
    order_prestate = pd.DataFrame(dict(qty_ahead_pre=np.arange(12, dtype=float) + 10),
        index=pd.Index(ids, name="order_id"))
    strength_names = MARKET_IMPACT_STRENGTH_COLUMNS[:2]
    rows = []
    for event in range(129):
        for side in ("B", "S"):
            rows.append(dict(schema_version=MARKET_IMPACT_SCHEMA_VERSION, date="2024-01-02", code="000001",
                channel_no=1, shock_seq=event + 20, shock_ts=origin + pd.Timedelta(milliseconds=event),
                shock_event_pos=event, shock_etype="order", response_side=side,
                trigger_order_ids=tuple(ids[[event % 12, (event + 5) % 12]]) if event % 3 else (),
                **{name: float(rng.choice([0., .05, .2, .9, 1.])) if name in strength_names else 0.
                    for name in MARKET_IMPACT_STRENGTH_COLUMNS},
                normal_trade_qty=0., visible_trade_depth=0., short_volatility=0., normal_volatility=0.))
    context = build_pair_stock_context(SharedArtifacts(code="000001", date="2024-01-02", lifecycle=lifecycle,
        event_prestate=prestate, order_prestate=order_prestate, pair_candidates=None,
        market_impacts=pd.DataFrame(rows, columns=MARKET_IMPACT_COLUMNS)))
    signature = ("captured-response",)
    kernels = (ResponseKernelSignature(theta_wall_seconds=2., theta_events=1000., p=1.),
        ResponseKernelSignature(theta_wall_seconds=.5, theta_events=100., p=1.))
    rules = (ResponseRuleSpec(strength_names[0], "aggressive", "best_quote"),
        ResponseRuleSpec(strength_names[1], "retreat", "trade"),
        ResponseRuleSpec(strength_names[0], "queue", "best_quote"))
    profile = ResponseActionProfileSignature("capture", 1., 1., 1.)
    groups = tuple(ResponseComputeGroup("response_capture", "market_impact_exact_v1", signature,
        kernels[i % 2], profile, selected) for i, selected in enumerate(((rules[0],), (rules[1],),
            (rules[2],), rules[:2])))
    outputs = tuple(ResponseOutputSpec(("captured", i), "response_capture", "response_capture", group)
        for i, group in enumerate(groups))
    plan = ResponseReductionPlan(kernels, rules, groups, outputs)
    old = rng.integers(0, 6, count)
    new = rng.integers(6, 12, count)
    cancel_ns = (origin.value + (400000000 + old * 100000)).astype(np.int64)
    difference = rng.choice([100000, 200000, 1000000], count).astype(np.int64)
    columns = dict(channel_no=np.ones(count, dtype=np.int64), cancel_order_id=ids[old],
        cancel_seq=300 + old, cancel_ts=cancel_ns.view("datetime64[ns]"),
        replacement_order_id=ids[new], replacement_submit_seq=500 + new,
        replacement_submit_ts=(cancel_ns + difference).view("datetime64[ns]"),
        directed_price_change_ticks=rng.choice([-1., 0., .01, 1., 10.], count),
        cancel_remaining_before=np.full(count, 100.), replacement_submit_qty=rng.choice([20., 100., 200.], count),
        edge_score=rng.choice([0., .01, .1, .5, 1.], count), abs_delta_t_seconds=difference / 1e9,
        side=rng.choice(["B", "S"], count).astype(object), source_row=np.arange(count, dtype=np.int64))
    if mode == "ties":
        for name, value in columns.items():
            if name != "source_row":
                value[:] = value[0]
        columns["edge_score"][:] = .5
        columns["directed_price_change_ticks"][:] = 1.
    elif mode == "zero":
        columns["edge_score"][:] = 0.
    elif mode == "unavailable":
        columns["edge_score"][:] = .001
        columns["replacement_order_id"][::3] = 999
        columns["edge_score"][::3] = 1.
        columns["directed_price_change_ticks"][::3] = 10.
    elif mode == "nonfinite":
        columns["edge_score"][::7] = np.nan
        columns["edge_score"][1::7] = np.inf
        columns["directed_price_change_ticks"][::5] = np.nan
    return context, plan, signature, columns


@pytest.mark.parametrize("seed", range(6))
@pytest.mark.parametrize("mode", ["random", "ties", "zero", "unavailable", "nonfinite"])
def test_compact_response_preserves_complete_winner_capture_across_batches(seed, mode):
    context, plan, signature, columns = capture_case(seed, mode)
    rng = np.random.default_rng(seed + 271)
    orders = [rng.permutation(len(columns["edge_score"])) for _ in range(3)]
    observed = []
    for adaptive in (False, True):
        evaluator = ResponseBatchEvaluator(context=context, plan=plan, execution_mode="optimized",
            enable_adaptive_prelookup=adaptive, adaptive_prelookup_min_edges=1)
        reducers = {output.output_identity: ResponseArrayLocalBestReducer() for output in plan.outputs}
        for reducer in reducers.values():
            reducer.bind_context(context)
        snapshots = []
        for order in orders:
            frame = ScoredPairArrays({name: values[order] for name, values in columns.items()})
            outputs = evaluator.evaluate(None, {signature: frame})
            batch_snapshot = {}
            for key, reducer in reducers.items():
                reducer.consume_response(frame, outputs[key])
                winner = reducer.finish(stats=None)
                batch_snapshot[key] = winner, _response_winner_exactness_evidence(winner)
            snapshots.append(batch_snapshot)
        observed.append(snapshots)
    for expected, actual in zip(*observed):
        for key in expected:
            pd.testing.assert_frame_equal(expected[key][0], actual[key][0], check_exact=True)
            assert expected[key][1] == actual[key][1]


def test_complete_raw_bank_preserves_captured_artifacts_with_compact_responses(tmp_path, monkeypatch):
    from algobench.formal_engine import FormalFactorEngine
    from algobench.formal_pair_reducers import PairReducerSink
    from algobench.formal_derived_fragments import PreparedRawBankAudit
    from test_formal_structural_binding import test_full_raw_bank_runs_with_frozen_structural_binding
    init_engine = FormalFactorEngine.__init__
    init_sink = PairReducerSink.__init__
    init_evaluator = ResponseBatchEvaluator.__init__
    run = FormalFactorEngine.run_stock_day
    results = []
    for enabled in (False, True):
        def engine_init(self, *args, **kwargs):
            kwargs["config"] = replace(kwargs["config"], capture_exactness_evidence=True)
            init_engine(self, *args, **kwargs)
        def sink_init(self, *args, **kwargs):
            kwargs["enable_adaptive_response_prelookup"] = enabled
            init_sink(self, *args, **kwargs)
        def evaluator_init(self, *args, **kwargs):
            kwargs["adaptive_prelookup_min_edges"] = 1
            init_evaluator(self, *args, **kwargs)
        def stock_run(self, *args, **kwargs):
            result = run(self, *args, **kwargs)
            results.append(result)
            return result
        with monkeypatch.context() as patch:
            patch.setattr(FormalFactorEngine, "__init__", engine_init)
            patch.setattr(PairReducerSink, "__init__", sink_init)
            patch.setattr(ResponseBatchEvaluator, "__init__", evaluator_init)
            patch.setattr(FormalFactorEngine, "run_stock_day", stock_run)
            target = tmp_path / str(enabled)
            target.mkdir()
            test_full_raw_bank_runs_with_frozen_structural_binding(target, patch)
    expected, actual = results
    pd.testing.assert_frame_equal(actual.row, expected.row, check_exact=True)
    assert actual.exactness_evidence == expected.exactness_evidence
    for name in ("response_winner_exactness_evidence", "response_winner_exactness_sha256", "accepted_pair_rows"):
        assert actual.pair_reduction_telemetry[name] == expected.pair_reduction_telemetry[name]
    assert actual.audit_tables.keys() == expected.audit_tables.keys()
    for name in actual.audit_tables:
        a, b = actual.audit_tables[name], expected.audit_tables[name]
        if isinstance(a, PreparedRawBankAudit):
            assert a.logical_fingerprint == b.logical_fingerprint
            assert a.table.equals(b.table, check_metadata=True)
        else:
            pd.testing.assert_frame_equal(a, b, check_exact=True)
