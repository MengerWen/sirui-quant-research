from __future__ import annotations

import numpy as np
import pandas as pd

from algobench import v3_ratio_lines as v3
from algobench.event_prestate_accel import build_event_prestate_with_depth_accelerated
from algobench.event_windows import canonicalize_event_block, split_event_windows

DAY = "2026-04-01"
OPEN_NS = pd.Timestamp(f"{DAY} 09:30:00").value
T = len(v3.TIME_VARIANTS)
R = len(v3.REFERENCES)
ALPHA_03 = v3.ALPHAS.index((3, 10))
ALPHA_1 = v3.ALPHAS.index((1, 1))


def _reference(values_by_order, *, time_index=0, ref_index=0):
    count = len(values_by_order)
    reference = np.full((T, R, count), -1, dtype=np.int64)
    reference[time_index, ref_index] = values_by_order
    return reference


def _summarize(qty, reference, order_class=None, buy=None):
    qty = np.asarray(qty, dtype=np.int64)
    return v3.summarize_stock(
        qty=qty,
        buy=np.ones(len(qty), dtype=bool) if buy is None else np.asarray(buy),
        order_class=np.zeros(len(qty), dtype=np.int64) if order_class is None else np.asarray(order_class),
        reference=reference,
    )


def test_floor_line_hits_and_neighbours_use_exact_integer_targets() -> None:
    # 0.3 * 12,700 = 3,810 -> 3,800 after flooring to a lot.
    summary = _summarize([3800, 3700, 3900, 3810], _reference([12700, 12700, 12700, 12700]))
    hits = summary.hits[0, 0, ALPHA_03, 0]
    lot_other, high_resolution = v3.HIT_QTY_CLASSES.index("lot_other"), 0
    assert hits[lot_other, high_resolution].tolist() == [1, 1, 1]
    # The odd-lot order is outside the lot grid and never eligible.
    assert summary.eligible[0, 0, ALPHA_03, 0, lot_other, high_resolution] == 3
    assert summary.eligible[0, 0, ALPHA_03].sum() == 3


def test_round_quantities_are_kept_apart_from_other_lots() -> None:
    summary = _summarize([3000], _reference([10000]))
    round500 = v3.HIT_QTY_CLASSES.index("round500")
    assert summary.hits[0, 0, ALPHA_03, 0, round500, 0, 1] == 1
    assert summary.hits[0, 0, ALPHA_03, 0, 1 - round500].sum() == 0


def test_small_targets_and_unknown_or_empty_books_are_not_eligible() -> None:
    # alpha=0.3 on R=600 targets 100 shares, below the two-lot minimum.
    summary = _summarize([100, 200, 300], _reference([600, -1, 0]))
    assert summary.eligible[0, 0, ALPHA_03].sum() == 0
    assert summary.hits[0, 0, ALPHA_03].sum() == 0
    assert summary.unknown_reference[0, 0] == 1


def test_exact_depth_line_and_resolution_bins() -> None:
    summary = _summarize([1500, 25000], _reference([1500, 25000]))
    assert summary.hits[0, 0, ALPHA_1, 0, :, 2, 1].sum() == 1  # R in [100, 2000)
    assert summary.hits[0, 0, ALPHA_1, 0, :, 0, 1].sum() == 1  # R >= 10,000


def test_ratio_histogram_bins_and_hit_quantities() -> None:
    summary = _summarize([3000, 3800], _reference([10000, 12700]))
    ratio = summary.ratio_hist[0, 0, 0]
    k1000, lot100 = v3.HIST_QTY_CLASSES.index("k1000"), v3.HIST_QTY_CLASSES.index("lot100")
    assert ratio[k1000, 0, 600] == 1  # 3000 / 10000 = 0.3000
    assert ratio[lot100, 0, (3800 * v3.RATIO_BIN_SCALE) // 12700] == 1
    decoded = v3.decode_hit_qty_keys(summary.hit_qty_keys)
    rows = {
        (int(d), int(r), int(a), int(c), int(q)): int(n)
        for d, r, a, c, q, n in zip(decoded["detail"], decoded["reference"], decoded["alpha"],
                                    decoded["order_class"], decoded["qty"], summary.hit_qty_counts)
    }
    assert rows[(0, 0, ALPHA_03, 0, 3000)] == 1
    assert rows[(0, 0, ALPHA_03, 0, 3800)] == 1


def test_stock_rows_fold_classes_from_market_hits() -> None:
    reference = np.full((T, R, 3), 12700, dtype=np.int64)
    summary = _summarize([3800, 3800, 3800], reference, order_class=[0, 1, 2])
    aggressive = v3.STOCK_CLASSES.index("aggressive")
    passive = v3.STOCK_CLASSES.index("passive_at_own")
    assert summary.stock_hits[0, 0, ALPHA_03, aggressive, 1, 1] == 2
    assert summary.stock_hits[0, 0, ALPHA_03, passive, 1, 1] == 1
    assert summary.stock_eligible[1, 0, ALPHA_03, aggressive, 1] == 2


def test_causal_sources_for_live_lagged_and_grid_books() -> None:
    times = np.array([OPEN_NS - 1_000_000_000, OPEN_NS, OPEN_NS, OPEN_NS + 2_500_000_000,
                      OPEN_NS + 3_200_000_000], dtype=np.int64)
    seqs = np.array([1, 2, 3, 4, 5], dtype=np.int64)
    order_ts = np.array([OPEN_NS, OPEN_NS + 3_200_000_000], dtype=np.int64)
    order_seq = np.array([3, 5], dtype=np.int64)
    sources = v3.causal_sources(times, seqs, order_ts, order_seq, day_open_ns=OPEN_NS)
    names = list(v3.TIME_VARIANTS)
    assert sources[names.index("lag_0ms")].tolist() == [1, 3]
    # One second earlier, strictly before the target: the event stamped exactly at
    # 09:29:59.0 is not yet visible, and 09:30:02.2 reads the state after seq 3.
    assert sources[names.index("lag_1000ms")].tolist() == [-1, 2]
    # Phase-0 grid: the order at 09:30:03.2 reads the state before 09:30:03.0.
    assert sources[names.index("grid3s_phase_0ms")].tolist() == [0, 3]
    # Phase-2.5 grid: 09:30:00.0 falls back to 09:29:59.5; 09:30:03.2 reads before 09:30:02.5.
    assert sources[names.index("grid3s_phase_2500ms")].tolist() == [0, 2]


def test_reference_quantities_map_own_and_opposite_sides() -> None:
    values = np.array([
        [99, 300, 98, 101, 200, 102, 900, 700],
        [-1, -1, -1, -1, -1, -1, -1, -1],
    ], dtype=np.int64)
    sources = np.zeros((T, 3), dtype=np.int64)
    sources[:, 2] = 1
    reference = v3.reference_quantities(values, sources, np.array([True, False, True]))
    assert reference[0, :, 0].tolist() == [200, 300, 700, 900]
    assert reference[0, :, 1].tolist() == [300, 200, 900, 700]
    assert reference[0, :, 2].tolist() == [-1, -1, -1, -1]


def test_order_classes_against_live_quote() -> None:
    values = np.array([[99, 300, 98, 101, 200, 102, 900, 700], [-1, 0, -1, -1, 0, -1, 0, 0]], dtype=np.int64)
    live = np.array([0, 0, 0, 0, 0, 0, 0, 1, 0])
    buy = np.array([True, True, True, True, False, True, True, True, False])
    ord_type = np.array(["L", "L", "L", "L", "L", "M", "U", "L", "L"], dtype=object)
    price = np.array([101, 103, 99, 100, 101, 0, 0, 100, 99], dtype=np.int64)
    classes = v3.order_classes(values, live, buy=buy, ord_type=ord_type, price_tick=price)
    assert classes.tolist() == [0, 1, 2, 3, 2, 1, 2, 4, 0]


def _event(seq, time, etype, **values):
    row = {"channel_no": 1, "seq": seq, "ts": pd.Timestamp(f"{DAY} {time}"), "etype": etype,
           "code": "000001", "side": "", "price_tick": 0, "qty": 0, "order_id": 0,
           "bid_id": 0, "ask_id": 0, "ord_type": ""}
    row.update(values)
    return row


def test_replayed_book_feeds_live_and_lagged_references() -> None:
    events = pd.DataFrame([
        _event(1, "09:29:58.000", "order", order_id=1, side="S", price_tick=101, qty=12700, ord_type="L"),
        _event(2, "09:29:58.100", "order", order_id=2, side="B", price_tick=99, qty=5000, ord_type="L"),
        _event(3, "09:30:01.000", "order", order_id=3, side="S", price_tick=101, qty=3000, ord_type="L"),
        # Buy 30% of the live ask (15,700 -> 4,700) at the ask.
        _event(4, "09:30:01.500", "order", order_id=4, side="B", price_tick=101, qty=4700, ord_type="L"),
        _event(5, "09:30:01.500", "trade", bid_id=4, ask_id=1, price_tick=101, qty=4700),
    ])
    windows = split_event_windows(canonicalize_event_block(events))
    _, checkpoints = build_event_prestate_with_depth_accelerated(
        windows, top_n=5, event_prestate_columns=(), emitted_event_legs=(),
        include_future=False, checkpoint_top_n=5,
    )
    order_ts = np.array([pd.Timestamp(f"{DAY} 09:30:01.500").value], dtype=np.int64)
    sources = v3.causal_sources(checkpoints.ts_ns, checkpoints.seq, order_ts, np.array([4]),
                                day_open_ns=OPEN_NS)
    reference = v3.reference_quantities(checkpoints.values, sources, np.array([True]))
    names = list(v3.TIME_VARIANTS)
    assert reference[names.index("lag_0ms"), 0, 0] == 15700
    assert reference[names.index("lag_1000ms"), 0, 0] == 12700
    classes = v3.order_classes(checkpoints.values, sources[0], buy=np.array([True]),
                               ord_type=np.array(["L"], dtype=object), price_tick=np.array([101]))
    summary = v3.summarize_stock(qty=np.array([4700]), buy=np.array([True]), order_class=classes,
                                 reference=reference)
    assert summary.hits[names.index("lag_0ms"), 0, ALPHA_03, 0, 1, 0, 1] == 1
    # Against the one-second-old ask (12,700 -> 3,800) the same order is not on the line.
    assert summary.hits[names.index("lag_1000ms"), 0, ALPHA_03].sum() == 0
