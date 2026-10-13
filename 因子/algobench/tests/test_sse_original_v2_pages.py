import importlib.util
from pathlib import Path
import pandas as pd
import pytest


def module():
    path=Path(__file__).resolve().parents[3]/'scripts/sse_original_v2_pages.py'
    spec=importlib.util.spec_from_file_location('filtered_order_pages',path)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m


@pytest.mark.parametrize('binary',[False,True])
def test_filtered_local_pages_preserve_full_read_rows_order_types_and_suffixes(tmp_path,binary):
    m=module();codes=['600000.SH','600001.SH','600000.SH']
    if binary:codes=[c.encode() for c in codes]
    f=pd.DataFrame(dict(code=codes,qty=[123,456,789],price=[2.51,2.60,2.53],ts=pd.to_datetime(['2024-01-02']*3)))
    p=tmp_path/'page.parquet';f.to_parquet(p,index=False)
    manifests={t:dict(fields=list(f),files=[dict(path=str(p),code_range=['600000','600001'])]) for t in ('order','trade','cancel')}
    expected=list(m.full_page_group(manifests,['600000']))[0][0]
    actual=list(m.stock_group(manifests,['600000']))[0][0]
    for a,b in zip(expected,actual):pd.testing.assert_frame_equal(a,b,check_exact=True)
    assert actual[0].qty.tolist()==[123,789]
