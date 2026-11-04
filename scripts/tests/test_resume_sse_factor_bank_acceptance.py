import hashlib
import json
from types import SimpleNamespace

import pytest

from resume_sse_factor_bank_acceptance import monthly_reuse


@pytest.mark.parametrize('change',[None,'dates','revision','exit','entry','duplicate'])
def test_monthly_reuse_requires_completed_matching_scope(tmp_path,change):
    days=['2026-07-27'];dates=tmp_path/'dates.json';dates.write_text(json.dumps(days))
    bank=tmp_path/'A/factor-bank'
    argv=['python','scripts/reconcile_sse_factor_audits.py','--bank',str(bank),
        '--expected-revision','a'*40,'--date-file',str(dates)]
    guard=dict(argv=argv,exit_code=0,sentinel_exit_code=0,guard_error=None,killed_by_guard=False)
    if change=='dates':dates.write_text('["2026-07-28"]')
    elif change=='revision':argv[5]='b'*40
    elif change=='exit':guard['exit_code']=1
    elif change=='entry':argv[1]='another.py'
    elif change=='duplicate':argv+=['--bank',str(bank)]
    raw=json.dumps(guard).encode();location=tmp_path/'guard.json';location.write_bytes(raw)
    pointer=tmp_path/'guard-pointer.json';pointer.write_text(str(location))
    publication=SimpleNamespace(mount_root=str(tmp_path/'objects'))
    if change is None:
        result=monthly_reuse(pointer,publication,bank,'a'*40,days)
        assert result['passed'] and result['guard_sha256']==hashlib.sha256(raw).hexdigest()
        assert result['dates']==days and location.read_bytes()==raw
    else:
        with pytest.raises(ValueError):monthly_reuse(pointer,publication,bank,'a'*40,days)
