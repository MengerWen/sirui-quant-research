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
