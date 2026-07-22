from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.paths import intraday_label_root


FAMILY_ID = "intraday_vwap_0944_0945_from_0933_v1"


def _load_factor_lab():
    path = Path(__file__).resolve().parents[1] / "research" / "factor_lab.py"
    spec = importlib.util.spec_from_file_location("factor_lab_intraday_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_intraday_family_metadata_loader_and_single_label_evaluation(tmp_path):
    lab = _load_factor_lab()
    family = load_formal_evaluation_specs().label_families[FAMILY_ID]
    shard_root = intraday_label_root(tmp_path, FAMILY_ID) / "shards"
    shard_root.mkdir(parents=True)
    factors: list[dict[str, object]] = []
    days = ("2026-04-01", "2026-04-02", "2026-04-03")
    return_column = family.return_columns[0]
    for day_index, day in enumerate(days):
        rows: list[dict[str, object]] = []
        for rank in range(1, 32):
            code = f"{rank:06d}"
            value = rank / 100.0 + day_index / 1_000.0
            factors.append({"code": code, "date": day, "value": value})
            rows.append(
                {
                    "code": code,
                    "date": day,
                    family.price_columns[0]: 10.0,
                    family.price_columns[1]: 10.0 * (1.0 + value / 100.0),
                    return_column: value / 100.0,
                }
            )
        pd.DataFrame(rows).to_parquet(
            shard_root / f"date={day}.parquet", index=False
        )

    metadata = lab.label_family_metadata(FAMILY_ID, output_root=tmp_path)
    assert metadata.shard_root == shard_root
    assert metadata.price_columns == family.price_columns
    assert metadata.return_columns == (return_column,)
    assert metadata.nw_lags == {return_column: 1}
    assert metadata.default_daily_label == return_column
    labels = lab.load_label_family(FAMILY_ID, output_root=tmp_path)
    assert labels.columns.tolist() == [
        "code",
        "date",
        *family.price_columns,
        return_column,
    ]

    result = lab.evaluate(
        pd.DataFrame(factors),
        labels=FAMILY_ID,
        output_root=tmp_path,
        plots=False,
        groups=3,
    )

    assert result["summary"]["label"].astype(str).tolist() == [return_column]
    assert result["summary"].loc[0, "n_days"] == len(days)
    assert result["summary"].loc[0, "sample_count"] == 31 * len(days)
    assert result["summary"].loc[0, "coverage"] == 1.0
    assert np.isclose(result["summary"].loc[0, "mean_ic"], 1.0)
    assert result["daily"]["label"].unique().tolist() == [return_column]
    assert result["availability"].index.tolist() == [return_column]
    assert lab._label_lag(return_column, metadata.nw_lags) == 1
    assert lab._label_parts(return_column) == ("label", 1)

    bundle = lab.FormalResultBundle(
        output_root=tmp_path,
        evaluation_id="intraday_open3m_vwap0944_0945_v1",
        record_id="record",
        manifest_sha256="b" * 64,
        availability_state="evaluated",
        manifest={
            "business_revision": "a" * 40,
            "revision": "a" * 40,
            "factor_window_id": "open3m_v1",
            "label_family_id": FAMILY_ID,
            "result_bundles": {"record": {"formal_column": "intraday-column"}},
        },
        tables={name: frame.reset_index() for name, frame in result.items()},
    )
    with pytest.raises(ValueError, match="factor column mismatch"):
        lab.validate_formal_result_bundle(
            bundle,
            expected_revision="a" * 40,
            expected_window_id="open3m_v1",
            expected_label_family_id=FAMILY_ID,
            expected_formal_column="wrong-column",
        )


def test_intraday_all_nan_factor_keeps_single_label_bundle_schema(tmp_path):
    lab = _load_factor_lab()
    family = load_formal_evaluation_specs().label_families[FAMILY_ID]
    return_column = family.return_columns[0]
    days = ("2026-04-01", "2026-04-02")
    factor = pd.DataFrame(
        [
            {"code": f"{rank:06d}", "date": day, "value": np.nan}
            for day in days
            for rank in range(1, 32)
        ]
    )
    labels = factor.loc[:, ["code", "date"]].copy()
    labels[return_column] = 0.01
    metadata = lab.LabelFamilyMetadata(
        family_id=FAMILY_ID,
        schema_version=family.schema_version,
        shard_root=tmp_path,
        price_columns=family.price_columns,
        return_columns=family.return_columns,
        nw_lags=family.nw_lags,
        default_dist_label=return_column,
        default_daily_label=return_column,
        spec_hash=family.spec_hash,
    )

    result = lab.evaluate(
        factor,
        labels=FAMILY_ID,
        label_data=labels,
        label_metadata_value=metadata,
        plots=False,
        groups=40,
    )

    assert tuple(result) == lab.FORMAL_RESULT_TABLES
    assert result["summary"]["label"].astype(str).tolist() == [return_column]
    assert result["summary"].loc[0, "sample_count"] == 0
    assert len(result["daily"]) == len(days)
    assert result["bins"]["count"].sum() == 0
    assert result["availability"].loc[return_column, "factor_coverage"] == 0.0
