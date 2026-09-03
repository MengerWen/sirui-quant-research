from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from algobench.new_factor_prescreen_registry import (
    FORBIDDEN_REGISTRY_KEYS,
    load_prescreen_registry,
)


REPO_ROOT = Path(__file__).resolve().parents[3]
REGISTRY_PATH = (
    REPO_ROOT
    / "PLAN/factor_preregister_intraday_open5m_new_factor_prescreen_v1.yaml"
)


def _walk_keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return {str(key).casefold() for key in value} | set().union(
            *(_walk_keys(item) for item in value.values()), set()
        )
    if isinstance(value, list):
        return set().union(*(_walk_keys(item) for item in value), set())
    return set()


def test_registry_freezes_actual_only_diagnostics_dates_scales_and_coordinates() -> None:
    registry = load_prescreen_registry(REGISTRY_PATH)

    assert registry.schema_version == "new-factor-mechanism-actual-only-prescreen-v1"
    assert registry.market == "mkt_szse"
    assert registry.benchmark_date == "2026-04-01"
    assert registry.full_history == ("2024-01-01", "2026-06-30")
    assert registry.window == ("09:30:00", "09:35:00")
    assert registry.candidate_ids == (
        "C1.1",
        "C1.2",
        "C1.3",
        "C1.4",
        "C2",
        "C3.1",
        "C3.2",
        "C3.3",
        "C3.4",
        "C4",
        "C5",
        "C6",
        "C7.1",
        "C7.2",
        "C7.3",
    )
    assert registry.enabled_candidate_ids == (
        "C1.1",
        "C1.3",
        "C1.4",
        "C3.2",
        "C3.3",
        "C7.1",
    )
    assert registry.analysis_mode == "actual_only"
    assert registry.randomization_replicates == 0
    assert registry.inference_scope == "descriptive_only"
    assert registry.scales["C3.2"] == (5, 20)
    assert registry.chart_coordinates["C1.4"] == tuple(range(10))
    assert len(registry.canonical_hash) == 64


def test_registry_keeps_actual_statistics_without_p0_randomization() -> None:
    registry = load_prescreen_registry(REGISTRY_PATH)

    c11 = registry.candidate("C1.1")
    assert c11["statistics"]["share_grid_mass"]["role"] == "descriptive_only"
    assert c11["statistics"]["notional_grid_mass"]["role"] == "descriptive_only"

    c13 = registry.candidate("C1.3")
    assert "nulls" not in c13

    c2 = registry.candidate("C2")
    assert c2["primary_statistic"] == "pearson_dispersion_lower_tail_z"
    assert c2["selection_correction"] == "repeat_scale_max_search_in_each_null"

    c6 = registry.candidate("C6")
    assert c6["primary_coordinate"] == "delta_ticks_from_same_side_best_pre"
    assert c6["price_level_r2_role"] == "audit_only"


def test_registry_rejects_forward_labels_and_formal_factor_writes(
    tmp_path: Path,
) -> None:
    raw = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
    assert not (_walk_keys(raw) & FORBIDDEN_REGISTRY_KEYS)

    for key in (
        "forward_return_id",
        "ic",
        "rank_ic",
        "formal_factor_column",
        "auto_modify_formal_registry",
    ):
        mutated = dict(raw)
        mutated[key] = "forbidden"
        path = tmp_path / f"{key}.yaml"
        path.write_text(yaml.safe_dump(mutated), encoding="utf-8")
        with pytest.raises(ValueError, match="forbidden"):
            load_prescreen_registry(path)


def test_registry_hash_is_canonical_across_yaml_key_order(tmp_path: Path) -> None:
    raw = yaml.safe_load(REGISTRY_PATH.read_text(encoding="utf-8"))
    reversed_raw = dict(reversed(list(raw.items())))
    path = tmp_path / "reordered.yaml"
    path.write_text(
        yaml.safe_dump(reversed_raw, sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )

    expected = load_prescreen_registry(REGISTRY_PATH)
    actual = load_prescreen_registry(path)
    assert actual.canonical_hash == expected.canonical_hash
