import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest


def module(name='sse_original_v2_forward_arrow'):
    path=Path(__file__).resolve().parents[3]/'scripts'/f'{name}.py'
    if str(path.parent) not in sys.path:sys.path.insert(0,str(path.parent))
    spec=importlib.util.spec_from_file_location(name,path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    return m


def test_shared_slices_preserve_interleaved_stock_order_and_int64_samples(tmp_path):
    m=module()
    table=pa.table(dict(code=[b'600002.SH',b'600001',b'600002.SH',b'600001'],
        order_id=[2**54+1,2**63-1,-2**63,0],sample_quantity=[[2**54+1,0],[],[-2**63,8],[4]]))
    source=tmp_path/'source.parquet';pq.write_table(table,source)
    digest=m.sha(source)
    job=(str(source),digest,['code','order_id','sample_quantity'],str(tmp_path/'shared'),['600002'])
    page=m.prepare_page(job)
    assert page['runs']=={'600002':[(0,2)]}
    pieces=[dict(path=page['path'],ranges=page['runs']['600002'])]
    actual=m.stock_frame(pieces,page['columns'],estimates=True)
    assert actual.order_id.tolist()==[2**54+1,-2**63]
    assert actual.sample_quantity.tolist()==[[2**54+1,0],[-2**63,8]]
    assert isinstance(actual.sample_quantity.dtype,pd.ArrowDtype)
    assert m.prepare_page(job)['reused']
    source.write_bytes(b'corrupted')
    with pytest.raises(ValueError,match='checksum differs'):m.prepare_page(job)


def test_scientific_compatibility_requires_all_inputs_models_and_kernel(monkeypatch):
    m=module('sse_original_v2_forward')
    proof=json.loads((Path(m.__file__).parents[1]/'docs/sse-original-order-v2/forward-implementation-compatibility.json').read_text())
    old=proof['equivalences'][0]
    monkeypatch.setattr(m,'scientific_contract',lambda:old['contract'])
    entry={'date':'2026-01-05','source':'native-hash'};models=[{'model':'parameter-hash','payloads':[{'sha256':'draws-hash'}]}]
    identity,allowed=m.forward_identities(entry,models)
    legacy=hashlib.sha256(json.dumps(dict(input=entry,estimates=models,runner=old['runner_sha256'],
        local_reader=old['reader_sha256'],matcher=old['contract']['matcher_sha256']),sort_keys=True).encode()).hexdigest()
    assert legacy in allowed and identity in allowed and len(allowed)==2
    assert legacy not in m.forward_identities(dict(entry,source='other'),models)[1]
    assert legacy not in m.forward_identities(entry,[{'model':'other'}])[1]
    monkeypatch.setattr(m,'scientific_contract',lambda:dict(old['contract'],book_sha256='other'))
    assert legacy not in m.forward_identities(entry,models)[1]


def test_kernel_identity_ignores_empty_optional_ast_fields():
    import ast
    m=module('sse_original_v2_forward')
    node=ast.parse('def f(): return 1')
    expected=m.canonical_ast(node)
    node.body[0].type_params=[]
    node.body[0].lineno=900
    assert m.canonical_ast(node)==expected


def test_native_and_arrow_list_records_have_exact_forward_statistics(tmp_path):
    from algobench.sse_truth_mask import ORDER_COLUMNS,TRADE_COLUMNS,CANCEL_COLUMNS
    from algobench.formal_exactness import canonical_table_frame
    m=module('sse_original_v2_forward')
    order=pd.DataFrame([(1,1,'600001',100,2.5,'2024-01-02 09:20:00','S',1,'L'),
        (2,1,'600001',100,2.49,'2024-01-02 09:30:01','B',2,'L')],
        columns=[c for c in ORDER_COLUMNS if c!='received_time'])
    tables=(order,pd.DataFrame(columns=[c for c in TRADE_COLUMNS if c!='received_time']),
        pd.DataFrame(columns=[c for c in CANCEL_COLUMNS if c!='received_time']))
    row=dict(order_id=2,side='B',seconds=1.,board='main',active=False,executed=0,residual_qty=100,
        residual_price=249,worst_price=-1,levels=0,exhausted=False,own_best=-1,episode_complete=True,
        estimate_unavailable=False,quantity_estimate_unavailable=False,stock_complete=True,
        sample_quantity=np.array([100]*20),sample_limit_conditional_L=np.array([249]*20),sample_type_feasible=np.array([1]*20))
    object_frame=pd.DataFrame([row]);arrow_frame=canonical_table_frame(pa.Table.from_pandas(object_frame,preserve_index=False),arrow_int64_lists=True)
    results=[]
    for name,frame in [('object',object_frame),('arrow',arrow_frame)]:
        out=tmp_path/name;out.mkdir()
        result=m.forward_stock(('2024-01-02','600001',tables,{'sse_only':frame},'identity',str(out)))
        results.append({k:v for k,v in result.items() if k!='seconds'})
    assert results[0]==results[1]
