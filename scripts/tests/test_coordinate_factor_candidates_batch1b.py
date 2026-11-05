from pathlib import Path
import json
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import coordinate_factor_candidates_batch1b as c


def state(completed,scopes=(),status=None):
    text='\n'.join('drwxr-xr-x 2 wangly wangly 0 Nov 5 18:47 '+c.CGROUP+x for x in scopes)+'\n'
    text+=json.dumps(dict(completed=completed,expected=182))
    if status:text+='\n'+json.dumps(dict(status=status))
    return text


@pytest.mark.parametrize('returncode',[0,1,2])
def test_complete_progress_waits_for_the_exact_r03_scope_exit(returncode):
    assert c.classify(state(182,[c.EXPECTED_SCOPE]),'',0)['status']=='waiting'
    assert c.classify(state(182),'',returncode)['status']=='ready'


def test_incomplete_exit_stops_without_admitting_a_projection():
    value=c.classify(state(35),'complete.json: No such file',2)
    assert value['status']=='stopped' and value['completed']==35


def test_any_new_model_scope_stops_even_with_complete_progress():
    assert c.classify(state(182,['guard-sz344-b6-stage1-r04-example.scope']),'',0)['status']=='stopped'


def test_await_stage2_approval_is_sufficient_only_without_model_scope():
    assert c.classify(state(181,status='await_stage2_approval'),'',0)['status']=='ready'
    assert c.classify(state(181,[c.EXPECTED_SCOPE],status='await_stage2_approval'),'',0)['status']=='waiting'


def test_transport_failure_never_proves_the_scope_exited():
    assert c.classify('','connection failed',255)['status']=='read_error'
