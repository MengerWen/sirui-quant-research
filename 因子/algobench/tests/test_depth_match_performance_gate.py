import pytest

from algobench.depth_match_run import gate_state, require_approval


@pytest.mark.parametrize('wall,status',[(29.999,'awaiting_human_approval'),(30.,'awaiting_human_approval'),
    (30.001,'performance_failed'),(None,'correctness_failed'),(float('nan'),'correctness_failed'),
    (-1,'correctness_failed'),(float('inf'),'correctness_failed')])
def test_gate_boundary(wall,status):
    assert gate_state(business=True,correctness=True,wall=wall)==status


def test_business_correctness_states_and_required_approval(tmp_path):
    assert gate_state(business=False,correctness=False,wall=1)=='business_failed'
    assert gate_state(business=True,correctness=False,wall=1)=='correctness_failed'
    with pytest.raises(ValueError,match='approval'):
        require_approval(None,None,revision='a'*40,config={})
