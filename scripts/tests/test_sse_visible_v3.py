from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'因子/algobench/src'))
sys.path.insert(0, str(ROOT/'因子/algobench/tests'))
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


def test_lifecycle_mask_and_distinct_placeholders_produce_same_public_attributes():
    source = pd.DataFrame(dict(order_id=[1,2], ord_type=['U','L'], submit_price_tick=[0,105000],
        effective_price_tick_pre=[99900,105000], submit_qty=[100,200],
        submit_ts=pd.to_datetime(['2026-06-30 09:30:00','2026-06-30 09:30:00.002']),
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
        'qty_ahead_pre': np.array([500.]), 'best_bid_tick_pre': np.array([99800.]),
        'best_ask_tick_pre': np.array([100300.])})
    arguments = dict(replacement_ids=np.array([2]), cancel_ids=np.array([1]), cancel_sequences=np.array([8]))
    expected_active = 1.-np.exp(-4./2.)
    for variant in ('px','act'):
        policy = VisibleV3Policy(facts(), variant=variant)
        policy.classic_scales[(2.,1.,2.)] = 2.
        profiles = {signature: (np.array([.99]), np.array([.8]), np.array([0.]))}
        result = policy.classic_profiles(profiles, SimpleNamespace(order_prestate=order,cancel_prestate=cancel), arguments)
        aggressive, retreat, queue = result[signature]
        assert aggressive[0] == (expected_active if variant == 'act' else .99)
        assert retreat[0] == 0.
        assert queue[0] == 1.-np.exp(-.5)
