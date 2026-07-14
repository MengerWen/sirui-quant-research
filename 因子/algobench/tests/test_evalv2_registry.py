from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest

from algobench.evalv2.registry import Registry, RegistryValidationError
from algobench.evalv2.report import empty_scorecard


@contextmanager
def _registry_file(text: str):
    path = Path(__file__).with_name("_tmp_evalv2_factor_registry.yaml")
    path.write_text(text, encoding="utf-8")
    try:
        yield path
    finally:
        path.unlink(missing_ok=True)


def test_registry_loads_small_yaml_fixture():
    with _registry_file(
        """
consequence_vars:
  - hjm__advsel_bps
factors:
  - name: ccp__sruns
    method_family: m3_ccp
    claimed_class: generic
    claimed_mechanism: similar order-chain execution rhythm
    scale: stock_day
    direction: high_is_more
    features_used: [similar_order_chain, order_size, interarrival_time]
    cost_tier: lite
    notes: ""
""",
    ) as path:
        registry = Registry.load(path)

    assert registry.factor_names() == ["ccp__sruns"]
    assert registry.consequence_vars == ("hjm__advsel_bps",)
    assert registry.validate(panel_columns=["ccp__sruns"]).valid


def test_invalid_claimed_class_raises():
    with _registry_file(
        """
factors:
  - name: ccp__sruns
    method_family: m3_ccp
    claimed_class: robot
    claimed_mechanism: similar order-chain execution rhythm
    scale: stock_day
    direction: high_is_more
    features_used: [similar_order_chain]
    cost_tier: lite
""",
    ) as path:
        with pytest.raises(RegistryValidationError, match="invalid claimed_class"):
            Registry.load(path)


def test_duplicate_name_raises():
    with _registry_file(
        """
factors:
  - name: ccp__sruns
    method_family: m3_ccp
    claimed_class: generic
    claimed_mechanism: similar order-chain execution rhythm
    scale: stock_day
    direction: high_is_more
    features_used: [similar_order_chain]
    cost_tier: lite
  - name: ccp__sruns
    method_family: m3_ccp
    claimed_class: generic
    claimed_mechanism: duplicate row
    scale: stock_day
    direction: high_is_more
    features_used: [similar_order_chain]
    cost_tier: lite
""",
    ) as path:
        with pytest.raises(RegistryValidationError, match="duplicate factor names"):
            Registry.load(path)


def test_validate_reports_missing_panel_columns():
    with _registry_file(
        """
factors:
  - name: ccp__sruns
    method_family: m3_ccp
    claimed_class: generic
    claimed_mechanism: similar order-chain execution rhythm
    scale: stock_day
    direction: high_is_more
    features_used: [similar_order_chain]
    cost_tier: lite
  - name: ee__hft_ratio
    method_family: m1_ee
    claimed_class: active
    claimed_mechanism: fast cancel footprint
    scale: stock_day
    direction: high_is_more
    features_used: [cancel_lifetime]
    cost_tier: deep
""",
    ) as path:
        registry = Registry.load(path)

    result = registry.validate(panel_columns=["ccp__sruns"])

    assert not result.valid
    assert result.missing_columns == ("ee__hft_ratio",)


def test_empty_scorecard_has_required_columns():
    with _registry_file(
        """
factors:
  - name: ccp__sruns
    method_family: m3_ccp
    claimed_class: generic
    claimed_mechanism: similar order-chain execution rhythm
    scale: stock_day
    direction: high_is_more
    features_used: [similar_order_chain]
    cost_tier: lite
""",
    ) as path:
        registry = Registry.load(path)

    scorecard = empty_scorecard(registry)

    assert list(scorecard["name"]) == ["ccp__sruns"]
    for column in ["name", "claimed_class", "scale", "cost_tier", "credibility_grade"]:
        assert column in scorecard.columns
