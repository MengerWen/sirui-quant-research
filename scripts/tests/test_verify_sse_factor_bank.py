from copy import deepcopy
from pathlib import Path

import pytest

from verify_sse_factor_bank import checked_bank_command


@pytest.mark.parametrize('change',['bank','revision','duplicate','prepare'])
def test_bank_acceptance_binds_the_actual_completed_production_command(change):
    bank=Path('/home/wenjie/hdd-store/outputs/sirui/run/A/factor-bank')
    guard=dict(argv=['/runtime/python','/repo/scripts/run_sse_public340_factor_production.py','run',
        '--output',str(bank.parent),'--expected-revision','a'*40])
    preflight=dict(revision='a'*40)
    checked_bank_command(guard,bank,preflight)
    changed=deepcopy(guard)
    if change=='bank':changed['argv'][4]='/another/run/A'
    elif change=='revision':changed['argv'][6]='b'*40
    elif change=='duplicate':changed['argv']+=['--output',str(bank.parent)]
    else:changed['argv'][2]='prepare'
    with pytest.raises(ValueError):checked_bank_command(changed,bank,preflight)
