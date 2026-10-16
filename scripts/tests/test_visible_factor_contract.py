from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / '因子/algobench/src'))
sys.path.insert(0, str(ROOT / '因子/algobench/tests'))

from algobench.formal_proxy_bank import build_formal_proxy_bank, reduce_source_projections
from algobench.visible_factor_contract import dependency_groups, legal_price_scenarios
from algobench.visible_order_flow import szse_visible_tables
from test_formal_proxy_bank import _inputs
from test_szse_visible_tables import frames, DAY
from test_formal_engine import _synthetic_events


def test_subset_source_reduction_is_bitwise_equal_to_complete_bank():
    registry, context, scores, contexts, states, purposes = _inputs()
    complete = build_formal_proxy_bank(registry=registry, aggregation_context=context,
        scorer_scores=scores, order_contexts=contexts, window_states=states, purpose_values=purposes)
    selected = {k: scores[k] for k in ('f04_fastcancel_1s_c', 'f26_aggburst_c', 'f02_cfrac_c')}
    subset = reduce_source_projections(registry=registry, aggregation_context=context, scorer_scores=selected)
    assert len(subset) == sum(len(registry.source_projections[k]) for k in selected)
    assert np.array_equal(np.array(list(subset.values())).view(np.uint64),
        np.array([complete.factor_values[k] for k in subset]).view(np.uint64))


def test_source_reduction_keeps_bank_bits_for_a_long_order_axis():
    from dataclasses import replace
    from test_formal_proxy_bank import _aggregation_context
    registry, _, _, contexts, states, purposes = _inputs()
    count = 16384
    context = _aggregation_context(tuple('B' if i % 3 else 'S' for i in range(count)))
    rng = np.random.default_rng(723)
    scores = {name:rng.random(count) for name in (*registry.scorers,*registry.diagnostics)}
    contexts = replace(contexts, order_ids=context.order_id,
        values=rng.random((count,len(contexts.ids))), coverage=np.ones((count,len(contexts.ids)),bool))
    complete = build_formal_proxy_bank(registry=registry, aggregation_context=context,
        scorer_scores=scores, order_contexts=contexts, window_states=states, purpose_values=purposes)
    selected = {name:scores[name] for name in ('f04_fastcancel_1s_c','f26_aggburst_c','f02_cfrac_c')}
    subset = reduce_source_projections(registry=registry, aggregation_context=context, scorer_scores=selected)
    assert np.array_equal(np.array(list(subset.values())).view(np.uint64),
        np.array([complete.factor_values[k] for k in subset]).view(np.uint64))


def test_legal_endpoints_preserve_visible_quantity_and_published_attributes():
    raw = frames([(1, 1, 'S', 200, 10., 'L', '09:29:00'),
                  (2, 2, 'B', 100, 9.99, 'L', '09:29:00'),
                  (3, 10, 'B', 100, 10., 'L', '09:30:00'),
                  (5, 20, 'B', 100, 9.98, 'L', '09:31:00')],
                 [(4, 10, 1, 100, 10., 'N', '09:30:00')])
    visible = szse_visible_tables(*raw, day=DAY, capture_price_context=True)
    variants, receipt = legal_price_scenarios(visible, day=DAY, code='000001',
        metadata=dict(prev_close=10., limit_down=9., limit_up=11.))
    assert receipt['counts']['pure_orders'] == receipt['counts']['changed_type'] == 1
    assert variants[0].set_index('order_id').loc[10, 'ord_type'] == 'L'
    assert variants[1].set_index('order_id').loc[10, 'ord_type'] == 'M'
    for variant in variants:
        pd.testing.assert_series_equal(variant.qty, visible.order.qty)
        known = visible.order.visible_has_add
        pd.testing.assert_frame_equal(variant.loc[known], visible.order.loc[known])
    assert pd.isna(visible.order.set_index('order_id').loc[10, 'price'])
    with pytest.raises(ValueError, match='certified daily price bounds'):
        legal_price_scenarios(visible, day=DAY, code='000001', metadata={})


def test_indirect_union_complement_is_P_dependent():
    frame = pd.read_csv(ROOT / 'reports/2026-10/2026-10-16-sse-factor-static-dependencies.csv')
    groups = dependency_groups(frame)
    assert groups.value_counts().to_dict() == {'G1': 276, 'G0': 80}
    assert groups[frame.column.str.startswith('f130_')].eq('G1').all()


def test_source_engine_computes_only_the_selected_registered_projection():
    from dataclasses import replace
    from algobench.formal_engine import EngineConfig, PreregisterCatalog
    from algobench.formal_scorers import build_formal_scorer_registry
    from algobench.cancel_phase_panel import WINDOW
    from algobench.visible_factor_contract import source_projection_engine
    catalog = PreregisterCatalog.from_path(ROOT / 'PLAN/factor_preregister_intraday_open5m_count_proxy_v2.yaml',
        frozen_parameters_path=None, window_spec=WINDOW)
    record = catalog.count_proxy_registry.source_records['f02_cfrac_c']
    selected = next(s for s in catalog.specifications if record in s.record_ids)
    params = {k: (1. if v == 'pending_calibration' else v) for k, v in selected.parameters.items()}
    catalog.specifications = tuple(replace(s, parameters=params) if s is selected else s for s in catalog.specifications)
    engine = source_projection_engine(catalog, build_formal_scorer_registry(),
        EngineConfig(phase='score', window_spec=WINDOW), [record])
    result = engine.run_stock_day(_synthetic_events(), date='2024-01-02', code='000001', source_projections_only=True)
    assert len(result.formal_columns) == 5
    assert all(c.startswith('f02_cfrac_c__') for c in result.formal_columns)
    assert len(result.telemetry) == 1 and result.telemetry[0].status == 'computed'
    assert result.pair_candidates is None
    assert result.proxy_bank_telemetry['output_scope'] == 'registered_source_projections'
