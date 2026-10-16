from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'因子/algobench/src'))
sys.path.insert(0, str(ROOT/'因子/algobench/tests'))
from algobench.visible_candidate_policy import VisibleCandidatePolicy, active_policy
from algobench.visible_order_flow import szse_visible_tables
from algobench.formal_engine import build_shared_artifacts
from algobench.formal_memory_pairs import MemoryPairCandidateStore, MemoryPairCandidateSink
from algobench.formal_scorers import score_cancel_to_marketable
from algobench.formal_engine import ScoreParameters
from algobench.formal_pairing import iter_scored_pair_frames
from algobench.formal_artifact_graph import Artifact
from algobench.cancel_phase_panel import WINDOW
from algobench.data import events_from_tables
from algobench.config import BenchConfig
from test_szse_visible_tables import frames, DAY

CONFIG = BenchConfig(raw={'runtime': {'price_scale': 10000}}, path=Path(__file__),
    output_root=ROOT/'.artifacts', lowlat_src=ROOT/'因子/lowlat/src',
    snapshot_src=ROOT/'lv2_snapshot_workspace/src', config_hash='synthetic')


def inputs(pure=False):
    orders = [(1, 1, 'B', 1000, 9.99, 'L', '09:29:00'),
              (2, 2, 'S', 100, 10., 'L', '09:29:00'),
              (3, 3, 'S', 1000, 10.01, 'L', '09:29:00'),
              (4, 10, 'B', 100, 9.99, 'L', '09:30:00'),
              (6, 20, 'B', 100, 10. if pure else 9.99, 'L', '09:30:00.002')]
    trades = [(7, 20, 2, 100, 10., 'N', '09:30:00.002')] if pure else []
    return frames(orders, trades, [(5, 10, 'B', 100, '09:30:00.001')])


def policy(raw, version=2):
    visible = szse_visible_tables(*raw, day=DAY, capture_price_context=True)
    return visible, VisibleCandidatePolicy(visible, day=DAY, code='000001',
        metadata=dict(prev_close=10., limit_down=9., limit_up=11.), version=version)


def test_replay_fields_are_isolated_from_scorer_lifecycle():
    visible, rules = policy(inputs(True))
    replay = rules.replay_order(visible.order)
    assert replay.set_index('order_id').loc[20, 'ord_type'] == 'M'
    with rules.activate():
        events = events_from_tables(replay, visible.trade, visible.cancel, CONFIG,
            continuous_only=False, passthrough_vendor_side=True)
        artifacts = build_shared_artifacts(events, window_spec=WINDOW,
            required_artifacts={Artifact.LIFECYCLE, Artifact.ORDER_PRESTATE})
    row = artifacts.lifecycle.set_index('order_id').loc[20]
    assert row.ord_type == 'V'
    assert np.isnan(row.submit_price_tick)
    assert active_policy() is None


def test_memory_candidates_reuse_canonical_schema_without_pair_files(tmp_path):
    raw = inputs(False)
    visible, rules = policy(raw)
    events = events_from_tables(*raw, CONFIG, continuous_only=False, passthrough_vendor_side=True)
    original = build_shared_artifacts(events, window_spec=WINDOW,
        pair_candidate_staging_path=tmp_path/'original.parquet')
    with rules.activate():
        result = build_shared_artifacts(events, window_spec=WINDOW,
            pair_candidate_staging_path=tmp_path/'visible.parquet')
    assert isinstance(result.pair_candidates, MemoryPairCandidateStore)
    assert not (tmp_path/'visible.parquet').exists()
    pd.testing.assert_frame_equal(original.pair_candidates.to_frame(include_derived=True),
        result.pair_candidates.to_frame(include_derived=True), check_exact=True)
    original.pair_candidates.close()
    result.pair_candidates.close()


def test_f19_accepts_proved_marketable_pure_replacement_before_local_best():
    visible, rules = policy(inputs(True))
    with rules.activate():
        events = events_from_tables(rules.replay_order(visible.order), visible.trade, visible.cancel, CONFIG,
            continuous_only=False, passthrough_vendor_side=True)
        artifacts = build_shared_artifacts(events, window_spec=WINDOW)
        params = ScoreParameters(theta_wall_seconds=1., theta_events=10., theta_qty=1.,
            theta_price=1., matching='match_local_best', sequence='seq_cancel_first')
        with rules.scorer('f19_c2mkt_c', 'cancel_to_marketable'):
            result = score_cancel_to_marketable(artifacts, params)
    assert result.scores.loc[20] > 0
    assert rules.counts['f19_c2mkt_c']['TRUE'] > 0
    artifacts.pair_candidates.close()


def test_amount_qualification_precedes_pair_competition():
    visible, rules = policy(inputs(True))
    frame = pd.DataFrame(dict(replacement_order_id=[20, 3], edge_score=[1., .5]))
    with rules.scorer('f14_pricesave_c', 'price_saving_repost'):
        selected = rules.filter_pairs(frame)
    assert selected.replacement_order_id.tolist() == [3]
    assert rules.counts['f14_pricesave_c']['requires_A_excluded'] == 1


def test_vector_qualification_matches_scalar_decisions_and_occurrence_counts():
    from algobench.visible_order_predicates import Truth
    visible, rules = policy(inputs(True))
    # 重复候选保留原行序和按出现次数计数，未知资格与假资格均排除。
    rules.pure_ids = frozenset((20, 21, 22))
    rules.certificates = {20: Truth.TRUE, 21: Truth.FALSE, 22: Truth.UNKNOWN}
    rules._pure_index = pd.Index([20, 21, 22], dtype='int64')
    rules._certificate_array = np.array([1, 0, -1], dtype=np.int8)
    frame = pd.DataFrame(dict(replacement_order_id=[22, 20, 3, 21, 20, 22], score=[1., 2., 3., 4., 5., 6.]))
    expected = frame.loc[[False, True, True, False, True, False]].copy()
    with rules.scorer('f19_c2mkt_c', 'cancel_to_marketable'):
        selected = rules.filter_pairs(frame)
    pd.testing.assert_frame_equal(selected, expected, check_exact=True)
    assert rules.counts['f19_c2mkt_c'] == dict(TRUE=2, FALSE=1, UNKNOWN=2)


def test_memory_sink_rejects_budget_overrun_without_spill():
    import pyarrow as pa
    sink = MemoryPairCandidateSink(maximum_bytes=1)
    with pytest.raises(MemoryError, match='no candidate rows persisted'):
        sink.consume(pa.record_batch([pa.array([1])], names=['value']))
    sink.abort(RuntimeError('budget'))
    assert not sink.batches


@pytest.mark.parametrize('pure', [False, True])
def test_stock_day_memory_source_uses_store_scoring_for_stream_configuration(tmp_path, pure):
    from algobench.formal_engine import EngineConfig, FormalFactorEngine, PreregisterCatalog
    from algobench.formal_scorers import build_formal_scorer_registry
    from test_formal_engine import _synthetically_calibrated_document

    document = _synthetically_calibrated_document()
    document['records'] = [r for r in document['records'] if r['base_logic'] == 'soft_repost']
    catalog = PreregisterCatalog.from_document(document)
    results = {}
    for mode in ('store', 'stream'):
        visible, rules = policy(inputs(pure))
        engine = FormalFactorEngine(catalog=catalog,
            scorer_registry=build_formal_scorer_registry(),
            config=EngineConfig(phase='score', pair_scoring_mode=mode, output_root=tmp_path/mode))
        with rules.activate():
            events = events_from_tables(rules.replay_order(visible.order), visible.trade,
                visible.cancel, CONFIG, continuous_only=False, passthrough_vendor_side=True)
            results[mode] = engine.run_stock_day(events, date=DAY, code='000001')
        assert isinstance(results[mode].pair_candidates, MemoryPairCandidateStore)
        assert results[mode].pair_candidates._pair_scoring_mode == 'store'
    columns = [c for c in results['store'].row if c != 'config_hash']
    pd.testing.assert_frame_equal(results['store'].row[columns],
        results['stream'].row[columns], check_exact=True)
    assert results['store'].telemetry == results['stream'].telemetry
    for result in results.values():
        result.pair_candidates.close()
