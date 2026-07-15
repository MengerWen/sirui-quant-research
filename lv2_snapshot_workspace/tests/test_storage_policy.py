from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from snapshot import io as doris_io
from snapshot.storage_policy import (
    ALLOWED_DERIVED_ARTIFACTS,
    assert_allowed_derived_artifact,
    forbidden_doris_l2_cache_names,
)


def test_allow_list_covers_every_approved_derived_category() -> None:
    assert set(ALLOWED_DERIVED_ARTIFACTS) == {
        "snapshot",
        "lifecycle",
        "feature",
        "flag",
        "panel",
        "scorecard",
        "model",
        "report",
        "manifest",
        "telemetry",
        "availability",
        "plot",
    }
    assert assert_allowed_derived_artifact(
        "outputs/snapshots/code=000001/snapshots.parquet", kind="snapshot"
    ) == Path("outputs/snapshots/code=000001/snapshots.parquet")


@pytest.mark.parametrize(
    "name",
    [
        "events.parquet",
        "events_full.parquet",
        "event_records.parquet",
        "order_features.parquet",
        "standardized.parquet",
        "midpoints.parquet",
        "raw_order.arrow",
        "standardized-trade.csv",
    ],
)
def test_raw_like_doris_l2_cache_names_are_rejected(name: str) -> None:
    with pytest.raises(ValueError, match="forbidden"):
        assert_allowed_derived_artifact(Path("cache") / name, kind="feature")


def test_doris_gateway_has_no_disk_writer() -> None:
    source = inspect.getsource(doris_io)

    assert ".to_parquet(" not in source
    assert ".to_csv(" not in source
    assert ".write_bytes(" not in source
    assert ".write_text(" not in source
    assert "pickle.dump" not in source


def test_production_raw_l2_modules_do_not_name_forbidden_caches() -> None:
    repository = Path(__file__).resolve().parents[2]
    roots = [
        repository / "lv2_snapshot_workspace" / "src" / "snapshot",
        repository / "因子" / "lowlat" / "src" / "lowlat",
        repository / "因子" / "clusterlob" / "src" / "clusterlob",
        repository / "因子" / "algobench" / "src" / "algobench",
    ]
    forbidden = forbidden_doris_l2_cache_names()
    violations: list[str] = []
    for root in roots:
        for path in root.rglob("*.py"):
            if path.name == "storage_policy.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            string_values = {
                node.value.lower()
                for node in ast.walk(tree)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
            }
            for value in string_values:
                name = Path(value).name
                if name in forbidden:
                    violations.append(f"{path.relative_to(repository)}: {name}")

    assert violations == []
