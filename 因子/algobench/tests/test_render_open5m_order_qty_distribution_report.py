from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

import numpy as np
import pandas as pd
from PIL import Image

from algobench.order_qty_distribution import (
    build_log_binned_distribution,
    build_qty_summary,
    build_remainder100_distribution,
    reduce_exact_counts,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
RENDERER_PATH = REPO_ROOT / "scripts/render_open5m_order_qty_distribution_report.py"
CONFIG = (
    REPO_ROOT
    / "因子/algobench/configs/open5m_order_qty_distribution_szse_2024_2026q2_v1.yaml"
)
PLOT_NAMES = (
    "01_top100_exact_qty.png",
    "02_exact_rank_frequency.png",
    "03_log_binned_pmf_ccdf.png",
    "04_period_comparison.png",
    "05_monthly_top_qty_heatmap.png",
    "06_remainder100_by_side.png",
)


def _load_renderer():
    spec = importlib.util.spec_from_file_location("order_qty_renderer", RENDERER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _fixture_root(tmp_path: Path) -> tuple[Path, int]:
    root = tmp_path / "run"
    daily = pd.DataFrame(
        {
            "date": [
                "2024-01-02", "2024-01-02", "2024-01-02",
                "2025-02-03", "2025-02-03", "2025-02-03",
                "2026-04-01", "2026-04-01", "2026-04-01",
            ],
            "qty": [100, 150, 200, 100, 500, 550, 100, 1_000, 1_025],
            "side": ["B", "S", "S", "B", "B", "S", "B", "S", "S"],
            "ord_type": ["L", "L", "M", "L", "M", "L", "L", "M", "L"],
            "board": ["main", "main", "main", "main", "chi_next", "chi_next", "main", "chi_next", "chi_next"],
            "order_count": pd.Series([30, 3, 20, 25, 10, 2, 35, 8, 1], dtype="int64"),
        }
    )
    exact = reduce_exact_counts(daily)
    edges = np.asarray([1, 100, 150, 200, 500, 550, 1_000, 1_025, 1_026], dtype=np.int64)
    tables = {
        "qty_distribution_exact.parquet": exact,
        "qty_distribution_log_bins.parquet": build_log_binned_distribution(daily, edges),
        "qty_distribution_remainder100.parquet": build_remainder100_distribution(daily),
        "qty_summary.parquet": build_qty_summary(exact),
    }
    (root / "tables").mkdir(parents=True)
    for name, frame in tables.items():
        frame.to_parquet(root / "tables" / name, index=False)
    for day, frame in daily.groupby("date", sort=True):
        shard = root / "daily" / f"date={day}"
        shard.mkdir(parents=True)
        frame.to_parquet(shard / "qty_counts.parquet", index=False)
    quality = pd.DataFrame(
        {
            "date": sorted(daily["date"].unique()),
            "valid_qty_count": [53, 37, 44],
            "invalid_qty_count": [0, 0, 0],
            "duplicate_order_key_count": [0, 0, 0],
            "unknown_side_count": [0, 0, 0],
            "unknown_ord_type_count": [0, 0, 0],
        }
    )
    (root / "quality").mkdir()
    quality.to_parquet(root / "quality/daily_quality.parquet", index=False)
    return root, int(daily["order_count"].sum())


def test_renderer_creates_all_six_pngs_and_html(tmp_path: Path) -> None:
    renderer = _load_renderer()
    root, total = _fixture_root(tmp_path)

    result = renderer.render_report(
        output_root=root,
        revision="a" * 40,
        config_path=CONFIG,
    )

    assert result["valid_order_count"] == total
    for name in PLOT_NAMES:
        path = root / "plots" / name
        assert path.is_file()
        with Image.open(path) as image:
            image.verify()
    assert (root / "order_qty_distribution.html").is_file()


def test_report_numbers_equal_source_tables(tmp_path: Path) -> None:
    renderer = _load_renderer()
    root, total = _fixture_root(tmp_path)
    result = renderer.render_report(
        output_root=root, revision="a" * 40, config_path=CONFIG
    )
    html = (root / "order_qty_distribution.html").read_text(encoding="utf-8")

    assert f"有效订单 {total:,}" in html
    assert str(total) in html
    for name, digest in result["source_hashes"].items():
        assert name in html
        assert digest in html


def test_period_chart_uses_common_bins_and_axes(tmp_path: Path) -> None:
    renderer = _load_renderer()
    root, _ = _fixture_root(tmp_path)
    result = renderer.render_report(
        output_root=root, revision="a" * 40, config_path=CONFIG
    )
    x_limits = result["period_common_x_limits"]
    y_limits = result["period_common_y_limits"]

    assert len(x_limits) == len(y_limits) == 2
    assert 0 < x_limits[0] < x_limits[1]
    assert 0 < y_limits[0] < y_limits[1]


def test_remainder_chart_keeps_buy_and_sell_separate(tmp_path: Path) -> None:
    renderer = _load_renderer()
    root, _ = _fixture_root(tmp_path)
    result = renderer.render_report(
        output_root=root, revision="a" * 40, config_path=CONFIG
    )

    assert result["remainder_sides"] == ["B", "S"]
    with Image.open(root / "plots/06_remainder100_by_side.png") as image:
        assert image.height > image.width / 2


def test_report_contains_no_algorithm_identity_or_return_claim(tmp_path: Path) -> None:
    renderer = _load_renderer()
    root, _ = _fixture_root(tmp_path)
    renderer.render_report(output_root=root, revision="a" * 40, config_path=CONFIG)
    html = (root / "order_qty_distribution.html").read_text(encoding="utf-8")

    for forbidden in ("算法交易", "算法单", "机构身份", "未来收益", "rank ic", "return"):
        assert forbidden not in html.casefold()
