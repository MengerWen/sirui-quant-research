from pathlib import Path
import pandas as pd
import pytest


def test_style_cache_resume_reuses_only_checksum_verified_query_results(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]/"scripts"))
    from prepare_open5m_raw_bank_style_inputs import cached_table
    calls=[]
    def build(temporary):
        calls.append(temporary)
        return pd.DataFrame(dict(date=["2024-01-02"], count=[10]))
    hot=tmp_path/"hot"; hot.mkdir()
    root=tmp_path/"cache"
    first, receipt=cached_table(root, {"sql":"SELECT 10"}, build, hot)
    second, repeated=cached_table(root, {"sql":"SELECT 10"}, build, hot)
    assert len(calls)==1
    assert receipt==repeated
    pd.testing.assert_frame_equal(first, second)
    with pytest.raises(ValueError, match="identity"):
        cached_table(root, {"sql":"SELECT 11"}, build, hot)
    (root/"data.parquet").write_bytes(b"changed")
    with pytest.raises(ValueError, match="content"):
        cached_table(root, {"sql":"SELECT 10"}, build, hot)


def test_overlapping_company_style_bars_must_be_exact_before_reuse(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3]/"scripts"))
    from prepare_open5m_raw_bank_style_inputs import merge_bars
    retained=pd.DataFrame(dict(date=["2024-01-02","2024-01-03"],order_book_id=["000001.XSHE"]*2,close=[10.,11.]))
    fetched=pd.DataFrame(dict(date=["2023-12-29","2024-01-02"],order_book_id=["000001.XSHE"]*2,close=[9.,10.]))
    merged=merge_bars(retained, fetched)
    assert merged.date.tolist()==["2023-12-29","2024-01-02","2024-01-03"]
    fetched.loc[1,"close"]=10.1
    with pytest.raises(AssertionError):
        merge_bars(retained, fetched)
