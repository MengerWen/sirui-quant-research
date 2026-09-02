from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts/select_open5m_calibration_benchmark_day.py"


def _load():
    spec = importlib.util.spec_from_file_location("benchmark_selector", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _row(day: str, value: int) -> dict[str, object]:
    return {
        "date": day,
        "stock_count": value,
        "l1_events": value,
        "orders": value,
        "trades": value,
        "raw_bytes": value,
        "metadata_complete": True,
    }


def test_selector_uses_average_true_ranks_and_closest_p75() -> None:
    selector = _load()
    rows = [
        _row("2026-01-02", 10),
        _row("2026-01-05", 20),
        _row("2026-01-06", 20),
        _row("2026-01-07", 40),
    ]

    evidence = selector.select_benchmark_day(rows)

    # Tied 20s receive their average rank; the earlier date wins the equal-distance tie.
    assert evidence["selected_date"] == "2026-01-05"
    ranked = {row["date"]: row["composite_rank"] for row in evidence["ranked_dates"]}
    assert ranked["2026-01-05"] == pytest.approx(ranked["2026-01-06"])
    assert evidence["target_percentile"] == 0.75
    assert evidence["selection_method"] == "closest_to_p75_average_true_rank_v1"


def test_selector_rejects_incomplete_or_duplicate_metadata() -> None:
    selector = _load()
    incomplete = _row("2026-01-02", 1)
    incomplete["orders"] = None
    with pytest.raises(ValueError, match="complete"):
        selector.select_benchmark_day([incomplete])
    with pytest.raises(ValueError, match="duplicate"):
        selector.select_benchmark_day([_row("2026-01-02", 1), _row("2026-01-02", 2)])


def test_selector_writes_reviewable_evidence(tmp_path: Path) -> None:
    selector = _load()
    output = tmp_path / "benchmark_day_selection.json"

    selector.write_selection_evidence([_row("2026-01-02", 1)], output)

    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["selected_date"] == "2026-01-02"
    assert payload["metadata_fields"] == [
        "stock_count",
        "l1_events",
        "orders",
        "trades",
        "raw_bytes",
    ]

