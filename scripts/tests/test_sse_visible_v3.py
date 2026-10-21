from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'因子/algobench/src'))
sys.path.insert(0, str(ROOT/'因子/algobench/tests'))
sys.path.insert(0, str(ROOT/'scripts'))
from algobench.sse_visible_v3 import VisibleV3Policy, registration_rows, union_inventory
from algobench.visible_candidate_policy import active_policy


def facts():
    return pd.DataFrame([
        dict(order_id=1, side='B', quantity=100, has_add=True, initial_quantity=0,
             display_price=99900., execution_price=np.nan, first_time=pd.Timestamp('2026-06-30 09:30:00'), removed_cancel_seq=None),
        dict(order_id=2, side='B', quantity=100, has_add=False, initial_quantity=100,
             display_price=np.nan, execution_price=100100., first_time=pd.Timestamp('2026-06-30 09:30:00.003'), removed_cancel_seq=7),
    ]).set_index('order_id', drop=False)


def test_union_contains_57_members_in_four_families():
    inventory = union_inventory()
    assert list(map(len, inventory.values())) == [5, 10, 13, 29]
    assert len(set(member for members in inventory.values() for member in members)) == 57


def test_registration_covers_all_352_source_columns_and_has_independent_identities():
    columns = pd.read_csv(ROOT/'reports/2026-10/2026-10-20-sse-factor-logic-tiers-v2-columns.csv')
    rows = registration_rows(columns)
    frame = pd.DataFrame(rows)
    assert frame.source_column.nunique() == 352
    assert not frame.logical_factor.isin(['dm03', 'dm04']).any()
    assert frame.registration_identity.is_unique
    assert frame.loc[frame.logical_factor.isin(['f66','f68','f70','f76','f78','f81']), 'category'].eq(3).all()
    assert frame.drop_duplicates('source_column').category.value_counts().to_dict() == {1:46, 2:40, 3:254, 4:12}
    independent = ['f36','f99','f100','f104','f105','f109','f112','f113']
    assert frame.loc[frame.logical_factor.isin(independent),'version'].eq('shared').all()
    assert set(frame.loc[frame.logical_factor.isin(['f38','f41']),'version']) == {'px','act'}


def test_lifecycle_mask_and_distinct_placeholders_produce_same_public_attributes():
    source = pd.DataFrame(dict(order_id=[1,2], ord_type=['U','L'], submit_price_tick=[0,105000],
        effective_price_tick_pre=[99900,105000], submit_qty=[100,200],
        submit_ts=pd.to_datetime(['2026-06-30 09:30:00','2026-06-30 09:30:00.002'], format='mixed'),
        cancel_events=[[],[dict(seq=7, ts=pd.Timestamp('2026-06-30 09:30:00.003'), qty=100)]],
        cancelled_qty=[0,100], traded_qty=[0,100], fill_ratio=[0.,.5], cancel_ratio=[0.,.5]))
    snapshots = [VisibleV3Policy(facts(), variant='px', placeholder=value).lifecycle(source)
                 for value in (None, (0.,'M'), (-12345.,'UNKNOWN'))]
    for candidate in snapshots[1:]:
        pd.testing.assert_frame_equal(snapshots[0], candidate, check_exact=True)
    assert snapshots[0].ord_type.tolist() == ['L','V']
    assert snapshots[0].submit_qty.tolist() == [100,100]
    assert snapshots[0].cancelled_qty.tolist() == [0,0]
    assert source.submit_qty.tolist() == [100,200]
    assert active_policy() is None


def test_pure_pair_uses_deepest_execution_price_and_public_special_lane():
    policy = VisibleV3Policy(facts(), variant='px')
    source = dict(cancel_order_id=np.array([1]), replacement_order_id=np.array([2]),
        side=np.array(['B']), directed_price_change_ticks=np.array([np.nan]),
        old_price_tick=np.array([np.nan]), abs_price_diff_ticks=np.array([np.nan]))
    output = policy.prepare_pairs(source)
    assert output['old_price_tick'][0] == 999.
    assert output['directed_price_change_ticks'][0] == 2.
    assert np.isnan(source['directed_price_change_ticks'][0])


def test_response_variants_use_action_bbo_and_immediate_zero_queue():
    from algobench.formal_response_engine import ResponseActionProfileSignature
    signature = ResponseActionProfileSignature('replacement_action_profile_v1', 2., 1., 2.)
    order = SimpleNamespace(positions=lambda ids: np.array([0]), columns={
        'seq': np.array([6]), 'best_bid_tick_pre': np.array([99800.]),
        'best_ask_tick_pre': np.array([100000.])})
    cancel = SimpleNamespace(positions=lambda ids, seq: np.array([0]), columns={
        'qty_ahead_pre': np.array([500.]), 'qty': np.array([100.]), 'best_bid_tick_pre': np.array([99800.]),
        'best_ask_tick_pre': np.array([100300.])})
    arguments = dict(replacement_ids=np.array([2]), cancel_ids=np.array([1]), cancel_sequences=np.array([8]),
                     cancel_remaining=np.array([100.]))
    expected_active = 1.-np.exp(-1./2.)
    for variant in ('px','act'):
        policy = VisibleV3Policy(facts(), variant=variant)
        policy.classic_scales[(2.,1.,2.)] = 2.
        profiles = {signature: (np.array([.1]), np.array([.8]), np.array([0.]))}
        result = policy.classic_profiles(profiles, SimpleNamespace(order_prestate=order,cancel_prestate=cancel), arguments)
        aggressive, retreat, queue = result[signature]
        assert aggressive[0] == (expected_active if variant == 'act' else .1)
        assert retreat[0] == 1.
        assert queue[0] == 1.-np.exp(-.5)


def test_native_replay_state_is_preserved_while_factor_inputs_are_masked():
    from algobench.formal_engine import build_shared_artifacts
    from algobench.formal_artifact_graph import Artifact
    from algobench.data import events_from_tables
    from algobench.szse_replay import ReplayPlan
    from algobench.sse_visible_v3 import public_order_facts
    from algobench.cancel_phase_panel import WINDOW
    from test_visible_candidate_policy import inputs, CONFIG
    raw = inputs(True)
    plan = ReplayPlan.from_tables(*raw, day='2026-06-30')
    public = public_order_facts(plan, raw[1])
    events = events_from_tables(*raw, CONFIG, continuous_only=False, passthrough_vendor_side=True)
    kwargs = dict(window_spec=WINDOW, required_artifacts={Artifact.LIFECYCLE, Artifact.ORDER_PRESTATE},
                  event_replay_mode='fused', replay_plan=plan)
    original = build_shared_artifacts(events, **kwargs)
    from algobench.sse_visible_input import substitute_public_input
    factor_input = substitute_public_input(events, original, public, variant='act')
    masked_kwargs = {key: value for key, value in kwargs.items() if key != 'replay_plan'}
    masked = build_shared_artifacts(factor_input.events, factor_input=factor_input, **masked_kwargs)
    after = build_shared_artifacts(events, **kwargs)
    pd.testing.assert_frame_equal(original.lifecycle, after.lifecycle, check_exact=True)
    pd.testing.assert_frame_equal(original.event_prestate, after.event_prestate, check_exact=True)
    book = ['best_bid_tick_pre','best_ask_tick_pre','bid_depth_topn_pre','ask_depth_topn_pre']
    pd.testing.assert_frame_equal(original.event_prestate[book], masked.event_prestate[book], check_exact=True)
    order = masked.lifecycle.set_index('order_id').loc[20]
    assert order.ord_type == 'L' and order.submit_price_tick == 100000.
    assert masked.order_prestate.loc[20, 'qty_ahead_pre'] == 0.


def test_historical_frozen_contract_is_exact_and_does_not_change_shared_contracts():
    from copy import deepcopy
    import pytest
    from algobench.formal_parameter_contracts import PARAMETER_CONTRACTS
    from algobench.sse_visible_v3_parameters import historical_contracts
    source = deepcopy(PARAMETER_CONTRACTS)
    source['p03_depletion_scale']['observation'] = 'strongest_kernel_weighted_shock_observable_recovery_v2'
    source['f85_depth_scale']['estimator'] = 'positive_median_div_ln2_group_fallback'
    source['z12_depth_scales']['estimator'] = 'positive_median_div_ln2_stock_group_fallback'
    assert historical_contracts({'structural_calibration':{'parameter_contracts':source}}) == source
    assert PARAMETER_CONTRACTS['f85_depth_scale']['estimator'] == 'positive_median_group_fallback'
    source['f16_priority_scales']['estimator'] = 'other'
    with pytest.raises(ValueError, match='historical estimator names'):
        historical_contracts({'structural_calibration':{'parameter_contracts':source}})


def test_response_variants_reuse_common_member_scores_without_sharing_mutable_outputs():
    from algobench.formal_engine import ScoreParameters
    cache, calls = {}, []
    px = VisibleV3Policy(facts(),variant='px',shared_scores=cache)
    act = VisibleV3Policy(facts(),variant='act',shared_scores=cache)
    params = ScoreParameters(theta_wall_seconds=1., theta_events=10.)
    def compute():
        calls.append(1)
        return pd.Series([.3,.5],index=[1,2])
    first = px.score('f03_curg_hybrid_c',params,compute)
    first.iloc[0] = .9
    second = act.score('f03_curg_hybrid_c',params,compute)
    assert second.iloc[0] == .3 and len(calls) == 1
    act.score('f66_algo_ofi8_align_eventmatch_c',params,compute)
    assert len(calls) == 2


def test_conflicting_native_identity_cannot_supply_a_closure_witness():
    from run_sse_visible_v3_acceptance import closure_evidence
    from test_szse_visible_tables import frames
    order,trade,cancel = frames([(1,1,'B',100,9.99,'L','09:30:00'),
        (3,2,'B',100,9.99,'L','09:30:01')])
    repeated = order.iloc[[1]].copy()
    repeated['qty'] = 200
    source = pd.concat([order,repeated],ignore_index=True)
    original = source.copy(deep=True)
    evidence = closure_evidence([source,trade,cancel])
    assert evidence.successor(1,0,99) == 1
    assert evidence.successor(1,1,99) is None
    assert evidence.source_diagnostics['witness_rows_excluded_for_duplicate_identity'] == 2
    pd.testing.assert_frame_equal(source,original,check_exact=True)


def test_f36_execution_upgrade_is_not_suppressed_by_an_undisplayed_price_direction():
    from algobench.formal_engine import ScoreParameters
    artifact = SimpleNamespace(edges=pd.DataFrame(dict(chain_id=['one'],cancel_order_id=[1],
        replacement_order_id=[2],directed_price_change_ticks=[-10.])),
        chains=pd.DataFrame([dict(chain_id='one',order_ids=(1,2),edge_quality_mean=1.,
                                  node_count=2,quantity_conservation=1.)]))
    params = ScoreParameters(theta_wall_seconds=1.,theta_events=10.)
    for variant in ('px','act'):
        result = VisibleV3Policy(facts(),variant=variant).escalation_scores(artifact,{1:.1,2:1.},params)
        assert result['one'] > 0.


def test_canonical_view_masks_original_a_types_and_uses_first_public_message_time():
    source = pd.DataFrame(dict(etype=['order','order'],order_id=[1,2],ord_type=['U','L'],
        price_tick=[0,110000],qty=[100,200],seq=[1,2],
        ts=pd.to_datetime(['2026-06-30 09:30:00','2026-06-30 09:30:00.001'],format='mixed')))
    views = [VisibleV3Policy(facts(),variant='px',placeholder=value).canonical(source)
             for value in (None,(0.,'M'),(-12345.,'OTHER'))]
    for view in views[1:]:
        pd.testing.assert_frame_equal(views[0],view,check_exact=True)
    assert views[0].ts.iloc[1] == facts().first_time.iloc[1]
    assert views[0].ord_type.tolist() == ['L','V']


def test_union_a_child_purpose_uses_its_two_registered_members():
    from test_algorithm_purpose_factors import _fixture
    from algobench.algorithm_purpose_factors import build_algorithm_purpose_factors
    aggregation,mechanisms,scores,contexts,states,lifecycle,events,impacts = _fixture()
    scores['f32_reprice_c'] = np.ones(4)
    kwargs = dict(aggregation_context=aggregation,
        mechanisms=mechanisms,
        scorer_scores=scores,order_contexts=contexts,window_states=states,
        lifecycle=lifecycle,event_prestate=events,market_impacts=impacts)
    original = build_algorithm_purpose_factors(**kwargs)
    from algobench.formal_factor_input import FactorInputOptions
    visible = build_algorithm_purpose_factors(**kwargs, input_options=FactorInputOptions(union_a=True))
    assert original['p12_taker_child_execution'] > 0.
    assert visible['p12_taker_child_execution'] == 0.


def test_v3_engine_entry_requires_explicit_public_input():
    import pytest
    with pytest.raises(RuntimeError, match='substitute_public_input'):
        with VisibleV3Policy(facts(), variant='px').activate():
            pass


def test_column_summary_tracks_missing_state_separately_from_relative_error():
    from summarize_sse_visible_v3 import column_statistics
    result = column_statistics([0.,2.,np.nan],[1.,3.,4.],['000001','000002','000003'])
    assert result['scale'] == 1.
    assert result['maximum'] == 1. and result['maximum_code'] == '000001'
    assert result['missing_changes'] == 1
    assert result['affected_stock_days'] == 2
    assert result['affected_share'] == 1.
