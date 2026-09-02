from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pandas as pd
import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts/render_open5m_new_factor_prescreen_report.py"
SPEC = importlib.util.spec_from_file_location("prescreen_report", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _write_fixture(root: Path) -> None:
    root.mkdir()
    (root / "quality.json").write_text(
        json.dumps(
            {
                "date_count": 1,
                "stock_day_count": 2,
                "message_count": 20,
                "window": "[09:30:00,09:35:00)",
                "off_grid_count": 0,
                "duplicate_message_count": 0,
                "orphan_count": 0,
                "unobservable_book_count": 1,
            }
        ),
        encoding="utf-8",
    )
    pd.DataFrame(
        [
            {
                "candidate_id": "C1.1",
                "status": "not_run",
                "eligible_count": 10,
                "decidable_count": 10,
                "coverage": 1.0,
            }
        ]
    ).to_parquet(root / "candidate_summary.parquet", index=False)
    pd.DataFrame(
        [
            {
                "candidate_id": "C1.1",
                "date": "2026-04-01",
                "period": "2026H1",
                "stratum": "all",
                "coordinate": "both",
                "count": 4,
                "total": 10,
                "mass": 0.4,
            },
            {
                "candidate_id": "C1.1",
                "date": "2026-04-01",
                "period": "2026H1",
                "stratum": "all",
                "coordinate": "neither",
                "count": 6,
                "total": 10,
                "mass": 0.6,
            },
        ]
    ).to_parquet(root / "shape_bins.parquet", index=False)
    pd.DataFrame(
        [
            {
                "candidate_id": "C1.1",
                "null_id": "qty_price_permutation",
                "coordinate": "both",
                "actual": 0.4,
                "null_mean": 0.3,
                "envelope_lower_99": 0.2,
                "envelope_upper_99": 0.5,
                "excess": 0.1,
                "ratio": 4 / 3,
                "replicates": 199,
            }
        ]
    ).to_parquet(root / "null_summary.parquet", index=False)
    pd.DataFrame(
        [
            {
                "candidate_id": "C1.1",
                "date": "2026-04-01",
                "coordinate": "both",
                "actual_mass": 0.4,
                "null_mean_mass": 0.3,
                "excess": 0.1,
            }
        ]
    ).to_parquet(root / "daily_persistence.parquet", index=False)
    pd.DataFrame(
        [
            {
                "candidate_id": "C1.1",
                "rank": 1,
                "coordinate": "both",
                "actual": 0.4,
                "null_mean": 0.3,
                "excess": 0.1,
                "ratio": 4 / 3,
                "coverage": 1.0,
                "cross_period_direction": "not_evaluated",
            }
        ]
    ).to_parquet(root / "top_modes.parquet", index=False)
    (root / "PRESCREEN_RESULT.json").write_text(
        json.dumps(
            {
                "schema_version": "new-factor-prescreen-result-v1",
                "workflow_status": "awaiting_human_approval",
                "candidates": [
                    {
                        "candidate_id": "C1.1",
                        "status": "not_run",
                        "data_path": "order_fields",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def test_report_locks_pages_shared_coordinates_envelope_quality_and_traceability(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run"
    _write_fixture(root)
    output = root / "mechanism_prescreen.html"

    result = MODULE.render_report(run_root=root, output_html=output)
    html = output.read_text(encoding="utf-8")

    assert result == output
    for page in "ABCDEF":
        assert f'id="page-{page.lower()}"' in html
    assert "NO FORWARD-RETURN LABELS USED" in html
    assert "99% simultaneous null envelope" in html
    assert 'data-shared-x="true"' in html
    for filename in (
        "quality.json",
        "candidate_summary.parquet",
        "shape_bins.parquet",
        "null_summary.parquet",
        "daily_persistence.parquet",
        "top_modes.parquet",
        "PRESCREEN_RESULT.json",
    ):
        assert f'data-source="{filename}"' in html
    assert "算法单已识别" not in html
    assert "因子有效" not in html


def test_report_rejects_shape_totals_that_do_not_conserve_machine_counts(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run"
    _write_fixture(root)
    shape_path = root / "shape_bins.parquet"
    shape = pd.read_parquet(shape_path)
    shape.loc[0, "total"] = 11
    shape.to_parquet(shape_path, index=False)

    with pytest.raises(ValueError, match="shape-bin conservation"):
        MODULE.render_report(
            run_root=root,
            output_html=root / "mechanism_prescreen.html",
        )
