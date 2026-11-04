from pathlib import Path
import json
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

from continue_sse_factor_after_bbo import full_stock_command, await_guard


def source():
    return ['python','/published/recover_sse_bbo_exclusive.py','stock',
        '--date','2026-07-27','--code','688825','--control','/old/control','--output','/old/output',
        '--attempt','old','--hot','/same/hot','--f40-cache-root','/same/f40',
        '--admission-inventory','/same/inventory','--bbo-checkpoint-root','/same/bbo',
        '--helper-revision','original-validated-helper','--save-stock-result']


def test_continuation_preserves_frozen_sources_and_requires_all_side_reuse():
    old=source();actual=full_stock_command(old,Path('/new/control'),Path('/new/output'),'next')
    assert old==source()
    for flag in ('--hot','--f40-cache-root','--admission-inventory','--bbo-checkpoint-root','--helper-revision'):
        assert actual[actual.index(flag)+1]==old[old.index(flag)+1]
    assert actual[actual.index('--control')+1]==str(Path('/new/control'))
    assert actual[actual.index('--output')+1]==str(Path('/new/output'))
    assert '--save-stock-result' in actual and actual.count('--require-bbo-reuse')==1


@pytest.mark.parametrize('change',[('date','2026-11-02'),('code','600000'),('helper','recover_sse_bbo_grid.py')])
def test_continuation_rejects_different_stock_date_or_side_only_entry(change):
    values=source();key,value=change
    if key=='helper':values[1]='/published/'+value
    else:values[values.index('--'+key)+1]=value
    with pytest.raises(ValueError):full_stock_command(values,Path('/new/control'),Path('/new/output'),'next')


@pytest.mark.parametrize('storage',['local','object'])
@pytest.mark.parametrize('change',[None,'argv','revision','exit'])
def test_completed_side_receipt_retains_identity_and_success_checks(tmp_path,storage,change):
    source=tmp_path/'source';(source/'guards').mkdir(parents=True)
    command=['python','run_guarded.py','--','python','recover.py']
    launch=dict(command=command,production_revision='frozen-revision')
    (source/'launch.json').write_text(json.dumps(launch))
    mount=tmp_path/'hdd-store'
    location=(mount if storage=='object' else tmp_path/'local')/'guard.json'
    (source/'guards/last-side.json').write_text(str(location))
    receipt=dict(argv=command[3:],git_revision='frozen-revision',exit_code=0,
        guard_error=None,killed_by_guard=False,sentinel_exit_code=0)
    if change=='argv':receipt['argv']=['other.py']
    if change=='revision':receipt['git_revision']='other-revision'
    if change=='exit':receipt['exit_code']=1
    reader=Mock(return_value=receipt)
    publication=SimpleNamespace(mount_root=str(mount),read_json=reader)
    if storage=='local':
        location.parent.mkdir();location.write_text(json.dumps(receipt))
    if change is None:
        actual_location,actual=await_guard(source,publication)
        assert actual_location==location and actual==receipt
    else:
        with pytest.raises(ValueError,match='未正常完成' if change=='exit' else '身份不一致'):
            await_guard(source,publication)
    if storage=='object':reader.assert_called_once_with(location)
    else:reader.assert_not_called()
