from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from algobench.anchors.l1_turnover import (
    CALIBRATION_DATES,
    TURNOVER_FORMULA,
    TURNOVER_SCHEMA_VERSION,
    fetch_l1_turnover_artifact,
    load_l1_turnover_artifact,
)


def _raw_turnover_rows() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "order_book_id": ["000001.XSHE"] * len(CALIBRATION_DATES),
            "date": list(CALIBRATION_DATES),
            "volume": ["500000"] * len(CALIBRATION_DATES),
            "circulation_a": ["100000000"] * len(CALIBRATION_DATES),
        }
    )


def test_run_scoped_l1_turnover_artifact_is_formula_locked_and_auditable(
    tmp_path: Path,
):
    queries: list[str] = []

    def runner(sql: str) -> pd.DataFrame:
        queries.append(sql)
        return _raw_turnover_rows()

    paths = fetch_l1_turnover_artifact(
        output_root=tmp_path,
        start_date="2026-03-23",
        end_date="2026-03-27",
        runner=runner,
        fetched_at="2026-07-23T01:02:03+00:00",
    )

    assert len(queries) == 1
    assert paths.parquet.is_file()
    assert paths.query.is_file()
    manifest = json.loads(paths.manifest.read_text(encoding="utf-8"))
    assert manifest["status"] == "complete"
    assert manifest["schema_version"] == TURNOVER_SCHEMA_VERSION
    assert manifest["formula"] == TURNOVER_FORMULA
    assert manifest["unit"] == "fraction"
    assert manifest["source_database"] == "l1"
    assert manifest["source_tables"] == ["daily_bar", "share_structure"]
    assert manifest["join_keys"] == ["order_book_id", "date"]
    assert manifest["denominator"] == "share_structure.circulation_a"
    assert manifest["human_approval"] == "user_instruction_2026-07-23"
    assert manifest["query_sha256"] == hashlib.sha256(
        paths.query.read_bytes()
    ).hexdigest()
    assert manifest["parquet_sha256"] == hashlib.sha256(
        paths.parquet.read_bytes()
    ).hexdigest()

    loaded = load_l1_turnover_artifact(paths.manifest)
    assert loaded["date"].tolist() == list(CALIBRATION_DATES)
    assert loaded["code"].tolist() == ["000001"] * len(CALIBRATION_DATES)
    assert loaded["turnover_rate"].tolist() == [0.005] * len(CALIBRATION_DATES)


def test_turnover_artifact_hash_mismatch_fails_closed(tmp_path: Path):
    paths = fetch_l1_turnover_artifact(
        output_root=tmp_path,
        start_date="2026-03-23",
        end_date="2026-03-27",
        runner=lambda _sql: _raw_turnover_rows(),
        fetched_at="2026-07-23T01:02:03+00:00",
    )
    paths.parquet.write_bytes(paths.parquet.read_bytes() + b"corrupt")

    with pytest.raises(ValueError, match="hash mismatch"):
        load_l1_turnover_artifact(paths.manifest)
