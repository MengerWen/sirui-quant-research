from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
import run_open5m_cancel_phase_panel as runner


def make_shard(root):
    columns = runner.cancel_phase_columns()
    panel = pd.DataFrame([["2026-06-30", "000001", *([np.nan]*24)]], columns=["date","code",*columns])
    identity = runner.day_identity("2026-06-30", ("000001",), "a"*40, "b"*64, {"source":"synthetic"})
    runner.commit_day(root, identity, panel, panel[["date","code"]], {"total_business_wall_seconds":1.0})
    return identity


def test_atomic_shard_and_compatible_resume(tmp_path):
    root = tmp_path / "day"
    identity = make_shard(root)
    assert runner.validate_day(root, identity)["rows"] == 1
    with pytest.raises(ValueError, match="fingerprints"):
        runner.validate_day(root, {**identity, "revision":"c"*40})
    with (root / "factors.parquet").open("ab") as stream:
        stream.write(b"broken")
    with pytest.raises(ValueError, match="hash/size"):
        runner.validate_day(root, identity)


def test_benchmark_date_and_fresh_contract(tmp_path):
    with pytest.raises(ValueError):
        runner.validate_dates(["2026-06-29"], benchmark=True)
    with pytest.raises(ValueError):
        runner.run_panel(start="2026-06-30",end="2026-06-30",output=tmp_path/"o",scratch=tmp_path/"s",revision="a"*40,benchmark=True,resume=True)


@pytest.mark.parametrize("identified",[None,False,True])
def test_sse_publication_requires_identified_inputs_and_allows_formula_nan(tmp_path, identified):
    panel = pd.DataFrame([["2026-06-30", "600000", *([np.nan]*24)]],
                         columns=["date","code",*runner.cancel_phase_columns()])
    diagnostics = panel[["date","code"]].copy()
    if identified is not None:
        diagnostics["all_columns_identified"] = identified
    identity = runner.day_identity("2026-06-30", ("600000",), "a"*40, "b"*64, {"source":"synthetic"})
    root = tmp_path / "day"
    if identified:
        runner.commit_day(root, identity, panel, diagnostics, {})
        assert runner.validate_day(root, identity)["rows"] == 1
    else:
        with pytest.raises(ValueError, match="SSE factor input contract unresolved"):
            runner.commit_day(root, identity, panel, diagnostics, {})
        assert not root.exists()


def test_source_boundary_retains_preopen_and_reads_only_required_tables():
    sql = runner.build_source_sql("2026-06-30", ("000001",))
    assert sql.count("09:35:00") == 3
    assert "09:30:00" not in sql
    assert "ret_intraday" not in sql
    with pytest.raises(ValueError):
        runner.build_source_sql("2026-06-30", ("000001';DROP",))


def test_arrow_parser_preserves_mysql_integer_strings_and_nulls():
    import io
    raw = b"code\tchannel_no\tseq\tts\tqty\tetype\tside\tprice_tick\torder_id\tbid_id\task_id\tord_type\n000001\t2014\t9007199254740993\t2026-06-30 09:30:00.010\t100\torder\tB\t10000\t123\t0\t0\tL\n000001\t2014\t9007199254740994\t2026-06-30 09:30:01.010\t10\tcancel\tNULL\t0\t123\t0\t0\t\n"
    expected = pd.read_csv(io.BytesIO(raw),sep="\t",dtype={"code":str},na_values=["NULL","\\N"],keep_default_na=False)
    pd.testing.assert_frame_equal(runner.parse_source(raw),expected)


@pytest.mark.parametrize("block_size",[256,512,4096])
@pytest.mark.parametrize("arrow_transport",[False,True])
def test_streamed_stock_boundaries_and_input_hash_are_exact(block_size,arrow_transport):
    import io
    import hashlib
    header="code\tchannel_no\tseq\tts\tqty\tetype\tside\tprice_tick\torder_id\tbid_id\task_id\tord_type\n"
    lines=[f"{code}\t2014\t{i}\t2026-06-30 09:30:00.010\t100\torder\tB\t10000\t{i}\t0\t0\tL\n" for code,n in (("000001",3),("000002",20),("300001",2)) for i in range(1,n+1)]
    raw=(header+"".join(lines)).encode()
    stream=runner.HashingSource(io.BytesIO(raw))
    metrics={}
    groups=list(runner.iter_source_frames(stream,metrics,block_size=block_size,arrow_transport=arrow_transport))
    if arrow_transport:
        import pyarrow as pa
        groups=[(code,table.cast(pa.schema([(field.name,pa.string() if pa.types.is_dictionary(field.type) else field.type) for field in table.schema])).to_pandas()) for code,table in groups]
    assert [code for code,_ in groups]==["000001","000002","300001"]
    expected=runner.parse_source(raw)
    expected["ts"]=pd.to_datetime(expected["ts"]).astype("datetime64[ns]")
    pd.testing.assert_frame_equal(pd.concat([f for _,f in groups],ignore_index=True),expected)
    assert stream.byte_count==len(raw)
    assert stream.sha256.hexdigest()==hashlib.sha256(raw).hexdigest()


def test_streaming_rejects_repeated_out_of_order_stocks():
    import io
    raw=b"code\tchannel_no\tseq\tts\tqty\tetype\tside\tprice_tick\torder_id\tbid_id\task_id\tord_type\n000002\t1\t1\t2026-06-30 09:30:00\t1\torder\tB\t1\t1\t0\t0\tL\n000001\t1\t2\t2026-06-30 09:30:00\t1\torder\tB\t1\t2\t0\t0\tL\n"
    with pytest.raises(ValueError,match="ordered"):
        list(runner.iter_source_frames(io.BytesIO(raw),{}))
