from pathlib import Path
import sys
import pytest
ROOT=Path(__file__).resolve().parents[3]
sys.path.insert(0,str(ROOT/'scripts'))
from seal_cancel_phase_prescreen_history import validate_completion


@pytest.mark.parametrize('fault',[None,'authorization','dates','scope','failed','hash'])
def test_seal_requires_complete_accepted_scope(fault):
    dates=[f'd{i:03}' for i in range(601)]
    completion=dict(status='complete',history_authorized=True,dates=dates,contract_hash='frozen')
    day=dict(passed=True,days=601,contract_hash='frozen')
    summary=dict(passed=True,contract_hash='frozen')
    models=dict(passed=True,transforms_verified=5088,reference_models=480,contract_hash='frozen')
    research=dict(passed=True,days=601);inventory=[dict(date=d) for d in dates]
    if fault=='authorization':completion['history_authorized']=False
    if fault=='dates':inventory.pop()
    if fault=='scope':models['reference_models']=479
    if fault=='failed':day['passed']=False
    if fault=='hash':models['contract_hash']='changed'
    args=(completion,day,summary,models,research,inventory)
    if fault:
        with pytest.raises(ValueError):validate_completion(*args)
    else:validate_completion(*args)
