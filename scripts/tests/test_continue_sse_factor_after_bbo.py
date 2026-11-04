from pathlib import Path
import pytest

from continue_sse_factor_after_bbo import full_stock_command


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
