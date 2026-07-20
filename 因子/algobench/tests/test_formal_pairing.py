from __future__ import annotations

import pandas as pd
from pandas.testing import assert_frame_equal
import pytest

from algobench.formal_pairing import (
    PAIR_CANDIDATE_CANONICAL_COLUMNS,
    PAIR_CANDIDATE_COLUMNS,
    build_pair_candidates,
    match_candidate_edges,
    read_pair_candidates,
    write_pair_candidates,
)
from _formal_pairing_reference import REFERENCE_COLUMNS


DAY = "2024-01-02"


def _ts(value: str) -> pd.Timestamp:
    return pd.Timestamp(f"{DAY} {value}")


def _order(
    order_id: int,
    submit_seq: int,
    submit_time: str,
    *,
    side: str = "B",
    qty: int = 100,
    price: int = 100,
    trades: list[dict[str, object]] | None = None,
    cancels: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    trades = trades or []
    cancels = cancels or []
    return {
        "date": DAY,
        "code": "000001",
        "channel_no": 2014,
        "order_id": order_id,
        "submit_seq": submit_seq,
        "submit_ts": _ts(submit_time),
        "side": side,
        "ord_type": "L",
        "submit_price_tick": price,
        "submit_qty": qty,
        "trade_events": trades,
        "cancel_events": cancels,
    }


def _cancel(seq: int, wall_time: str, before: int, after: int) -> dict[str, object]:
    return {
        "seq": seq,
        "ts": _ts(wall_time),
        "qty": before - after,
        "remaining_before": before,
        "remaining_after": after,
    }


def _trade(seq: int, wall_time: str, qty: int) -> dict[str, object]:
    return {"seq": seq, "ts": _ts(wall_time), "qty": qty, "price_tick": 100}


def _prestate(cancel_seq: int, order_id: int, spread: int = 2) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "seq": cancel_seq,
                "event_leg": "cancel",
                "action_order_id": order_id,
                "spread_ticks_pre": spread,
            }
        ]
    )


def _segments(values: dict[int, str]) -> pd.DataFrame:
    return pd.DataFrame(
        [{"seq": seq, "segment_id": segment, "is_suspended": False} for seq, segment in values.items()]
    )


def test_cancel_first_and_replace_first_legality_uses_overlap_state():
    old_cancel = _cancel(100, "09:30:10.000", 60, 0)
    dead_cancel = _cancel(95, "09:30:09.500", 100, 0)
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, "09:30:01.000", qty=60, cancels=[old_cancel]),
            _order(2, 101, "09:30:10.100", qty=60),  # legal cancel_first
            _order(3, 90, "09:30:09.000", qty=60),  # live at old cancellation
            _order(4, 91, "09:30:09.100", qty=60, cancels=[dead_cancel]),  # dead, no fill
            _order(
                5,
                92,
                "09:30:09.200",
                qty=60,
                trades=[_trade(94, "09:30:09.400", 60)],
            ),  # filled during overlap remains a legal replacement
            _order(6, 102, "09:30:10.200", side="S", qty=60),
        ]
    )
    segments = _segments({10: "A", 90: "A", 91: "A", 92: "A", 100: "A", 101: "A", 102: "A"})

    result = build_pair_candidates(
        lifecycle,
        _prestate(100, 1),
        source_events=segments,
        max_wall_seconds=60.0,
        max_event_count=1_000,
    )

    by_replacement = result.set_index("replacement_order_id")
    assert set(by_replacement.index) == {2, 3, 5}
    assert by_replacement.loc[2, "sequence_mode"] == "cancel_first"
    assert by_replacement.loc[3, "sequence_mode"] == "replace_first"
    assert bool(by_replacement.loc[3, "replace_live_at_cancel"])
    assert bool(by_replacement.loc[5, "replace_traded_before_cancel"])
    assert by_replacement.loc[2, "abs_log_qty_ratio_cancelled"] == pytest.approx(0.0)
    assert by_replacement.loc[2, "cancel_spread_ticks_pre"] == pytest.approx(2.0)


def test_candidate_edges_never_cross_explicit_trading_segments_or_suspension():
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, "09:30:01.000", cancels=[_cancel(100, "09:30:10.000", 100, 0)]),
            _order(2, 101, "09:30:10.100"),
        ]
    )
    prestate = _prestate(100, 1)

    crossed = build_pair_candidates(
        lifecycle,
        prestate,
        source_events=_segments({10: "A", 100: "A", 101: "B"}),
    )
    assert crossed.empty

    suspended = _segments({10: "A", 100: "A", 101: "A"})
    suspended.loc[suspended["seq"].eq(100), "is_suspended"] = True
    assert build_pair_candidates(lifecycle, prestate, source_events=suspended).empty


def _scored_edges() -> pd.DataFrame:
    rows = [
        (1, 10, 101, 0.90, 0.20),
        (1, 10, 102, 0.80, 0.10),
        (2, 20, 101, 0.85, 0.30),
        (2, 20, 102, 0.10, 0.40),
    ]
    return pd.DataFrame(
        rows,
        columns=[
            "cancel_order_id",
            "cancel_seq",
            "replacement_order_id",
            "edge_score",
            "abs_delta_t_seconds",
        ],
    ).assign(replacement_submit_seq=lambda x: x["replacement_order_id"])


def test_matching_modes_are_deterministic_and_obey_their_uniqueness_contracts():
    edges = _scored_edges()
    local = match_candidate_edges(edges, mode="local_best")
    assert list(zip(local["cancel_order_id"], local["replacement_order_id"])) == [
        (1, 101),
        (2, 101),
    ]
    assert not local.duplicated(["cancel_order_id", "cancel_seq"]).any()

    mutual = match_candidate_edges(edges, mode="mutual_best")
    assert list(zip(mutual["cancel_order_id"], mutual["replacement_order_id"])) == [(1, 101)]

    global_match = match_candidate_edges(edges, mode="global1to1")
    assert set(zip(global_match["cancel_order_id"], global_match["replacement_order_id"])) == {
        (1, 102),
        (2, 101),
    }
    assert not global_match["replacement_order_id"].duplicated().any()


def test_component_table_parquet_round_trip_preserves_schema_and_values(tmp_path):
    lifecycle = pd.DataFrame(
        [
            _order(1, 10, "09:30:01.000", cancels=[_cancel(100, "09:30:10.000", 100, 0)]),
            _order(2, 101, "09:30:10.100"),
        ]
    )
    original = build_pair_candidates(lifecycle, _prestate(100, 1))
    path = tmp_path / "components.parquet"

    write_pair_candidates(original, path)
    restored = read_pair_candidates(path, view="legacy_v1")
    canonical = read_pair_candidates(path)

    assert tuple(restored.columns) == PAIR_CANDIDATE_COLUMNS
    assert PAIR_CANDIDATE_COLUMNS == REFERENCE_COLUMNS
    assert_frame_equal(restored, original, check_like=False)
    assert tuple(canonical.columns) == PAIR_CANDIDATE_CANONICAL_COLUMNS
    assert canonical.attrs["pair_candidate_schema_version"] == "pair_candidates_v1"
