import pyarrow as pa
import pytest
from benchmark_sse_f40_encoding import encode

@pytest.mark.parametrize('dictionary',[True,False,['kind']])
def test_f40_encoding_retains_large_ids_nulls_float_bits_and_source_metadata(dictionary):
    table=pa.table(dict(kind=['order','trade',None,'order'],order_id=[2**53+1,2**63-1,None,17],
        price=pa.array([0.,-0.,float('nan'),None],type=pa.float64()),
        time=pa.array([0,1,None,2],type=pa.timestamp('ns')))).replace_schema_metadata({b'f40_source':b'identity'})
    cost=encode(table,dictionary)
    assert cost['bytes']>0 and cost['write_cpu_seconds']>=0 and cost['read_cpu_seconds']>=0

@pytest.mark.parametrize('change',['float','null','schema','metadata','integer'])
def test_f40_scientific_bits_reject_changed_values_masks_or_metadata(change):
    from sse_f40_exactness import assert_table_bits
    left=pa.table(dict(price=[0.,1.],order_id=[2**53+1,None])).replace_schema_metadata({b'f40_source':b'source'})
    right=left
    if change=='float':right=right.set_column(0,'price',pa.array([-0.,1.]))
    elif change=='null':right=right.set_column(1,'order_id',pa.array([2**53+1,0]))
    elif change=='schema':right=right.set_column(0,'price',pa.array([0.,1.],type=pa.float32()))
    elif change=='metadata':right=right.replace_schema_metadata({b'f40_source':b'other'})
    else:right=right.set_column(1,'order_id',pa.array([2**53+2,None]))
    with pytest.raises(ValueError):assert_table_bits(left,right)


def test_stage_receipt_requires_its_own_complete_source_binding():
    import hashlib
    from calibrate_open5m_f40_stages import _canonical
    from sse_f40_exactness import validate_stage_binding
    source=dict(date='2025-02-10',universe_hash='universe',sources=[dict(code='600000',sha256='fact')],no_evidence_codes=[])
    identity=dict(schema_version='stage',stage='cost',facts_sha256=hashlib.sha256(_canonical(source)).hexdigest(),parameters={})
    receipt={**identity,'identity_sha256':hashlib.sha256(_canonical(identity)).hexdigest()}
    validate_stage_binding(receipt,source)
    with pytest.raises(ValueError):validate_stage_binding(receipt,{**source,'sources':[]})
    with pytest.raises(ValueError):validate_stage_binding({**receipt,'identity_sha256':'changed'},source)
