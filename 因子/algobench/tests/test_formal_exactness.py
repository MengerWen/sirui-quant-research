from __future__ import annotations

import pandas as pd
import json
import numpy as np

from algobench.formal_exactness import (
    frame_exactness_identity,
    identities_sha256,
)


def test_frame_exactness_identity_is_stable_and_detects_value_null_changes():
    first = pd.DataFrame(
        {
            "order_id": pd.Series([1, 2], dtype="int64"),
            "score": [1.0, float("nan")],
            "evidence": [
                {"seq": 3, "ids": [7, 8]},
                {"seq": 4, "ids": []},
            ],
        }
    )
    same = first.copy(deep=True)
    changed = first.copy(deep=True)
    changed.at[0, "score"] = 1.0000000000000002
    filled = first.copy(deep=True)
    filled.at[1, "score"] = 0.0

    identity = frame_exactness_identity(first)
    assert identity == frame_exactness_identity(same)
    assert (
        identity["values_sha256"]
        != frame_exactness_identity(changed)["values_sha256"]
    )
    assert (
        identity["null_mask_sha256"]
        != frame_exactness_identity(filled)["null_mask_sha256"]
    )
    assert identities_sha256({"frame": identity}) == identities_sha256(
        {"frame": frame_exactness_identity(same)}
    )


def test_repeated_string_encoding_preserves_v1_identity(monkeypatch):
    from algobench import formal_exactness as exactness
    values = ["B", "S", "", "中文", '"\\\n', None, pd.NA,
        np.str_("B"), {"ids": [1, 2], "side": "B"}, ("B", 1)] * 30
    frame = pd.DataFrame({"objects": values,
        "strings": pd.Series(["B", "S", pd.NA] * 100, dtype="string")})
    actual = exactness.frame_exactness_identity(frame)
    monkeypatch.setattr(exactness, "_canonical_cell", lambda value: json.dumps(
        exactness._canonical_value(value), ensure_ascii=False, sort_keys=True,
        separators=(",", ":")))
    assert actual == exactness.frame_exactness_identity(frame)
    assert exactness._canonical_string.cache_info().currsize <= 1024
