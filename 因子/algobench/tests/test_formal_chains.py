from __future__ import annotations

import math

import pandas as pd
import pytest

import algobench.formal_chains as formal_chains
from algobench.formal_chains import (
    AGGRESSIVE_CLUSTER_SCHEMA_VERSION,
    CHAIN_SCHEMA_VERSION,
    build_aggressive_clusters,
    build_order_chains,
)


DAY = "2024-01-02"


def _ts(value: str) -> pd.Timestamp:
    return pd.Timestamp(f"{DAY} {value}")


def _life(
    order_id: int,
    submit_seq: int,
    submit_time: str,
    *,
    price: int,
    qty: int = 100,
    traded_qty: int = 0,
    terminal_time: str | None = None,
    trade_events: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    return {
        "date": DAY,
        "code": "000001",
        "channel_no": 2014,
        "order_id": order_id,
        "submit_seq": submit_seq,
        "submit_ts": _ts(submit_time),
        "side": "B",
        "ord_type": "L",
        "submit_price_tick": price,
        "submit_qty": qty,
        "trade_events": trade_events or [],
        "cancel_events": [],
        "traded_qty": traded_qty,
        "cancelled_qty": 0,
        "live_qty": max(qty - traded_qty, 0),
        "fill_ratio": traded_qty / qty,
        "cancel_ratio": 0.0,
        "last_cancel_ts": pd.NaT,
        "last_cancel_seq": pd.NA,
        "terminal_ts": _ts(terminal_time or submit_time),
        "terminal_seq": submit_seq,
        "end_state": "filled" if traded_qty == qty else "live_at_1030",
    }


def _scored_edge(
    old: int,
    cancel_seq: int,
    replacement: int,
    replacement_seq: int,
    *,
    score: float,
    quantity_similarity: float,
    old_price: int,
    new_price: int,
) -> dict[str, object]:
    change = new_price - old_price
    return {
        "cancel_order_id": old,
        "cancel_seq": cancel_seq,
        "cancel_ts": _ts("09:30:10" if old == 1 else "09:30:20"),
        "replacement_order_id": replacement,
        "replacement_submit_seq": replacement_seq,
        "replacement_submit_ts": _ts("09:30:10" if replacement == 2 else "09:30:20"),
        "side": "B",
        "sequence_mode": "cancel_first",
        "abs_delta_t_seconds": 0.0,
        "abs_delta_event_count": 0.0,
        "cancel_event_qty": 100.0,
        "replacement_submit_qty": 100.0,
        "abs_log_qty_ratio_cancelled": -math.log(quantity_similarity),
        "old_price_tick": float(old_price),
        "new_price_tick": float(new_price),
        "price_change_ticks": float(change),
        "directed_price_change_ticks": float(change),
        "edge_score": score,
        "time_similarity": 1.0,
        "quantity_similarity": quantity_similarity,
        "price_similarity": math.exp(-abs(change)),
    }


def _order_prestate(prices: list[int]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "event_leg": "order",
                "action_order_id": index,
                "seq": index * 10,
                "best_bid_tick_pre": price - 1,
                "best_ask_tick_pre": price + 1,
                "opponent_depth_topn_pre": 100.0,
                "recent_trade_qty_pre": 0.0,
            }
            for index, price in enumerate(prices, start=1)
        ]
    )


@pytest.mark.parametrize("duplicate_index", [False, True])
def test_chain_ledger_keeps_complete_components_with_unreferenced_orders(duplicate_index):
    lifecycle = pd.DataFrame([_life(2**54+offset, offset, "09:30:00", price=100+offset)
                              for offset in range(1, 9)])
    if duplicate_index:
        lifecycle.index = [0] * len(lifecycle)
    edges = pd.DataFrame([_scored_edge(2**54+2, 10, 2**54+6, 20,
        score=.9, quantity_similarity=.95, old_price=102, new_price=106)])
    edges.attrs["formal_matching_mode"] = "match_local_best"
    prestate = _order_prestate(list(range(101, 109)))
    prestate["action_order_id"] += 2**54
    expected = build_order_chains(lifecycle.iloc[[1, 5]], prestate, edges, matching="match_local_best")
    actual = build_order_chains(lifecycle, prestate, edges, matching="match_local_best")
    pd.testing.assert_frame_equal(actual.edges, expected.edges, check_exact=True)
    pd.testing.assert_frame_equal(actual.chains, expected.chains, check_exact=True)
    broken = lifecycle.copy()
    broken["order_id"] = broken["order_id"].astype(object)
    broken.iloc[0, broken.columns.get_loc("order_id")] = "bad-unused-identity"
    with pytest.raises(ValueError):
        build_order_chains(broken, prestate, edges, matching="match_local_best")


def test_chain_v1_connected_component_statistics_have_known_answers():
    lifecycle = pd.DataFrame(
        [
            _life(1, 10, "09:30:00", price=100, terminal_time="09:30:10"),
            _life(2, 20, "09:30:10", price=101, terminal_time="09:30:20"),
            _life(
                3,
                30,
                "09:30:20",
                price=102,
                traded_qty=100,
                terminal_time="09:30:21",
            ),
            _life(4, 40, "09:31:00", price=99),
        ]
    )
    edges = pd.DataFrame(
        [
            _scored_edge(
                1, 19, 2, 20, score=0.9, quantity_similarity=0.95,
                old_price=100, new_price=101,
            ),
            _scored_edge(
                2, 29, 3, 30, score=0.7, quantity_similarity=0.8,
                old_price=101, new_price=102,
            ),
        ]
    )

    artifact = build_order_chains(
        lifecycle,
        _order_prestate([100, 101, 102, 99]),
        edges,
        matching="match_local_best",
    )

    assert artifact.schema_version == CHAIN_SCHEMA_VERSION == "chain_v1"
    assert len(artifact.chains) == 1
    chain = artifact.chains.iloc[0]
    assert chain["order_ids"] == (1, 2, 3)
    assert chain["tail_order_ids"] == (3,)
    assert chain["node_count"] == 3
    assert chain["edge_count"] == 2
    assert chain["edge_quality_mean"] == pytest.approx(0.8)
    assert chain["edge_quality_q20"] == pytest.approx(0.74)
    assert chain["edge_quality_geomean"] == pytest.approx(math.sqrt(0.9 * 0.7))
    assert chain["quantity_conservation"] == pytest.approx(math.sqrt(0.95 * 0.8))
    assert chain["directed_price_change_total"] == 2.0
    assert chain["price_direction_consistency"] == 1.0
    assert chain["bbo_follow_similarity"] == pytest.approx(1.0)
    assert chain["target_qty"] == 100.0
    assert chain["completion_ratio"] == 1.0
    assert chain["chain_end_ts"] == _ts("09:30:21")
    assert artifact.edges["chain_id"].nunique() == 1


def test_chain_ids_follow_first_submit_sequence_and_order_id():
    base = 2**54
    lifecycle = pd.DataFrame(
        [_life(base + offset, 10 if offset in {1, 3} else 20, "09:30:00", price=100)
         for offset in (4, 2, 3, 1)]
    )
    edges = pd.DataFrame(
        [_scored_edge(base + old, 19, base + new, 20, score=.9,
                      quantity_similarity=1.0, old_price=100, new_price=100)
         for old, new in ((3, 4), (2, 1), (1, 2), (2, 1))]
    )
    edges.attrs["formal_matching_mode"] = "match_local_best"
    result = build_order_chains(lifecycle, pd.DataFrame(), edges,
                                matching="match_local_best", order_prestate_by_id={})

    assert result.edges["chain_id"].tolist() == ["chain_000002"] + ["chain_000001"] * 3
    assert result.chains["order_ids"].tolist() == [(base + 1, base + 2), (base + 3, base + 4)]
    assert result.chains["root_order_ids"].tolist() == [(base + 1,), (base + 3,)]
    assert result.chains["tail_order_ids"].tolist() == [(base + 2,), (base + 4,)]


def test_chain_edges_are_partitioned_once_not_rescanned_per_component(monkeypatch):
    lifecycle_rows = []
    edge_rows = []
    prices = []
    for number in range(1, 41):
        old = number * 2 - 1
        new = number * 2
        lifecycle_rows.extend(
            [
                _life(old, old * 10, "09:30:00", price=100),
                _life(new, new * 10, "09:30:01", price=100),
            ]
        )
        prices.extend([100, 100])
        edge_rows.append(
            _scored_edge(
                old,
                old * 10 + 1,
                new,
                new * 10,
                score=0.9,
                quantity_similarity=1.0,
                old_price=100,
                new_price=100,
            )
        )

    calls = 0
    original = formal_chains._group_edges_by_chain

    def counted(frame):
        nonlocal calls
        calls += 1
        return original(frame)

    monkeypatch.setattr(formal_chains, "_group_edges_by_chain", counted)
    artifact = build_order_chains(
        pd.DataFrame(lifecycle_rows),
        _order_prestate(prices),
        pd.DataFrame(edge_rows),
        matching="match_local_best",
    )

    assert len(artifact.chains) == 40
    assert calls == 1


def _aggressive_trade(
    order_id: int,
    seq: int,
    time: str,
    *,
    formal_order_id: int | None = None,
    vendor_side: str = "B",
) -> dict[str, object]:
    resolved = order_id if formal_order_id is None else formal_order_id
    return {
        "seq": seq,
        "ts": _ts(time),
        "qty": 100,
        "price_tick": 101,
        "formal_aggressor_determined": True,
        "formal_aggressor_order_id": resolved,
        "formal_aggressor_side": "B",
        "vendor_aggressor_side_raw": vendor_side,
    }


def test_aggressive_cluster_uses_formal_aggressor_not_vendor_side():
    lifecycle = pd.DataFrame(
        [
            _life(
                1, 10, "09:30:00", price=101, traded_qty=100,
                terminal_time="09:30:00.010",
                trade_events=[_aggressive_trade(1, 11, "09:30:00.010")],
            ),
            _life(
                2, 20, "09:30:01", price=101, traded_qty=100,
                terminal_time="09:30:01.010",
                trade_events=[
                    _aggressive_trade(2, 21, "09:30:01.010", vendor_side="S")
                ],
            ),
            _life(
                3, 30, "09:30:02", price=101, traded_qty=100,
                terminal_time="09:30:02.010",
                trade_events=[
                    _aggressive_trade(3, 31, "09:30:02.010", formal_order_id=999)
                ],
            ),
        ]
    )
    prestate = _order_prestate([101, 101, 101])

    artifact = build_aggressive_clusters(
        lifecycle,
        prestate,
        theta_wall_seconds=1.0,
        theta_events=20.0,
        theta_qty=1.0,
        p=1.0,
        c_depth_consumption=1.0,
        c_state_response_ratio=1.0,
    )

    assert artifact.schema_version == AGGRESSIVE_CLUSTER_SCHEMA_VERSION
    assert artifact.nodes["order_id"].tolist() == [1, 2]
    assert artifact.clusters.iloc[0]["order_ids"] == (1, 2)
    assert artifact.clusters.iloc[0]["node_count"] == 2
