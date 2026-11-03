import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from compare_sse_production_runs import compare_day


def test_comparison_preserves_signed_zero_nan_and_scientific_evidence():
    panel=pd.DataFrame(dict(date=['2026-03-12'],code=['601868'],a=[-0.],b=[np.nan]))
    rows=[dict(code='601868',status='computed',audit={'content_sha256':'audit'},pair_counts={'edges':3})]
    result=compare_day(panel,panel.copy(),rows,list(rows))
    assert result['values_exact'] and result['nan_positions_exact'] and result['compared_columns']==2
    changed=panel.copy();changed['a']=0.
    with pytest.raises(ValueError,match='符号零'):
        compare_day(panel,changed,rows,rows)
    with pytest.raises(ValueError,match='科学审计'):
        compare_day(panel,panel,rows,[dict(rows[0],pair_counts={'edges':4})])


def test_comparison_uses_retained_run_records_and_actual_diagnostic_format(tmp_path):
    import json
    from types import SimpleNamespace
    from compare_sse_production_runs import read_run_record,diagnostic_path
    retained=tmp_path/'complete.json';value={'passed':True,'accepted':[{'reused':False}]}
    retained.write_text(json.dumps(value))
    pub=SimpleNamespace(read_json=lambda path:pytest.fail('保留原件不得替换成后续复用轮次'))
    assert read_run_record(pub,tmp_path/'latest.json',retained)==value
    store=SimpleNamespace(root=tmp_path)
    assert diagnostic_path(store,{'formal_production':True},'2026-07-13').name=='2026-07-13.json.gz'
    assert diagnostic_path(store,{},'2026-07-13').name=='2026-07-13.json'


def test_ordinary_parallel_profile_only_changes_registered_execution_gate():
    import json
    from algobench.formal_factor_execution_compatibility import execution_resource_change
    root=Path(__file__).resolve().parents[2]
    read=lambda name:json.loads((root/'reports/2026-11'/name).read_text(encoding='utf-8'))
    old=read('2026-11-03-sse-latest-resources.json');new=read('2026-11-03-sse-ordinary-parallel-resources.json')
    assert execution_resource_change(old,new)['changed_paths']==['production_pair_sharding.serialize_heavy_stocks']
    assert new['scheduler']['streaming_memory_budget_bytes']==80*1024**3
    assert new['production_pair_sharding']['max_shards']==4
