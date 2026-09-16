"""日终校验按股票使用内存，保留完整订单校验。"""

import gc
import tracemalloc

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from algobench.formal_derived_fragments import RAW_BANK_AUDIT_SCHEMAS
from algobench.formal_raw_bank_diagnostics import _audit_stock_frames, _audit_parquet_stock_frames, _verify_audit_components


def _edge_bucket(tmp_path):
    count, stocks = 1048576, 32
    codes = [f"{i:06d}" for i in range(stocks)]
    per_stock = count // stocks
    path = tmp_path / "edges.parquet"
    ids = np.arange(count, dtype=np.int64)
    table = pa.table(dict(date=["2026-01-09"] * count,
        code=np.repeat(codes, per_stock), episode_id=ids,
        replacement_order_id=ids + count, source_order_id=ids,
        episode_end_seq=ids, replacement_submit_seq=ids + 1,
        W=np.full(count, .5)))
    pq.write_table(table, path)
    del table, ids
    entries = {kind: {} for kind in RAW_BANK_AUDIT_SCHEMAS}
    entries["f40_matching_edges"] = {code: dict(row_count=per_stock) for code in codes}
    manifest = dict(date="2026-01-09", stock_proxy_bank_telemetry=[dict(code=code,
        f40_matching=[dict(matched_edge_count=per_stock)]) for code in codes])
    return manifest, entries, {"f40_matching_edges__0": path}


def test_bucket_verification_bounds_pandas_working_memory(tmp_path):
    manifest, entries, components = _edge_bucket(tmp_path)
    # 先导入校验器；预算测量只包含实际读取与校验。
    from algobench import formal_raw_consensus_audit, formal_f63_scale_audit, formal_response_audit
    gc.collect()
    tracemalloc.start()
    try:
        counts = _verify_audit_components(manifest, entries, components, None, None)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert counts["f40_matching_edges"] == 1048576
    print(f"pandas_peak_bytes={peak}")
    assert peak < 24 * 1024**2, f"pandas working memory {peak} exceeds 24 MiB"


def test_bucket_verification_bounds_arrow_working_memory(tmp_path):
    manifest, entries, components = _edge_bucket(tmp_path)
    from algobench import formal_raw_consensus_audit, formal_f63_scale_audit, formal_response_audit
    gc.collect()
    original = pa.default_memory_pool()
    observed = pa.proxy_memory_pool(original)
    pa.set_memory_pool(observed)
    try:
        counts = _verify_audit_components(manifest, entries, components, None, None)
        peak = observed.max_memory()
    finally:
        pa.set_memory_pool(original)
        gc.collect()
    assert counts["f40_matching_edges"] == 1048576
    print(f"arrow_peak_bytes={peak}")
    assert peak < 32 * 1024**2, f"Arrow working memory {peak} exceeds 32 MiB"


@pytest.mark.parametrize("codes", [["a", "a", "b", "b"], ["a", "b", "a", "b"],
                                  ["a", None, "b", "a"], []])
def test_stock_frames_preserve_group_order_and_values(codes):
    table = pa.table({"code": pa.array(codes, type=pa.string()),
                      "value": np.arange(len(codes)), "nested": [[i, i+1] for i in range(len(codes))]})
    expected = list(table.to_pandas().groupby("code", sort=False))
    actual = list(_audit_stock_frames(table))
    assert [key for key, _ in actual] == [key for key, _ in expected]
    for (_, frame), (_, original) in zip(actual, expected):
        pd.testing.assert_frame_equal(frame, original.reset_index(drop=True))


@pytest.mark.parametrize("codes", [["a", "a", "b", "b"], ["a", "b", "a", "b"],
                                  ["a", None, "b", "a"], [], ["a"] * 65537 + ["b"] * 7])
def test_parquet_stock_frames_preserve_complete_groups_across_batches(tmp_path, codes):
    table = pa.table({"date": ["2026-01-13"] * len(codes), "code": pa.array(codes, type=pa.string()),
                      "value": np.arange(len(codes)), "nested": [[i, i+1] for i in range(len(codes))]})
    path = tmp_path / "bucket.parquet"
    pq.write_table(table, path)
    expected = list(table.to_pandas().groupby("code", sort=False))
    actual = list(_audit_parquet_stock_frames(path, "2026-01-13"))
    assert [key for key, _ in actual] == [key for key, _ in expected]
    for (_, frame), (_, original) in zip(actual, expected):
        pd.testing.assert_frame_equal(frame, original.reset_index(drop=True))


def test_distribution_counts_ignore_payload_and_preserve_input():
    from algobench.formal_mechanism_distributions import reduce_order_distribution
    frame = pd.DataFrame(dict(mechanism_group=[0, 0, 0, 0], side_code=[1, 1, -1, 0],
        maximum=[.5, 1., np.nan, 0.], runner_up=[.25, .5, np.nan, 0.],
        payload=[[1, 2], [3], [], [4]]))
    original = frame.copy(deep=True)
    result = reduce_order_distribution("raw_consensus_orders", frame, ["all"])
    assert result["count"].sum() == 12
    pd.testing.assert_frame_equal(frame, original)
    narrow = reduce_order_distribution("raw_consensus_orders", frame.drop(columns="payload"), ["all"])
    pd.testing.assert_frame_equal(result, narrow)

