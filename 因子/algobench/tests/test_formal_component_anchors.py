"""完整订单链及主动成交簇的时间锚与标量字典语义保持一致。"""
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algobench import formal_scorers as scorers
from algobench.formal_exactness import frame_exactness_identity
from algobench.formal_scoring_workspace import ScoringWorkspace


def scalar_anchors(life, components, kind):
    anchors = {}
    for row in life.itertuples(index=False):
        timestamp = row.submit_ts
        if kind == "chain":
            if not pd.isna(getattr(row, "last_cancel_ts", pd.NaT)):
                timestamp = row.last_cancel_ts
            elif not pd.isna(getattr(row, "terminal_ts", pd.NaT)):
                timestamp = row.terminal_ts
        anchors[int(row.order_id)] = pd.Timestamp(timestamp)
    for row in components.itertuples(index=False):
        end = pd.Timestamp(getattr(row, kind + "_end_ts"))
        for order_id in row.order_ids:
            anchors[int(order_id)] = end
    return pd.Series(anchors, name=kind + "_end_ts").rename_axis("order_id")


def fixture(case):
    ids = np.array([2**54 + 1, 2**54 + 3, 11, 97, 113], dtype=np.int64)
    timestamps = pd.to_datetime(["2026-01-13 09:30:00.000000001", None,
        "2026-01-13 09:30:00.000000003", "2026-01-13 09:30:02", "2026-01-13 09:30:03"], format="mixed").as_unit("ns")
    life = pd.DataFrame(dict(order_id=ids, submit_ts=timestamps,
        terminal_ts=timestamps + pd.Timedelta(seconds=1),
        last_cancel_ts=pd.Series([pd.NaT, pd.NaT, timestamps[2], pd.NaT, timestamps[4]], dtype="datetime64[ns]"),
        unused_child_events=[[{"seq": 1}]] * 5))
    life.index = [3, 3, 8, 8, 9]
    components = pd.DataFrame(dict(order_ids=[(int(ids[0]), 11), (11, 97)],
        chain_end_ts=pd.Series([timestamps[4], pd.NaT], dtype="datetime64[ns]")))
    if case == "empty_components":
        components = components.iloc[:0]
    elif case == "empty_lifecycle":
        life, components = life.iloc[:0], components.iloc[:0]
    elif case == "unknown_member":
        components.at[1, "order_ids"] = (11, 811)
    elif case == "unbounded_member":
        components.at[1, "order_ids"] = (11, 2**80)
    elif case == "duplicate_order":
        life = pd.concat([life, life.iloc[:1].assign(submit_ts=timestamps[4])])
    elif case == "missing_optional":
        life = life.drop(columns=["last_cancel_ts", "terminal_ts"])
    elif case in ("us", "s"):
        for column in ("submit_ts", "last_cancel_ts", "terminal_ts"):
            life[column] = life[column].dt.as_unit(case)
        components["chain_end_ts"] = components.chain_end_ts.dt.as_unit(case)
    elif case == "timezone":
        for column in ("submit_ts", "last_cancel_ts", "terminal_ts"):
            life[column] = life[column].dt.tz_localize("Asia/Shanghai")
        components["chain_end_ts"] = components.chain_end_ts.dt.tz_localize("Asia/Shanghai")
    elif case == "string_ids":
        life["order_id"] = life.order_id.astype(str)
    elif case == "all_missing":
        for column in ("submit_ts", "last_cancel_ts", "terminal_ts"):
            life[column] = pd.Series(pd.NaT, index=life.index, dtype="datetime64[ns]")
        components["chain_end_ts"] = pd.NaT
    return life, components


@pytest.mark.parametrize("kind", ["chain", "cluster"])
@pytest.mark.parametrize("case", ["native", "empty_components", "empty_lifecycle", "unknown_member",
    "unbounded_member", "duplicate_order", "missing_optional", "us", "s", "timezone", "string_ids", "all_missing"])
def test_complete_component_anchors_match_scalar_dictionary(kind, case):
    life, components = fixture(case)
    if kind == "cluster":
        components = components.rename(columns={"chain_end_ts": "cluster_end_ts"})
    before = life.copy(deep=True)
    expected = scalar_anchors(life, components, kind)
    workspace = ScoringWorkspace()
    artifact = SimpleNamespace(**{kind + "s": components})
    with workspace.activate():
        actual = getattr(scorers, "_" + kind + "_horizon_anchors")(SimpleNamespace(lifecycle=life), artifact)
        again = getattr(scorers, "_" + kind + "_horizon_anchors")(SimpleNamespace(lifecycle=life), artifact)
    pd.testing.assert_series_equal(actual, expected, check_exact=True)
    assert frame_exactness_identity(actual.to_frame()) == frame_exactness_identity(expected.to_frame())
    assert actual is again
    pd.testing.assert_frame_equal(life, before, check_exact=True)


@pytest.mark.parametrize("kind", ["chain", "cluster"])
def test_native_anchor_projection_is_used_without_full_ledger_rows(monkeypatch, kind):
    life, components = fixture("native")
    components = components.rename(columns={"chain_end_ts": kind + "_end_ts"})
    expected = scalar_anchors(life, components, kind)
    assert scorers._component_anchor_array(life, components, kind) is not None
    def reject(*args, **kwargs):
        raise AssertionError("full ledger expansion")
    monkeypatch.setattr(scorers, "_lifecycle_rows", reject)
    actual = getattr(scorers, "_" + kind + "_horizon_anchors")(SimpleNamespace(lifecycle=life),
        SimpleNamespace(**{kind + "s": components}))
    pd.testing.assert_series_equal(actual, expected, check_exact=True)
