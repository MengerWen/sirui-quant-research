from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sse_certification_r3_policy import report_state

def row(**kwargs):
    return dict(snapshot_only=False,canonical_events=10,production_replayed_events=10,
        w1_differences={},w3_differences={},w2={},failures=[],w4={'counts':{'existence_compared':1,'existence_equal':1}},**kwargs)

def test_recognized_strict_rule_rejection_is_not_an_implementation_failure():
    value=row();value.update(production_replayed_events=5,w2={'residual_before_level_exhaustion':1},
        failures=[dict(kind='production_replay_error',error='ValueError: SSE residual follows a non-exhausting execution: 1')])
    result=report_state(value)
    assert result['strict_rule_rejected'] and not result['unusable'] and not result['full_replay_available']

def test_complete_external_mismatch_is_unusable():
    value=row();value['w4']['counts']['existence_equal']=0
    assert report_state(value)['unusable_reasons']==['external_book_mismatch']

def test_unexplained_internal_failure_is_unusable():
    value=row();value['failures']=[dict(kind='canonical_mismatch')]
    assert report_state(value)['unusable_reasons']==['internal_implementation_error']
