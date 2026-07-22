from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest
import yaml

from algobench.event_windows import split_event_windows
from algobench.formal_evaluation_specs import load_formal_evaluation_specs


def _events() -> pd.DataFrame:
    timestamps = pd.to_datetime(
        [
            "2026-04-01 09:29:59.999",
            "2026-04-01 09:30:00.000",
            "2026-04-01 09:32:59.999",
            "2026-04-01 09:33:00.000",
            "2026-04-01 10:29:59.999",
            "2026-04-01 10:30:00.000",
        ]
    )
    return pd.DataFrame(
        {
            "seq": range(1, 7),
            "ts": timestamps,
            "etype": ["order", "trade", "cancel", "order", "trade", "cancel"],
            "channel_no": [2014] * 6,
            "code": ["000001"] * 6,
            "side": ["B"] * 6,
            "price_tick": [100] * 6,
            "qty": [10] * 6,
            "order_id": range(1, 7),
            "bid_id": [0] * 6,
            "ask_id": [0] * 6,
            "ord_type": ["L"] * 6,
        }
    )


def test_both_factor_windows_are_left_closed_and_right_open() -> None:
    specs = load_formal_evaluation_specs()

    open3m = split_event_windows(
        _events(), window_spec=specs.factor_windows["open3m_v1"]
    )
    open1h = split_event_windows(
        _events(), window_spec=specs.factor_windows["open1h_v1"]
    )

    assert open3m.evidence_events["seq"].tolist() == [2, 3]
    assert open3m.future_forbidden["seq"].tolist() == [4, 5, 6]
    assert open1h.evidence_events["seq"].tolist() == [2, 3, 4, 5]
    assert open1h.future_forbidden["seq"].tolist() == [6]


def test_evaluation_binding_rejects_cross_window_label(tmp_path: Path) -> None:
    source = load_formal_evaluation_specs().source_path
    document = yaml.safe_load(source.read_text(encoding="utf-8"))
    document["evaluations"][0]["label_family_id"] = (
        "intraday_vwap_0944_0945_from_0933_v1"
    )
    path = tmp_path / "cross-window.yaml"
    path.write_text(yaml.safe_dump(document, allow_unicode=True), encoding="utf-8")

    with pytest.raises(ValueError, match="factor window does not match label family"):
        load_formal_evaluation_specs(path)
