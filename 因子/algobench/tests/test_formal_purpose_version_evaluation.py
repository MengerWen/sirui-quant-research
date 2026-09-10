from pathlib import Path
from types import SimpleNamespace
import numpy as np
import pandas as pd
import pytest
from algobench.formal_purpose_version_evaluation import evaluate_purpose_versions
from algobench.formal_purpose_version_comparison import PURPOSE_COMPARISON_NAMES
from algobench.formal_style_evaluation import PREV_STYLE_COLUMNS
from algobench.formal_raw_bank_startup import file_identity
from algobench.ml.artifacts import atomic_write_json


def test_full_purpose_versions_reuse_statistics_and_checksum_recovery(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]/"scripts"))
    from evaluate_open5m_raw_bank import publish_outputs
    days, panel = ["2024-01-02","2024-01-03"], []
    for day in days:
        rows = []
        for i in range(32):
            code=f"{i:06d}"
            panel.append(dict(date=day, code=code, return_y=(i-16)/1000, price_d1_0935_last_raw=100.,
                window_order_messages=100+i, **dict.fromkeys(PREV_STYLE_COLUMNS,1.)))
            for version,sides in (("reference",("buy","sell","total")),("current",("buy","sell"))):
                for name in PURPOSE_COMPARISON_NAMES:
                    for side in sides:
                        value=(i+1)/100
                        if version=="reference" and name.startswith("p36") and side=="sell":value=-value
                        rows.append(dict(date=day, code=code, version=version, factor_id=name, side=side, value=value))
        destination=tmp_path/"diagnostics"/day
        destination.mkdir(parents=True)
        source=destination/"purpose_version_comparison.parquet"
        pd.DataFrame(rows).to_parquet(source,index=False)
        atomic_write_json(destination/"receipt.json",dict(files=[dict(name=source.name,sha256=file_identity(source)["file_sha256"])]))
    arguments=(pd.DataFrame(panel),SimpleNamespace(return_column="return_y"),dict(dates=days),tmp_path,tmp_path)
    result=evaluate_purpose_versions(*arguments,nw_lag=1,publish_outputs=publish_outputs)
    assert result["passed"] and result["feature_count"]==20 and result["stock_day_count"]==64
    negative=tmp_path/"purpose_versions/reference__p36_directional_taker_net__sell/shape.parquet"
    assert pd.read_parquet(negative).bin_left.min()==-1.
    comparison=tmp_path/"purpose_versions/comparison.json"
    identity=file_identity(comparison)
    assert evaluate_purpose_versions(*arguments,nw_lag=1,publish_outputs=publish_outputs)==result
    assert file_identity(comparison)==identity
    negative.write_bytes(b"changed")
    with pytest.raises(ValueError,match="recovery receipt"):
        evaluate_purpose_versions(*arguments,nw_lag=1,publish_outputs=publish_outputs)
