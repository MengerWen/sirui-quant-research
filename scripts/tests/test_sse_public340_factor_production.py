import importlib.util
from pathlib import Path

import pytest

PATH = Path(__file__).resolve().parents[1] / 'run_sse_public340_factor_production.py'
spec = importlib.util.spec_from_file_location('sse_production_test_entry',PATH)
entry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(entry)


def test_bounded_entry_rejects_full_period_and_duplicate_or_unordered_days():
    for selected in ([f'2024-01-{n:02}' for n in range(2,6)], ['2024-01-02']*2,
                     ['2024-01-03','2024-01-02']):
        with pytest.raises(ValueError):
            entry.dates(selected)
    assert entry.dates(['2024-01-02','2024-01-03']) == ('2024-01-02','2024-01-03')


def test_stock_and_run_share_one_explicit_resource_and_identity_contract():
    args = entry.parser().parse_args(['stock','--date','2024-10-29','--code','600584',
        '--expected-revision','a'*40])
    assert args.workers == 16 and args.attempt == 'h4-r01'
    assert args.output.is_relative_to(Path('/home/wenjie/hdd-store/outputs/sirui'))


@pytest.mark.parametrize('measured',[True,False])
def test_bbo_diagnostic_cannot_publish_a_factor_stock_result(tmp_path,monkeypatch,measured):
    from types import SimpleNamespace
    from algobench.formal_bbo_side_execution import BboBatchDiagnostic
    day,code = '2024-10-29','600839'
    for name in ('ensure_clock','initialize_worker'):
        monkeypatch.setattr(entry,name,lambda *a,**k:None)
    monkeypatch.setattr(entry,'publication',lambda:None)
    monkeypatch.setattr(entry,'read_day',lambda *a,**k:None)
    monkeypatch.setattr(entry,'phase_statuses',lambda *a,**k:{code:None})
    monkeypatch.setattr(entry,'read_stocks',lambda *a,**k:iter([SimpleNamespace(code=code,input_rows=576444)]))
    def score(*args,**kwargs):
        if measured:raise BboBatchDiagnostic({'passed':True})
        return {'status':'computed'}
    monkeypatch.setattr(entry,'score_stock',score)
    saved=[]
    monkeypatch.setattr(entry,'save',lambda args,name,value:saved.append((str(name),value)) or value)
    args=SimpleNamespace(date=[day],code=[code],workers=16,hot=tmp_path,stock_mode='bbo-diagnostic',attempt='diag')
    preflight=dict(phases={day:None},members={day:[code]},runtime_path=None,sources={},
        resources=dict(production_pair_sharding={},f40_candidate_memory_mib=1))
    if measured:
        value=entry.stock_probe(args,preflight)
        assert value['factor_production_accepted'] is False
        assert Path(saved[0][0]).parts[0]=='bbo_diagnostics'
    else:
        with pytest.raises(ValueError,match='没有执行'):entry.stock_probe(args,preflight)
        assert saved==[]
