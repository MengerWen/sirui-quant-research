import importlib.util
from pathlib import Path
import json
import pandas as pd
import pytest


def module():
    path=Path(__file__).resolve().parents[3]/'scripts/sse_original_v2_replay.py'
    spec=importlib.util.spec_from_file_location('cached_order_pages',path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m


@pytest.mark.parametrize('binary',[False,True])
def test_local_staging_verifies_source_hash_and_stock_groups_preserve_rows(tmp_path,binary):
    m=module();raw=tmp_path/'source';raw.mkdir()
    for table in ('order','trade','cancel'):
        p=raw/f'{table}.parquet'
        codes=['600000','600001','600000']
        if binary:codes=[c.encode() for c in codes]
        pd.DataFrame(dict(code=codes,value=[1,2,3])).to_parquet(p,index=False)
        manifest=dict(fields=['code','value'],files=[dict(path=str(p),sha256=m.sha(p),code_range=['600000','600001'])])
        (raw/f'{table}-complete.json').write_text(json.dumps(manifest))
    manifests,codes=m.stage_inputs({'root':str(raw)},tmp_path/'work')
    assert codes==['600000','600001']
    groups=list(m.stock_group(manifests,['600000']))
    assert len(groups)==1 and groups[0][1]>0
    assert [f.value.tolist() for f in groups[0][0]]==[[1,3],[1,3],[1,3]]
    path=raw/'order.parquet';path.write_bytes(b'changed')
    local=tmp_path/'work'/'input'/'order-0000.parquet';local.write_bytes(b'incomplete')
    with pytest.raises(ValueError,match='checksum'):
        m.stage_inputs({'root':str(raw)},tmp_path/'work')
