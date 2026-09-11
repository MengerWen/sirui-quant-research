from __future__ import annotations

from copy import deepcopy
from datetime import time
from pathlib import Path
from types import MappingProxyType

import pytest
import yaml

from algobench.formal_evaluation_specs import (
    IntradayLabelSpec,
    load_formal_evaluation_specs,
)
from algobench.paths import DEFAULT_FORMAL_EVALUATION_CONFIG


OPEN5M_EVALUATION_CONFIG = (
    Path(__file__).resolve().parents[1]
    / "configs"
    / "formal_evaluation_intraday_open5m_2025_2026h1_v1.yaml"
)


def _document() -> dict[str, object]:
    return yaml.safe_load(DEFAULT_FORMAL_EVALUATION_CONFIG.read_text(encoding="utf-8"))


def _write(tmp_path: Path, document: dict[str, object], name: str = "evaluation.yaml") -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(document, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return path


def test_evaluation_cache_tracks_complete_content_and_retains_immutable_contract(tmp_path):
    import os
    document = _document()
    path = _write(tmp_path, document)
    original = load_formal_evaluation_specs(path)
    assert load_formal_evaluation_specs(path) is original
    with pytest.raises(TypeError):
        original.factor_windows["extra"] = original.factor_windows["open1h_v1"]
    with pytest.raises(TypeError):
        next(iter(original.label_families.values())).nw_lags["extra"] = 1
    stat = path.stat()
    document["factor_windows"]["open1h_v1"]["preopen_context"] = "context-a"
    _write(tmp_path, document)
    first = load_formal_evaluation_specs(path)
    document["factor_windows"]["open1h_v1"]["preopen_context"] = "context-b"
    _write(tmp_path, document)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    second = load_formal_evaluation_specs(path)
    assert second.factor_windows["open1h_v1"].preopen_context == "context-b"
    assert first.config_hash != second.config_hash
    path.unlink()
    with pytest.raises(FileNotFoundError):
        load_formal_evaluation_specs(path)


def test_loads_two_frozen_windows_one_intraday_label_and_two_bindings() -> None:
    specs = load_formal_evaluation_specs()

    assert isinstance(specs.factor_windows, MappingProxyType)
    assert tuple(specs.factor_windows) == ("open1h_v1", "open3m_v1")
    assert specs.factor_windows["open1h_v1"].evidence_end_exclusive == time(10, 30)
    assert specs.factor_windows["open3m_v1"].evidence_end_exclusive == time(9, 33)
    assert specs.factor_windows["open3m_v1"].output_token == "win_0930_0933"

    intraday = specs.label_families["intraday_vwap_0944_0945_from_0933_v1"]
    assert isinstance(intraday, IntradayLabelSpec)
    assert intraday.anchor_time == time(9, 33)
    assert intraday.target_start_inclusive == time(9, 44)
    assert intraday.target_end_exclusive == time(9, 45)
    assert intraday.return_columns == (
        "ret_intraday_vwap_0944_0945_from_d1_0933_last",
    )
    assert intraday.nw_lags == {
        "ret_intraday_vwap_0944_0945_from_d1_0933_last": 1,
    }
    assert [binding.evaluation_id for binding in specs.evaluations] == [
        "interday_open1h_formal9_v1",
        "intraday_open3m_vwap0944_0945_v1",
    ]
    assert specs.query_data_time_upper_bound() == time(10, 30)
    assert specs.query_data_time_upper_bound(
        ["intraday_open3m_vwap0944_0945_v1"]
    ) == time(9, 45)
    assert specs.consumer_required_time_intervals(
        ["intraday_open3m_vwap0944_0945_v1"],
        build_labels=False,
    ) == {
        "order": ((None, "09:33:00"),),
        "trade": ((None, "09:33:00"),),
        "cancel": ((None, "09:33:00"),),
    }
    assert specs.consumer_required_time_intervals(
        ["intraday_open3m_vwap0944_0945_v1"],
        build_labels=True,
    )["trade"] == (
        (None, "09:33:00"),
        ("09:44:00", "09:45:00"),
    )


def test_loads_frozen_open5m_intraday_contract() -> None:
    specs = load_formal_evaluation_specs(OPEN5M_EVALUATION_CONFIG)

    assert tuple(specs.factor_windows) == ("open5m_v1",)
    window = specs.factor_windows["open5m_v1"]
    assert window.evidence_start == time(9, 30)
    assert window.evidence_end_exclusive == time(9, 35)
    assert window.output_token == "win_0930_0935"

    label = specs.label_families[
        "intraday_vwap_0944_0945_from_0935_v1"
    ]
    assert isinstance(label, IntradayLabelSpec)
    assert label.anchor_time == time(9, 35)
    assert label.target_start_inclusive == time(9, 44)
    assert label.target_end_exclusive == time(9, 45)
    assert label.price_columns == (
        "price_d1_0935_last_raw",
        "price_d1_vwap_0944_0945_raw",
    )
    assert label.return_columns == (
        "ret_intraday_vwap_0944_0945_from_d1_0935_last",
    )
    assert [binding.evaluation_id for binding in specs.evaluations] == [
        "intraday_open5m_vwap0944_0945_v1"
    ]
    assert specs.consumer_required_time_intervals(
        ["intraday_open5m_vwap0944_0945_v1"],
        build_labels=True,
    ) == {
        "order": ((None, "09:35:00"),),
        "trade": (
            (None, "09:35:00"),
            ("09:44:00", "09:45:00"),
        ),
        "cancel": ((None, "09:35:00"),),
    }


def test_open5m_frozen_schema_rejects_changed_anchor(tmp_path: Path) -> None:
    document = yaml.safe_load(OPEN5M_EVALUATION_CONFIG.read_text(encoding="utf-8"))
    document["label_families"][
        "intraday_vwap_0944_0945_from_0935_v1"
    ]["anchor"]["time"] = "09:34:59"

    with pytest.raises(ValueError, match="anchor_time.*factor window end"):
        load_formal_evaluation_specs(_write(tmp_path, document))


def test_hashes_are_stable_under_yaml_key_reordering(tmp_path: Path) -> None:
    original = _document()
    reordered = {
        "evaluations": original["evaluations"],
        "label_families": original["label_families"],
        "factor_windows": original["factor_windows"],
        "schema_version": original["schema_version"],
    }

    first = load_formal_evaluation_specs(_write(tmp_path, original, "first.yaml"))
    second = load_formal_evaluation_specs(_write(tmp_path, reordered, "second.yaml"))

    assert first.config_hash == second.config_hash
    assert first.factor_windows["open3m_v1"].spec_hash == second.factor_windows["open3m_v1"].spec_hash
    first_intraday = first.label_families["intraday_vwap_0944_0945_from_0933_v1"]
    second_intraday = second.label_families["intraday_vwap_0944_0945_from_0933_v1"]
    assert first_intraday.spec_hash == second_intraday.spec_hash


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (
            lambda doc: doc["factor_windows"]["open3m_v1"].__setitem__(
                "output_token", "win_0930_1030"
            ),
            "output_token.*unique",
        ),
        (
            lambda doc: doc["factor_windows"]["open3m_v1"].__setitem__(
                "evidence_end_exclusive", "09:29:59"
            ),
            "evidence_start.*evidence_end_exclusive",
        ),
        (
            lambda doc: doc["label_families"]["intraday_vwap_0944_0945_from_0933_v1"][
                "anchor"
            ].__setitem__("time", "09:32:59"),
            "anchor_time.*factor window end",
        ),
        (
            lambda doc: doc["label_families"]["intraday_vwap_0944_0945_from_0933_v1"][
                "target"
            ].__setitem__("start_inclusive", "09:32:59"),
            "factor window end.*target start",
        ),
        (
            lambda doc: doc["label_families"]["intraday_vwap_0944_0945_from_0933_v1"][
                "target"
            ].__setitem__("start_inclusive", "09:43:00"),
            "frozen evidence/label intervals",
        ),
        (
            lambda doc: doc["evaluations"][0].__setitem__(
                "factor_window_id", "missing_window"
            ),
            "unknown factor_window_id",
        ),
        (
            lambda doc: doc["label_families"]["intraday_vwap_0944_0945_from_0933_v1"].__setitem__(
                "return_columns", ["bad-column"]
            ),
            "invalid column",
        ),
    ],
)
def test_rejects_invalid_documents(tmp_path: Path, mutate, match: str) -> None:
    document = deepcopy(_document())
    mutate(document)
    with pytest.raises(ValueError, match=match):
        load_formal_evaluation_specs(_write(tmp_path, document))


def test_semantic_change_changes_hash(tmp_path: Path) -> None:
    original = _document()
    changed = deepcopy(original)
    changed["factor_windows"]["open3m_v1"]["evidence_start"] = "09:30:01"

    first = load_formal_evaluation_specs(_write(tmp_path, original, "first.yaml"))
    second = load_formal_evaluation_specs(_write(tmp_path, changed, "second.yaml"))

    assert first.config_hash != second.config_hash
    assert first.factor_windows["open3m_v1"].spec_hash != second.factor_windows["open3m_v1"].spec_hash
