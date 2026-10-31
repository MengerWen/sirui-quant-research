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


@pytest.mark.parametrize('extra',[['--bbo-native-build','other/BUILD.json'],
    ['--f40-cache-root','other/matches'],['--bbo-side-checkpoints'],['--bbo-checkpoint-root','other/parts']])
def test_stock_cannot_override_frozen_execution_dependencies(tmp_path,extra):
    import json
    runtime=tmp_path/'runtime.json';runtime.write_text('{}')
    resources=tmp_path/'resources.json';resources.write_text('{}')
    value=dict(revision='a'*40,runtime_path=str(runtime),runtime_sha256=entry.sha(runtime),
        resource_config_sha256=entry.sha(resources),resources=dict(production_pair_sharding={}),native_bbo=None)
    value['content_sha256']=entry.content_hash(value)
    (tmp_path/'preflight.json').write_text(json.dumps(value))
    args=entry.parser().parse_args(['stock','--date','2025-07-16','--expected-revision','a'*40,
        '--control',str(tmp_path),'--resource-config',str(resources),*extra])
    with pytest.raises(ValueError,match='preflight'):
        entry.load_preflight(args)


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
    def read_stocks(day,codes,queries,**kwargs):
        yield SimpleNamespace(code=code,input_rows=576444)
        queries.append({'query_completed':True})
    monkeypatch.setattr(entry,'read_stocks',read_stocks)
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
        assert value['query_telemetry_complete'] and value['queries']==[{'query_completed':True}]
        assert Path(saved[0][0]).parts[0]=='bbo_diagnostics'
    else:
        with pytest.raises(ValueError,match='没有执行'):entry.stock_probe(args,preflight)
        assert saved==[]


@pytest.mark.parametrize('changed',[None,'runtime_sha256','scope_sha256'])
def test_accepted_stock_reference_binds_parameters_scope_and_exact_values(tmp_path,monkeypatch,changed):
    from types import SimpleNamespace
    import numpy as np
    import pandas as pd
    identity=dict(runtime_sha256='runtime',scope_sha256='scope')
    if changed:identity[changed]='different'
    monkeypatch.setattr(entry,'publication',lambda:SimpleNamespace(read_json=lambda path:identity))
    class Store:
        def __init__(self,root,hot,identity,manifest,**kwargs):self.hot_root=hot
        def load(self,day,source):return {'artifacts':[{'role':'panel','sha256':'panel-sha'}]}
        def read_json(self,path):return {'stocks':[{'code':'600839','status':'computed','audit':{'content_sha256':'audit'}}]}
        def receipt_hash(self,*args):return 'accepted-receipt'
    monkeypatch.setattr(entry,'ReceiptStore',Store)
    frame=pd.DataFrame(dict(code=['600839'],positive=[1.],zero=[-0.],missing=[np.nan]))
    monkeypatch.setattr(entry,'source_panel_frame',lambda *a,**k:frame)
    args=SimpleNamespace(stock_baseline_output=tmp_path/'accepted',hot=tmp_path/'hot')
    preflight=dict(runtime_sha256='runtime',manifest=dict(scope_sha256='scope',
        features=[{'model_column':name} for name in ('positive','zero','missing')]))
    if changed:
        with pytest.raises(ValueError,match='不一致'):entry.accepted_stock_reference(args,preflight,'2024-10-29','600839')
    else:
        result=entry.accepted_stock_reference(args,preflight,'2024-10-29','600839')
        assert result['baseline_reused'] and result['accepted_receipt_sha256']=='accepted-receipt'
        np.testing.assert_array_equal(result['values'].view(np.uint64),frame.iloc[0,1:].to_numpy(dtype=np.float64).view(np.uint64))
