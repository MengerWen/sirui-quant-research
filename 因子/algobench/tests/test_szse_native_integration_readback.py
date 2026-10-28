from pathlib import Path
import sys

import pyarrow as pa

from algobench.formal_derived_fragments import write_derived_fragment, RAW_BANK_AUDIT_SCHEMAS


def test_native_comparison_reads_complete_arrow_audits(tmp_path):
    root = Path(__file__).parents[3]
    sys.path.insert(0,str(root/'scripts'))
    import benchmark_szse_native_integration as harness
    schema = RAW_BANK_AUDIT_SCHEMAS['response_template_winners']
    table = pa.Table.from_pylist([],schema=schema)
    fragments = [write_derived_fragment(tmp_path/mode, run_id='native-readback', kind='response_template_winners',
        date='2026-03-19',code='300164',table=table,schema_version='test',logical_fingerprint='fingerprint')
        for mode in ('python','native')]
    result = harness.compare_details(*[dict(derived_fragments=[fragment.as_payload()]) for fragment in fragments])
    assert len(result) == 1 and result[0]['passed']
