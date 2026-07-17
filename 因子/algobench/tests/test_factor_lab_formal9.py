from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from algobench.formal_labels import FORMAL_PRICE_COLUMNS, FORMAL_RETURN_COLUMNS


@pytest.fixture
def lab_tmp():
    path = Path(__file__).with_name("_tmp_factor_lab_formal9")
    if path.exists():
        shutil.rmtree(path)
    path.mkdir()
    try:
        yield path
    finally:
        if path.exists():
            shutil.rmtree(path)


def _load_factor_lab():
    path = Path(__file__).resolve().parents[1] / "research" / "factor_lab.py"
    spec = importlib.util.spec_from_file_location("factor_lab_formal9_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_formal_shards(root: Path) -> pd.DataFrame:
    codes = [f"{index:06d}" for index in range(1, 32)]
    days = ["2024-01-02", "2024-01-03", "2024-01-04"]
    factor_rows: list[dict[str, object]] = []
    root.mkdir(parents=True)
    for day_offset, day in enumerate(days):
        rows: list[dict[str, object]] = []
        for rank, code in enumerate(codes, start=1):
            value = rank / 100.0 + day_offset / 1_000.0
            factor_rows.append({"code": code, "date": day, "value": value})
            row: dict[str, object] = {"code": code, "date": day}
            row.update({column: 10.0 for column in FORMAL_PRICE_COLUMNS})
            for label_offset, label in enumerate(FORMAL_RETURN_COLUMNS, start=1):
                row[label] = value * label_offset / 100.0
            rows.append(row)
        pd.DataFrame(rows).to_parquet(root / f"date={day}.parquet", index=False)
    return pd.DataFrame(factor_rows)


def test_formal9_loader_and_evaluate_expand_every_result_table(lab_tmp: Path) -> None:
    lab = _load_factor_lab()
    shard_root = lab_tmp / "shards"
    factor = _write_formal_shards(shard_root)
    lab.FORMAL_LABEL_SHARD_DIR = shard_root

    labels = lab.load_formal9_labels(days=["2024-01-02", "2024-01-04"])
    assert len(labels) == 62
    assert list(labels.columns) == ["code", "date", *FORMAL_PRICE_COLUMNS, *FORMAL_RETURN_COLUMNS]

    result = lab.evaluate(factor, labels="formal9", plots=False, groups=3)
    expected = list(FORMAL_RETURN_COLUMNS)
    assert result["summary"]["label"].astype(str).tolist() == expected
    assert len(result["daily"]) == 3 * 9
    assert set(result["daily"]["label"]) == set(expected)
    assert set(result["weekly"]["label"]) == set(expected)
    assert set(result["availability"].index) == set(expected)
    for label in expected:
        assert f"{label}_bps" in result["groups"]
        assert f"{label}_na" in result["groups"]
        assert f"{label}_bps" in result["bins"]
    assert np.allclose(result["summary"]["mean_ic"], 1.0)


def test_legacy_label_builder_remains_an_explicit_evaluate_path(monkeypatch) -> None:
    lab = _load_factor_lab()
    factor = pd.DataFrame(
        [
            {"code": f"{code:06d}", "date": day, "value": float(code)}
            for day in ("2024-01-02", "2024-01-03", "2024-01-04")
            for code in range(1, 32)
        ]
    )

    def legacy(days):
        rows = []
        for record in factor.loc[factor["date"].isin(days)].to_dict("records"):
            rows.append(
                {
                    "code": record["code"],
                    "date": record["date"],
                    **{
                        f"ret_{family}_{horizon}d": record["value"] / 100.0
                        for family in lab.FAMILIES
                        for horizon in lab.HORIZONS
                    },
                }
            )
        return pd.DataFrame(rows)

    monkeypatch.setattr(lab, "build_labels", legacy)
    result = lab.evaluate(factor, labels="legacy", plots=False, groups=3)
    assert set(result["summary"]["label"].astype(str)) == {
        f"ret_{family}_{horizon}d"
        for family in lab.FAMILIES
        for horizon in lab.HORIZONS
    }


def test_formal9_loader_rejects_duplicate_stock_day_keys(lab_tmp: Path) -> None:
    lab = _load_factor_lab()
    shard_root = lab_tmp / "shards"
    _write_formal_shards(shard_root)
    duplicate = pd.read_parquet(shard_root / "date=2024-01-02.parquet").iloc[[0]]
    duplicate.to_parquet(shard_root / "date=2024-01-05.parquet", index=False)
    lab.FORMAL_LABEL_SHARD_DIR = shard_root
    with pytest.raises(ValueError, match="duplicate|date mismatch"):
        lab.load_formal9_labels()


def test_formal_panel_orders_active_inventory_and_fails_closed_missing_stage2(
    lab_tmp: Path,
) -> None:
    lab = _load_factor_lab()
    raw_root = lab_tmp / "formal" / "shards"
    raw_root.mkdir(parents=True)
    pd.DataFrame(
        [
            {
                "date": "2024-01-02",
                "code": "000001",
                "raw_b": 0.2,
                "blocked_c": np.nan,
                "raw_a": 0.1,
            }
        ]
    ).to_parquet(raw_root / "date=2024-01-02.parquet", index=False)
    registry = lab_tmp / "registry.yaml"
    registry.write_text(
        yaml.safe_dump(
            {
                "records": [
                    {"formal_column": "raw_a", "status": "preregistered"},
                    {"formal_column": "stage2_b", "status": "preregistered"},
                    {"formal_column": "raw_b", "status": "retained"},
                    {"formal_column": "blocked_c", "status": "blocked"},
                    {"formal_column": "rejected_d", "status": "rejected"},
                ]
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    lab.FORMAL_PANEL_SHARD_DIR = raw_root
    lab.FORMAL_PREREGISTER_PATH = registry
    lab.DEFAULT_OUTPUT_ROOT = lab_tmp / "no-stage2"

    panel = lab.load_formal_panel()

    assert panel.columns.tolist() == [
        "date",
        "code",
        "raw_a",
        "stage2_b",
        "raw_b",
        "blocked_c",
    ]
    assert pd.isna(panel.loc[0, "stage2_b"])
    assert pd.isna(panel.loc[0, "blocked_c"])
    assert "rejected_d" not in panel.columns
