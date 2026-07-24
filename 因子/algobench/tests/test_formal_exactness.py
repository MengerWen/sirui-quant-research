from __future__ import annotations

import pandas as pd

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
