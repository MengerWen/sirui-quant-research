from __future__ import annotations

from hashlib import sha256
import io
import json
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    CatalogBoundaryError,
    DevSealedCatalog,
    assert_path_within_cutoff,
    assert_zero_security_codes,
    materialize_truncated_parquet_slice,
    materialize_wangly_dev_sealed_inputs,
    scan_ast_raw_parquet_violations,
    scan_source_for_raw_parquet_violations,
)


def _parquet_bytes(df: pd.DataFrame, *, write_statistics: bool = True) -> bytes:
    buf = io.BytesIO()
    pq.write_table(
        pa.Table.from_pandas(df, preserve_index=False),
        buf,
        write_statistics=write_statistics,
    )
    return buf.getvalue()


def test_path_and_partition_hard_interception_before_io():
    called = []
    cat = DevSealedCatalog(max_date="2025-09-30", byte_reader=lambda rec: (called.append(rec) or b""))

    illegal_paths = [
        "/data/stocks/2025-10-01.parquet",
        "/data/inputs/2025-10.parquet",
        "/data/year=2025/month=10/part.parquet",
        "/data/date=2025-10-08/quotes.parquet",
        "/data/stocks/20251008.parquet",
        "/data/stocks/202510.parquet",
        "/data/index_components/idx__2025-09-15_2025-10-15.parquet",
        "/data/../2024-06-03.parquet",
    ]
    for bad in illegal_paths:
        with pytest.raises(CatalogBoundaryError):
            cat.read_parquet({"path": bad, "sha256": "0" * 64})
    assert called == []

    # 含 20261102 / 202610 采集批次目录名但实际数据分片 <= 2025-09-30 的合法路径不得误杀
    assert (
        assert_path_within_cutoff(
            "/home/wangly/hdd-store/outputs/sirui/factor-candidates/batch1a/fc-batch1a-20261102-r01/inputs/2025-09.parquet"
        )
        == "2025-09-30"
    )
    assert (
        assert_path_within_cutoff(
            "/home/wangly/hdd-store/outputs/sirui/imported/wenjie/rqdata-index-components/rq-components-202312-202610-r01/index_components/snap__2025-09-01_2025-09-30.parquet"
        )
        == "2025-09-30"
    )


def test_rejects_untruncated_monolithic_table_via_parquet_metadata(tmp_path: Path):
    df_cross = pd.DataFrame({
        "rq_code": ["IF_MAIN", "IF_MAIN", "IF_MAIN"],
        "date": ["2024-06-03", "2025-09-30", "2025-10-08"],
        "close": [3500.0, 3900.0, 4100.0],
    })
    raw = _parquet_bytes(df_cross, write_statistics=True)
    monolithic_path = tmp_path / "daily.parquet"
    monolithic_path.write_bytes(raw)

    cat = DevSealedCatalog(max_date="2025-09-30")
    # 即使调用方故意不请求 date 列，元数据层也必须硬拦截跨期整表
    with pytest.raises(CatalogBoundaryError, match="未截断整表"):
        cat.read_parquet(monolithic_path, columns=["rq_code", "close"])


def test_post_read_secondary_assertion_catches_spoofed_partition_without_stats(tmp_path: Path):
    df_spoofed = pd.DataFrame({
        "date": ["2025-09-30", "2025-10-01"],
        "value": [1.0, 2.0],
    })
    # 模拟分区名合法且缺失 RowGroup 统计元数据、但内容暗藏 >2025-09-30 行的恶意文件
    raw_no_stats = _parquet_bytes(df_spoofed, write_statistics=False)
    spoof_path = tmp_path / "2025-09-30.parquet"
    spoof_path.write_bytes(raw_no_stats)

    cat = DevSealedCatalog(max_date="2025-09-30")
    with pytest.raises(CatalogBoundaryError, match="实读数据越过开发期上界"):
        cat.read_parquet(spoof_path, columns=["value"])


def test_materialize_truncated_slices_and_manifest_roundtrip(tmp_path: Path):
    daily_cross = pd.DataFrame({
        "rq_code": ["IF_A", "IF_A", "IF_A", "IC_A"],
        "date": ["2023-12-29", "2024-06-03", "2025-09-30", "2026-10-30"],
        "close": [3400.0, 3550.0, 3880.0, 4500.0],
        "settlement": [3395.0, 3545.0, 3875.0, 4490.0],
        "open_interest": [50000.0, 60000.0, 70000.0, 80000.0],
    })
    cov_cross = pd.DataFrame({
        "date": ["2024-06-03", "2025-09-30", "2026-10-30"],
        "symbol": ["IF", "IF", "IF"],
        "rank": [1, 1, 1],
        "rq_code": ["IF_A", "IF_A", "IF_B"],
        "price_path": [
            "minute/new/2024-06-03.parquet",
            "minute/new/2025-09-30.parquet",
            "minute/new/2026-10-30.parquet",
        ],
    })
    b_daily = _parquet_bytes(daily_cross)
    b_cov = _parquet_bytes(cov_cross)
    s_daily = sha256(b_daily).hexdigest()
    s_cov = sha256(b_cov).hexdigest()

    fut_root = Path("/synthetic/rq-futures-contracts-20261102-r01")
    fake_transfer = {
        "files": [
            {"path": "daily.parquet", "sha256": s_daily, "bytes": len(b_daily)},
            {"path": "coverage.parquet", "sha256": s_cov, "bytes": len(b_cov)},
            {"path": "minute/new/2024-06-03.parquet", "sha256": "a" * 64, "bytes": 100},
            {"path": "minute/new/2025-09-30.parquet", "sha256": "b" * 64, "bytes": 100},
            {"path": "minute/new/2025-10-08.parquet", "sha256": "c" * 64, "bytes": 100},
        ]
    }
    b_man = json.dumps(fake_transfer).encode("utf-8")
    s_man = sha256(b_man).hexdigest()

    store = {
        (fut_root / "TRANSFER_MANIFEST.json").as_posix(): b_man,
        (fut_root / "daily.parquet").as_posix(): b_daily,
        (fut_root / "coverage.parquet").as_posix(): b_cov,
    }

    def fake_reader(rec: dict) -> bytes:
        key = Path(rec["path"]).as_posix()
        data = store[key]
        assert sha256(data).hexdigest() == rec["sha256"]
        return data

    sealed_dir = tmp_path / "dev_sealed_inputs"
    manifest_doc = materialize_wangly_dev_sealed_inputs(
        sealed_dir,
        futures_root=fut_root,
        futures_manifest_sha=s_man,
        byte_reader=fake_reader,
    )

    assert manifest_doc["max_date"] == DEV_MAX_DATE
    assert manifest_doc["observed_max_date"] == "2025-09-30"
    assert manifest_doc["database_queries"] == 0
    assert manifest_doc["slices"]["futures_daily"]["rows"] == 3
    assert manifest_doc["slices"]["futures_daily"]["max_date"] == "2025-09-30"
    assert manifest_doc["slices"]["futures_coverage"]["rows"] == 2
    assert manifest_doc["futures_minute_partition_audit"]["allowed_dev_shards"] == 2
    assert manifest_doc["futures_minute_partition_audit"]["blocked_post_dev_shards"] == 1
    assert_zero_security_codes(manifest_doc)

    cat = DevSealedCatalog(max_date="2025-09-30", manifest_path=sealed_dir / "catalog_manifest.json")
    t_daily = cat.read_sealed_slice("futures_daily", columns=["rq_code", "close"])
    assert len(t_daily) == 3
    t_cov = cat.read_sealed_slice("futures_coverage")
    assert t_cov["date"].to_pylist() == ["2024-06-03", "2025-09-30"]


def test_ast_gate_blocks_raw_parquet_reads_across_package():
    pkg_root = Path(__file__).resolve().parents[1]
    violations = scan_ast_raw_parquet_violations(pkg_root)
    assert violations == [], f"检测到绕过 DevSealedCatalog 的裸 Parquet 调用: {violations}"

    # 负控自检：验证各类裸读写法均被 AST 静态门禁精准捕获
    bad_snippets = [
        "import pandas as pd\ndf = pd.read_parquet('x.parquet')\n",
        "import pyarrow.parquet as pq\nt = pq.read_table('x.parquet')\n",
        "import pyarrow.parquet as pq\npf = pq.ParquetFile('x.parquet')\n",
        "import pyarrow.dataset as ds\nd = ds.dataset('/tmp/x')\n",
        "from pyarrow.parquet import read_table\nt = read_table('x.parquet')\n",
        "from pandas import read_parquet\ndf = read_parquet('x.parquet')\n",
    ]
    for snippet in bad_snippets:
        hits = scan_source_for_raw_parquet_violations(snippet, rel_path="rogue_script.py")
        assert len(hits) >= 1, f"AST 门禁漏检违规代码: {snippet}"

    # 正控：通过 catalog.read_parquet(...) 调用二极管合法放行
    good_snippet = (
        "from research.t0_eval_fixture.dev_catalog import DEFAULT_DEV_CATALOG\n"
        "tbl = DEFAULT_DEV_CATALOG.read_parquet({'path': '2024-06-03.parquet', 'sha256': 'a'*64})\n"
    )
    assert scan_source_for_raw_parquet_violations(good_snippet, rel_path="clean_script.py") == []


def test_zero_security_code_validator_blocks_stock_and_futures_codes():
    assert_zero_security_codes({"max_date": "2025-09-30", "sha256": "a" * 64, "rows": 300000})
    with pytest.raises(ValueError):
        assert_zero_security_codes({"note": "样本股 688001 触发"})
    with pytest.raises(ValueError):
        assert_zero_security_codes({"note": "000001.XSHE"})
    with pytest.raises(ValueError):
        assert_zero_security_codes({"note": "主力合约 IF2406"})
    with pytest.raises(ValueError):
        assert_zero_security_codes({"code": "hidden"})
