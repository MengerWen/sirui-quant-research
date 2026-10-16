import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'scripts'))
from register_sse_visible_g1_v2 import build


def test_every_member_and_depth_definition_lists_classified_branches():
    branches, rows = build()
    assert len({b['member'] for b in branches}) == 59
    assert set(b['category'] for b in branches) == {'规则下界', '具体幅度', '只涉及类型'}
    assert all(b['condition'] and b['decision'] and b['source'] for b in branches)
    assert len(rows) == 270
    assert sum(r['column'].startswith('dm') for r in rows) == 4


def test_registered_payload_sha_is_reproducible_and_binds_original_parameters():
    _, rows = build()
    assert len({r['definition_sha256'] for r in rows}) == 270
    for r in rows:
        assert hashlib.sha256(r['definition_json'].encode()).hexdigest() == r['definition_sha256']
        d = json.loads(r['definition_json'])
        assert d['parameter_contract'] or r['column'].startswith('dm')
        assert d['column'] == r['column']
        assert r['v1_definition'] and r['v1_registration_identity']


def test_f19_preserves_certain_marketable_pure_replacement_without_price_imputation():
    branches, _ = build()
    selected = [b for b in branches if b['member'] == 'f19_c2mkt_c']
    assert {b['name'] for b in selected} == {'pair_types', 'pair_price_lane', 'marketability'}
    assert all(b['category'] != '具体幅度' for b in selected)


def test_multibranch_escalation_and_response_keep_active_component_separate():
    branches, _ = build()
    selected = {b['name'] for b in branches if b['member'] == 'f36_escalate_c'}
    assert {'price_magnitude', 'marketability', 'public_chain'} <= selected
    selected = {b['name'] for b in branches if b['member'] == 'f44_deplete_eventmatch_c'}
    assert {'price_magnitude', 'active_gain'} <= selected
