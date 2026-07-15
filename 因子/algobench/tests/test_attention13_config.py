from __future__ import annotations

from pathlib import Path

import pytest

from algobench.attention import ATTENTION_FACTOR_COLUMNS, TRACE_NAMES
from algobench.config import load_config


@pytest.fixture(autouse=True)
def _server_paths(monkeypatch, tmp_path):
    repository = Path(__file__).resolve().parents[3]
    monkeypatch.setenv("SIRUI_REPO_ROOT", str(repository))
    monkeypatch.setenv("SIRUI_OUTPUT_ROOT", str(tmp_path / "outputs"))


def test_attention13_m202507_config_is_frozen():
    cfg = load_config("configs/attention13_m202507.yaml")

    assert "attention_workers" not in cfg.raw["runtime"]
    assert cfg.raw["evaluation"]["periods"] == {
        "m202507": ["2025-07-01", "2025-07-31"]
    }
    assert cfg.raw["attention"]["factor_sets"] == [
        "ee",
        "fast_cancel_500ms",
        "fast_cancel_1s",
        "fast_cancel_2s",
        "fast_cancel_10s",
        "cancel_any",
        "taker",
        "sruns",
        "core_union",
    ]
    assert cfg.raw["attention"]["fast_cancel_thresholds_s"] == [0.5, 1.0, 2.0, 10.0]
    assert cfg.raw["labels"]["families"] == [
        "close_to_close",
        "close_to_open",
        "next_open_to_close",
    ]
    assert cfg.raw["labels"]["primary_family"] == "close_to_close"
    assert cfg.raw["labels"]["horizons_trading_days"] == [1, 2, 3]
    assert cfg.raw["evaluation"]["primary_ic"] == "rank_ic"
    assert cfg.raw["evaluation"]["group_count"] == 40
    assert cfg.raw["evaluation"]["equal_width_bins"] == 100


def test_attention13_detector_parameters_are_copied_without_changes():
    old = load_config("configs/attention_ic_1d3d.yaml")
    new = load_config("configs/attention13_m202507.yaml")

    assert new.raw["methods"]["m1_ee"] == old.raw["methods"]["m1_ee"]
    assert new.raw["methods"]["m3_ccp"] == old.raw["methods"]["m3_ccp"]

    old_evaluation = {key: value for key, value in old.raw["evaluation"].items() if key != "periods"}
    new_evaluation = {key: value for key, value in new.raw["evaluation"].items() if key != "periods"}
    assert new.raw["universe"] == old.raw["universe"]
    assert new_evaluation == old_evaluation
    for key, value in old.raw["labels"].items():
        assert new.raw["labels"][key] == value

    old_text = _normalized_config_text(old.path)
    new_text = _normalized_config_text(new.path)
    assert _subblock(old_text, "  m1_ee:", "  m3_ccp:") == _subblock(
        new_text, "  m1_ee:", "  m3_ccp:"
    )
    assert _subblock(old_text, "  m3_ccp:", "\n# Retained") == _subblock(
        new_text, "  m3_ccp:", "\n# Retained"
    )


def test_attention13_registry_has_nine_sets_and_twenty_seven_factors():
    assert TRACE_NAMES == (
        "ee",
        "fast_cancel_500ms",
        "fast_cancel_1s",
        "fast_cancel_2s",
        "fast_cancel_10s",
        "cancel_any",
        "taker",
        "sruns",
        "core_union",
    )
    assert len(ATTENTION_FACTOR_COLUMNS) == 27
    assert len(set(ATTENTION_FACTOR_COLUMNS)) == 27


def _normalized_config_text(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _subblock(text: str, start: str, end: str) -> str:
    start_index = text.index(start)
    end_index = text.index(end, start_index)
    return text[start_index:end_index]
