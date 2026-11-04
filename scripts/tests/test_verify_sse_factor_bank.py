from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock,call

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


@pytest.mark.parametrize('change',[None,'entry','prepare','revision','duplicate','unpublished'])
def test_published_channel_command_keeps_original_guard(change):
    bank=Path('/task/A/factor-bank');script=Path('/published/run_sse_channel_production.py')
    argv=['python',str(script),'--channel-helper-revision','b'*40,'--entry','production','run',
        '--output',str(bank.parent),'--expected-revision','a'*40]
    if change=='entry':argv[5]='admission'
    elif change=='prepare':argv[6]='prepare'
    elif change=='revision':argv[3]='HEAD'
    elif change=='duplicate':argv+=['--output',str(bank.parent)]
    guard=dict(argv=argv);before=deepcopy(guard)
    published=Mock(side_effect=ValueError('unpublished') if change=='unpublished' else None)
    if change is None:
        checked_bank_command(guard,bank,dict(revision='a'*40),published=published)
        assert published.call_args_list==[call('b'*40,'run_sse_channel_production.py',script),
            call('b'*40,'run_sse_public340_factor_production.py',script.with_name('run_sse_public340_factor_production.py'))]
    else:
        with pytest.raises(ValueError):checked_bank_command(guard,bank,dict(revision='a'*40),published=published)
    assert guard==before
