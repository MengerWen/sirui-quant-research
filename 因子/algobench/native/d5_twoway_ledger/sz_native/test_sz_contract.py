"""Small synthetic tests; no company data, source access or future data reads."""
import json
from io import BytesIO
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import pyarrow as pa
import pytest

from prepare_sz import read_scalars, relative, table


def test_frozen_scalars_only(tmp_path):
    path=Path(__file__).parent/"dev-scalars.json"
    cfg=json.loads(path.read_bytes())
    calendar=sorted(cfg["index2000"])
    assert len(calendar)==308 and calendar[0]=="2024-07-01" and calendar[-1]=="2025-09-30"
    assert read_scalars(path,calendar)==cfg
    bad=tmp_path/"bad.json"
    cfg["unexpected"]={}
    bad.write_text(json.dumps(cfg),encoding="utf-8")
    with pytest.raises(ValueError,match="three scalar inputs"):
        read_scalars(bad,calendar)


def test_exact_dates_and_strict_physical_fence():
    b=BytesIO()
    pq.write_table(pa.table(dict(date=["2024-07-01","2099-01-01"],value=[1.,2.])),b)
    with pytest.raises(ValueError,match="physical Dev date fence"):
        table(b.getvalue(),["date","value"],start="2024-07-01",stop="2025-09-30",strict=True)
    observed=table(b.getvalue(),["date","value"],start="2024-07-01",stop="2025-09-30")
    assert observed.to_pandas().equals(pd.DataFrame(dict(date=["2024-07-01"],value=[1.])))


def test_dictionary_encoded_signed_dates():
    b=BytesIO()
    pq.write_table(pa.table(dict(date=pa.array(["2024-07-01","2025-09-30"]).dictionary_encode(),value=[1.,2.])),b)
    assert table(b.getvalue(),["date","value"],start="2024-07-01",stop="2025-09-30",strict=True).num_rows==2


@pytest.mark.parametrize("path",["../bad","/tmp/bad","a/../bad"])
def test_source_key_contract(path):
    with pytest.raises(ValueError,match="unsafe source key"):
        relative(path)


def test_wangly_signed_path():
    assert relative("/home/wangly/hdd-store/outputs/sirui/task/a.parquet")=="task/a.parquet"
