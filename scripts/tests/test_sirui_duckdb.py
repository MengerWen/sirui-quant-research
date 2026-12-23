"""sirui_duckdb.py 的安全构造、凭据隔离与本地 Parquet 端到端测试。"""

from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

SCRIPT_DIR = Path(__file__).resolve().parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import sirui_duckdb  # noqa: E402


def test_build_argv_only_allows_readonly_with_db(tmp_path: Path) -> None:
    assert sirui_duckdb.build_argv("duckdb", agent=True, db=None, readonly=True) == [
        "duckdb",
        "-agent",
    ]
    db = tmp_path / "sample.duckdb"
    assert sirui_duckdb.build_argv("duckdb", agent=True, db=db, readonly=True) == [
        "duckdb",
        "-agent",
        "-readonly",
        str(db),
    ]
    assert sirui_duckdb.build_argv("duckdb", agent=False, db=db, readonly=False) == [
        "duckdb",
        str(db),
    ]


def test_validate_limits_rejects_excessive_threads_and_bad_mem() -> None:
    assert sirui_duckdb.validate_limits(4, "8GB") == (4, "8GB")
    with pytest.raises(ValueError):
        sirui_duckdb.validate_limits(16, "8GB")
    with pytest.raises(ValueError):
        sirui_duckdb.validate_limits(4, "unlimited")


def test_load_loopback_minio_creds_and_redact(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps(
            {
                "aliases": {
                    "quota": {
                        "url": "http://127.0.0.1:9000",
                        "accessKey": "AKTEST123",
                        "secretKey": "SKSECRET456",
                    },
                    "evil": {
                        "url": "http://example.com:9000",
                        "accessKey": "AKBAD",
                        "secretKey": "SKBAD",
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    ak, sk = sirui_duckdb.load_loopback_minio_creds(mc_config_path=cfg, alias="quota")
    assert (ak, sk) == ("AKTEST123", "SKSECRET456")
    script = sirui_duckdb.build_sql_script("SELECT 1", s3_creds=(ak, sk))
    assert "CREATE TEMP SECRET sirui_minio" in script
    assert "ENDPOINT '127.0.0.1:9000'" in script
    assert "AKTEST123" not in sirui_duckdb.redact_secrets(script, (ak, sk))
    assert "SKSECRET456" not in sirui_duckdb.redact_secrets(script, (ak, sk))
    with pytest.raises(ValueError, match="环回 MinIO"):
        sirui_duckdb.load_loopback_minio_creds(mc_config_path=cfg, alias="evil")


def test_parquet_schema_inspect_diff_end_to_end(tmp_path: Path, capsys) -> None:
    p1 = tmp_path / "a.parquet"
    p2 = tmp_path / "b.parquet"
    p3 = tmp_path / "c.parquet"
    p1_sql = p1.as_posix()
    p2_sql = p2.as_posix()
    p3_sql = p3.as_posix()

    r = sirui_duckdb.run_sql(
        f"COPY (SELECT range AS id, range * 2 AS v FROM range(4)) TO '{p1_sql}' (FORMAT PARQUET);"
        f"COPY (SELECT range AS id, range * 2 AS v FROM range(4)) TO '{p2_sql}' (FORMAT PARQUET);"
        f"COPY (SELECT range AS id, range * 3 AS v FROM range(4)) TO '{p3_sql}' (FORMAT PARQUET);"
    )
    assert r.returncode == 0, r.stderr

    assert sirui_duckdb.main(["schema", p1_sql]) == 0
    out_schema = capsys.readouterr().out
    assert "id" in out_schema and "v" in out_schema

    assert sirui_duckdb.main(["inspect", p1_sql]) == 0
    out_insp = capsys.readouterr().out
    assert "row_count" in out_insp and "4" in out_insp

    assert sirui_duckdb.main(["diff", p1_sql, p2_sql]) == 0
    out_same = capsys.readouterr().out
    assert "left_minus_right | 0" in out_same and "right_minus_left | 0" in out_same

    assert sirui_duckdb.main(["diff", p1_sql, p3_sql]) == 0
    out_diff = capsys.readouterr().out
    assert "left_minus_right | 3" in out_diff and "right_minus_left | 3" in out_diff
