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


def test_formal9_loader_and_evaluate_expand_every_result_table(
    lab_tmp: Path,
    monkeypatch,
) -> None:
    lab = _load_factor_lab()
    monkeypatch.setattr(lab.plt, "show", lambda: None)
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
    assert set(("sample_count", "coverage")).issubset(result["summary"].columns)
    assert result["summary"]["sample_count"].eq(31 * 3).all()
    assert result["summary"]["coverage"].eq(1.0).all()
    assert result["availability"]["factor_sample_count"].eq(31 * 3).all()
    assert result["availability"]["factor_coverage"].eq(1.0).all()
    for label in expected:
        assert f"{label}_bps" in result["groups"]
        assert f"{label}_na" in result["groups"]
        assert f"{label}_bps" in result["bins"]
    assert np.allclose(result["summary"]["mean_ic"], 1.0)

    manifest = {
        "business_revision": "a" * 40,
        "revision": "a" * 40,
        "factor_window_id": "open1h_v1",
        "label_family_id": "formal9_d1_1030_v1",
        "factor_window_spec_hash": "window-hash",
        "label_spec_hash": "label-hash",
        "evaluation_config_hash": "config-hash",
        "registry_hash": "registry-hash",
        "date_count": 3,
        "result_bundles": {
            "record": {"formal_column": "formal-column"}
        },
    }
    bundle = lab.FormalResultBundle(
        output_root=lab_tmp / "formal-run",
        evaluation_id="interday_open1h_formal9_v1",
        record_id="record",
        manifest_sha256="b" * 64,
        availability_state="evaluated",
        manifest=manifest,
        tables={name: frame.reset_index() for name, frame in result.items()},
    )
    lab.validate_formal_result_bundle(
        bundle,
        expected_revision="a" * 40,
        expected_window_id="open1h_v1",
        expected_label_family_id="formal9_d1_1030_v1",
        expected_formal_column="formal-column",
    )
    identity = lab.formal_result_bundle_identity(bundle)
    assert identity["evaluation_id"] == "interday_open1h_formal9_v1"
    assert identity["factor_window_spec_hash"] == "window-hash"
    figures = lab.plot_formal_result_bundle(bundle, title_prefix="interday")
    assert set(figures) == {"daily_rank_ic", "weekly_rank_ic", "groups", "bins"}
    for figure in figures.values():
        lab.plt.close(figure)


def test_formal_bundle_bins_figure_uses_shared_factor_value_subplots(
    lab_tmp: Path,
    monkeypatch,
) -> None:
    lab = _load_factor_lab()
    lab.plt.switch_backend("Agg")
    monkeypatch.setattr(lab.plt, "show", lambda: None)
    left_edges = np.linspace(-1.0, 0.98, 100)
    counts = np.arange(100) % 9
    returns = np.linspace(-25.0, 25.0, 100)
    returns[[5, 14, 23]] = np.nan
    bins = pd.DataFrame(
        {
            "bin_id": np.arange(100),
            "left_edge": left_edges,
            "count": counts,
            "ret_future_bps": returns,
        }
    )
    bins_before = bins.copy(deep=True)
    bundle = lab.FormalResultBundle(
        output_root=lab_tmp / "formal-run",
        evaluation_id="intraday_open3m_vwap0944_0945_v1",
        record_id="record",
        manifest_sha256="b" * 64,
        availability_state="evaluated",
        manifest={},
        tables={
            "daily": pd.DataFrame(
                {
                    "date": ["2024-01-02", "2024-01-03"],
                    "label": ["ret_future", "ret_future"],
                    "rank_ic": [0.1, -0.1],
                }
            ),
            "weekly": pd.DataFrame(
                {
                    "iso_week": ["2024-W01"],
                    "label": ["ret_future"],
                    "mean_ic": [0.0],
                }
            ),
            "groups": pd.DataFrame(
                {
                    "group_id": [0, 1],
                    "ret_future_bps": [-1.0, 1.0],
                    "factor_mean": [-0.5, 0.5],
                }
            ),
            "bins": bins,
        },
    )

    figures = lab.plot_formal_result_bundle(
        bundle,
        title_prefix="intraday",
    )

    assert set(figures) == {"daily_rank_ic", "weekly_rank_ic", "groups", "bins"}
    assert all(figures[name].axes for name in ("daily_rank_ic", "weekly_rank_ic", "groups"))
    bins_figure = figures["bins"]
    assert len(bins_figure.axes) == 2
    distribution_ax, returns_ax = bins_figure.axes
    assert distribution_ax.get_shared_x_axes().joined(
        distribution_ax,
        returns_ax,
    )

    width = left_edges[1] - left_edges[0]
    centers = left_edges + width / 2.0
    assert len(distribution_ax.patches) == 100
    assert np.allclose(
        [patch.get_height() for patch in distribution_ax.patches],
        counts,
    )
    assert np.allclose(
        [
            patch.get_x() + patch.get_width() / 2.0
            for patch in distribution_ax.patches
        ],
        centers,
    )
    assert np.allclose(
        [patch.get_width() for patch in distribution_ax.patches],
        width,
    )

    shown = (counts >= 5) & ~np.isnan(returns)
    assert len(returns_ax.patches) == int(shown.sum())
    assert np.allclose(
        [patch.get_height() for patch in returns_ax.patches],
        returns[shown],
    )
    assert np.allclose(
        [
            patch.get_x() + patch.get_width() / 2.0
            for patch in returns_ax.patches
        ],
        centers[shown],
    )
    assert any(
        np.allclose(line.get_ydata(), 0.0)
        for line in returns_ax.lines
    )
    assert distribution_ax.get_ylabel() == "stock-day count"
    assert returns_ax.get_xlabel() == "factor value"
    assert returns_ax.get_ylabel() == "ret_future (bps)"
    assert "factor distribution" in distribution_ax.get_title()
    assert "mean ret_future by factor value" in distribution_ax.get_title()
    pd.testing.assert_frame_equal(bins, bins_before)

    for figure in figures.values():
        lab.plt.close(figure)


def test_formal9_all_nan_factor_returns_complete_auditable_tables(
    lab_tmp: Path,
) -> None:
    lab = _load_factor_lab()
    shard_root = lab_tmp / "shards"
    factor = _write_formal_shards(shard_root)
    factor["value"] = np.nan
    lab.FORMAL_LABEL_SHARD_DIR = shard_root

    result = lab.evaluate(factor, labels="formal9", plots=False, groups=40)

    assert tuple(result) == lab.FORMAL_RESULT_TABLES
    assert len(result["summary"]) == len(FORMAL_RETURN_COLUMNS)
    assert result["summary"]["n_days"].eq(0).all()
    assert result["summary"]["sample_count"].eq(0).all()
    assert result["summary"]["coverage"].isna().all()
    assert len(result["daily"]) == 3 * len(FORMAL_RETURN_COLUMNS)
    assert result["daily"]["n"].eq(0).all()
    assert result["weekly"].empty
    assert result["groups"].empty
    assert len(result["bins"]) == 100
    assert result["bins"]["count"].eq(0).all()
    assert result["availability"]["factor_sample_count"].eq(0).all()
    assert result["availability"]["factor_coverage"].eq(0.0).all()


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


def _configure_projected_formal_panel(lab, root: Path) -> Path:
    raw_root = root / "formal" / "shards"
    raw_root.mkdir(parents=True)
    output_root = root / "outputs"
    for offset, day in enumerate(("2024-01-02", "2024-01-03"), start=1):
        pd.DataFrame(
            [
                {
                    "code": f"{offset:06d}",
                    "date": day,
                    "raw_a": offset / 10,
                    "raw_extra": offset * 100,
                    "blocked_c": np.nan,
                }
            ]
        ).to_parquet(raw_root / f"date={day}.parquet", index=False)
    registry = root / "registry.yaml"
    registry.write_text(
        yaml.safe_dump(
            {
                "records": [
                    {"formal_column": "raw_a", "status": "preregistered"},
                    {"formal_column": "raw_extra", "status": "preregistered"},
                    {"formal_column": "missing_value", "status": "preregistered"},
                    {"formal_column": "blocked_c", "status": "blocked"},
                ]
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    lab.FORMAL_PANEL_SHARD_DIR = raw_root
    lab.FORMAL_PREREGISTER_PATH = registry
    lab.DEFAULT_OUTPUT_ROOT = output_root
    return raw_root


def test_formal_panel_projection_reads_primary_columns_only(
    lab_tmp: Path,
    monkeypatch,
) -> None:
    lab = _load_factor_lab()
    raw_root = _configure_projected_formal_panel(lab, lab_tmp)
    real_read_parquet = lab.pd.read_parquet
    reads: list[tuple[Path, list[str] | None]] = []

    def observed_read_parquet(path, *args, **kwargs):
        selected = kwargs.get("columns")
        reads.append(
            (Path(path), None if selected is None else list(selected))
        )
        return real_read_parquet(path, *args, **kwargs)

    monkeypatch.setattr(lab.pd, "read_parquet", observed_read_parquet)
    projected = lab.load_formal_panel(
        columns=["raw_a"],
    )
    projection_reads = list(reads)
    full = lab.load_formal_panel()

    assert projected.columns.tolist() == [
        "code",
        "date",
        "raw_a",
    ]
    assert {
        tuple(columns or [])
        for path, columns in projection_reads
        if path.parent == raw_root
    } == {("code", "date", "raw_a")}
    pd.testing.assert_frame_equal(
        projected,
        full.loc[:, ["code", "date", "raw_a"]],
    )

    with pytest.raises(RuntimeError, match="formal column is not produced yet"):
        lab.load_formal_panel(columns=["missing_value"])


def test_formal_panel_projection_validates_only_requested_blocked_columns(
    lab_tmp: Path,
) -> None:
    lab = _load_factor_lab()
    raw_root = _configure_projected_formal_panel(lab, lab_tmp)
    path = raw_root / "date=2024-01-02.parquet"
    frame = pd.read_parquet(path)
    frame["blocked_c"] = 1.0
    frame.to_parquet(path, index=False)

    projected = lab.load_formal_panel(columns=["raw_a"])
    assert projected["raw_a"].notna().all()
    with pytest.raises(ValueError, match="blocked formal columns contain values"):
        lab.load_formal_panel(columns=["blocked_c"])


def test_formal_panel_projection_still_rejects_primary_schema_drift(
    lab_tmp: Path,
) -> None:
    lab = _load_factor_lab()
    raw_root = _configure_projected_formal_panel(lab, lab_tmp)
    path = raw_root / "date=2024-01-03.parquet"
    drifted = pd.read_parquet(path).drop(columns=["raw_extra"])
    drifted.to_parquet(path, index=False)

    with pytest.raises(ValueError, match="formal panel shard schema drift"):
        lab.load_formal_panel(columns=["raw_a"])
