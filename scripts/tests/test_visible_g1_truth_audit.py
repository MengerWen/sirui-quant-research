from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_visible_candidate_policy import inputs, policy
from visible_g1_truth_audit import MemberTruthAudit


MEMBERS = ('f06_touchfleet_c', 'f19_c2mkt_c', 'f29_softrun_c')
LOGICS = dict(zip(MEMBERS, ('near_touch_fleeting', 'cancel_to_marketable', 'soft_repost_run')))


def make_audit(native=None):
    raw = inputs(True)
    visible, rules = policy(raw)
    audit = MemberTruthAudit(rules, visible, raw[0] if native is None else native, MEMBERS, LOGICS)
    return rules, audit


def test_member_certificates_keep_unknown_type_and_certain_marketability_distinct():
    _, audit = make_audit()
    summary = audit.summary()
    assert summary['contradictions'] == 0
    assert set(summary['members']) == set(MEMBERS)
    fleeting = summary['members']['f06_touchfleet_c']
    assert fleeting['qualification'] == dict(TRUE=0, FALSE=1, UNKNOWN=0)
    assert fleeting['branches']['limit_type']['counts']['UNKNOWN'] == 1
    assert summary['members']['f19_c2mkt_c']['qualification'] == dict(TRUE=1, FALSE=0, UNKNOWN=0)


def test_native_counterexample_is_reported_without_replacing_public_decision():
    raw = inputs(True)
    wrong = raw[0].copy()
    wrong.loc[wrong.order_id.eq(20), 'price'] = 9.99
    _, audit = make_audit(wrong)
    summary = audit.summary()
    assert summary['contradictions'] > 0
    assert summary['feasibility_conflicts']['native_limit_outside_feasible_set'] == 1
    assert summary['members']['f19_c2mkt_c']['conflicts']['contradiction'] > 0


def test_chain_audit_preserves_values_and_checks_all_three_relations():
    rules, audit = make_audit()
    frame = pd.DataFrame(dict(replacement_order_id=[20], old_price_tick=[1000.],
                              directed_price_change_ticks=[np.nan], side=['B']))
    with rules.scorer('f29_softrun_c', 'soft_repost_run'):
        expected = rules.price_signs(frame)
        with audit.activate():
            actual = rules.price_signs(frame)
    np.testing.assert_array_equal(actual, expected)
    summary = audit.summary()['members']['f29_softrun_c']
    counts = summary['branches']['matched_chain_price_relations']['counts']
    assert sum(counts.values()) == 3
    assert counts['FALSE'] == 1
    assert counts['UNKNOWN'] == 2
    assert summary['contradictions'] == 0


def test_unknown_public_depth_does_not_become_a_certain_negative():
    _, audit = make_audit()
    projected = pd.DataFrame([dict(order_key='2026-06-30:000001:1:20',A=-1,R2=0,Q=100,D1=0,D2=0,p2=0)])
    audit.audit_depth(projected)
    summary = audit.summary()
    assert summary['members']['dm09']['qualification'] == dict(TRUE=0,FALSE=0,UNKNOWN=1)
    assert summary['members']['dm10']['qualification'] == dict(TRUE=0,FALSE=1,UNKNOWN=0)
    assert summary['public_quality']['depth_book_unknown'] == 1
