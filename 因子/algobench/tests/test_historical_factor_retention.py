from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from algobench.historical_factor_retention import (
    RetentionContractError,
    aggregate_context_quality,
    compact_telemetry_document,
    logical_hash,
    read_factor_block_day,
)


DAY = "2026-04-01"


def _write_factor_blocks(root: Path) -> Path:
    base = root / f"date={DAY}"
    generation = base / "generations" / "current"
    generation.mkdir(parents=True)
    first = pd.DataFrame(
        {"date": [DAY, DAY], "code": ["000001", "000002"], "f1": [1.0, np.nan]}
    )
    second = pd.DataFrame(
        {"date": [DAY, DAY], "code": ["000002", "000001"], "f2": [4.0, 3.0]}
    )
    first.to_parquet(generation / "block-000.parquet", index=False)
    second.to_parquet(generation / "block-001.parquet", index=False)
    (base / "manifest.json").write_text(
        json.dumps(
            {
                "artifact_schema_version": "open5m_factor_blocks_v2",
                "generation_id": "current",
                "metadata": {
                    "blocks": [
                        {"factor_ids": ["f1"]},
                        {"factor_ids": ["f2"]},
                    ]
                },
                "components": [
                    {"relative_path": "block-000.parquet"},
                    {"relative_path": "block-001.parquet"},
                ],
            }
        ),
        encoding="utf-8",
    )
    return root


def test_read_factor_block_day_uses_current_generation_and_requested_order(
    tmp_path: Path,
) -> None:
    root = _write_factor_blocks(tmp_path / "factor_blocks")

    result = read_factor_block_day(root, DAY, ["f2", "f1"])

    assert result.columns.tolist() == ["date", "code", "f2", "f1"]
    assert result["code"].tolist() == ["000001", "000002"]
    assert result["f2"].tolist() == [3.0, 4.0]
    assert result["f1"].iloc[0] == 1.0
    assert np.isnan(result["f1"].iloc[1])


def test_read_factor_block_day_rejects_absent_factor(tmp_path: Path) -> None:
    root = _write_factor_blocks(tmp_path / "factor_blocks")

    with pytest.raises(RetentionContractError, match="absent"):
        read_factor_block_day(root, DAY, ["missing"])


def test_compact_telemetry_preserves_context_quality_contract() -> None:
    context_ids = [f"x{index:02d}_context" for index in range(1, 29)]
    rows = []
    for code, denominator, missing in (("000001", 10, 0), ("000002", 5, 2)):
        rows.append(
            {
                "code": code,
                "all_order_denominator": denominator,
                "unknown_side_order_count": 1,
                "order_contexts": {
                    "missing_by_context": {
                        context_id: (missing if context_id == context_ids[0] else 0)
                        for context_id in context_ids
                    },
                    "post_cutoff_input_count": 3,
                },
            }
        )
    document = {
        "status": "success",
        "registry_hash": "registry",
        "formal_columns": ["f1", "f2"],
        "timing_seconds": {"total": 12.5},
        "stock_proxy_bank_telemetry": rows,
    }
    raw = json.dumps(document).encode()

    summary, quality = compact_telemetry_document(
        document,
        date=DAY,
        source_key="outputs/example.telemetry.json",
        source_size=len(raw),
        source_etag="etag",
        source_sha256=hashlib.sha256(raw).hexdigest(),
    )

    assert summary["status"] == "success"
    assert summary["formal_column_count"] == 2
    assert summary["formal_columns_sha256"] == logical_hash(["f1", "f2"])
    assert summary["stock_day_count"] == 2
    assert quality is not None
    aggregate = aggregate_context_quality(quality, context_ids)
    assert aggregate["order_total"].tolist() == [15] * 28
    assert aggregate["observed_total"].tolist() == [13, *([15] * 27)]
    assert aggregate["unknown_side_orders"] == 2
    assert aggregate["post_cutoff_inputs"] == 6


def test_compact_telemetry_can_skip_non_495_context_payload() -> None:
    summary, quality = compact_telemetry_document(
        {"status": "success", "stock_proxy_bank_telemetry": [{"not": "needed"}]},
        date=DAY,
        source_key="outputs/open3m/date.telemetry.json",
        source_size=1,
        source_etag="etag",
        source_sha256="0" * 64,
        include_context_quality=False,
    )

    assert summary["status"] == "success"
    assert quality is None
