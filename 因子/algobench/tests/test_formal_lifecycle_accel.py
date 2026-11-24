import numpy as np
import pandas as pd
import pytest

from algobench.event_prestate import build_event_prestate
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_lifecycle import build_formal_lifecycle, _formal_lifecycle_events
from algobench.formal_lifecycle_accel import _ordered_submit_index, clean_lifecycle, njit, prepare_lifecycle_kernel
from algobench.formal_exactness import frame_exactness_identity
from test_formal_lifecycle import _event, _synthetic_windows

pytestmark = pytest.mark.skipif(njit is None, reason="Numba lifecycle acceleration is not installed")


def clean_events(seed, count=80):
    rng = np.random.default_rng(seed)
    rows = [_event(1, "09:29:59.000", "order", order_id=1, qty=10**12, price_tick=99, side="B", ord_type="L"),
        _event(2, "09:29:59.001", "order", order_id=2, qty=10**12, price_tick=101, side="S", ord_type="L")]
    sequence = 2
    def append(kind, **kwargs):
        nonlocal sequence
        sequence += 1
        rows.append(_event(sequence, "09:30:00.000", kind, **kwargs))
        rows[-1]["ts"] += pd.Timedelta(milliseconds=len(rows))
    for index in range(count):
        order = 1000 + index
        side = ("B", "S")[index % 2]
        typ = ("L", "M", "U")[index % 3]
        quantity = int(rng.integers(10, 20000))
        append("order", order_id=order, qty=quantity, price_tick=100 if typ == 'L' else 0,
               side=side, ord_type=typ)
        remaining = quantity
        if typ != 'U':
            amount = quantity if typ == 'M' else max(1, quantity // 5)
            if typ == 'L':
                counter = 100000 + index
                opposite = 'S' if side == 'B' else 'B'
                append('order', order_id=counter, qty=amount, price_tick=100, side=opposite, ord_type='L')
                bid, ask = (order, counter) if side == 'B' else (counter, order)
                price = 100
            else:
                bid, ask = (order, 2) if side == 'B' else (1, order)
                price = 101 if side == 'B' else 99
            vendor = ("B", "S", "N", None, " b ", b"s", np.nan)[index % 7]
            append('trade', bid_id=bid, ask_id=ask, qty=amount, price_tick=price,
                   vendor_aggressor_side_raw=vendor)
            remaining -= amount
        if remaining:
            first = max(1, remaining // 2)
            append('cancel', order_id=order, qty=first, vendor_cancel_side_raw=side)
            if remaining > first:
                append('cancel', order_id=order, qty=remaining - first, vendor_cancel_side_raw=side)
    rows.append(_event(sequence + 10, "10:30:00.000", "cancel", order_id=1000, qty=999999999))
    return pd.DataFrame(rows)


def resting_orders(frame):
    result = frame.loc[frame.etype.eq('order')].copy()
    result['ord_type'] = 'L'
    result['price_tick'] = np.where(result.side.eq('B'), 99, 101)
    return result


def test_ordered_submit_index_matches_both_keys_and_falls_back_for_repeated_sequences():
    submitted = pd.DataFrame(dict(seq=np.array([2, 4, 8], dtype=np.int64),
        action_order_id=np.array([9, 11, 13], dtype=np.int64)))
    sequence = np.array([1, 2, 4, 8, 9], dtype=np.int64)
    orders = np.array([9, 9, 99, 13, 13], dtype=np.int64)
    np.testing.assert_array_equal(_ordered_submit_index(submitted, sequence, orders), [-1, 0, -1, 2, -1])
    np.testing.assert_array_equal(_ordered_submit_index(submitted.iloc[:0], sequence, orders), -1)
    assert _ordered_submit_index(submitted.iloc[[0, 0, 2]], sequence, orders) is None


@pytest.mark.parametrize("seed", range(8))
def test_clean_native_ledger_matches_complete_scalar_ledger_and_all_child_identities(seed):
    prepare_lifecycle_kernel()
    frame = clean_events(seed)
    windows = split_event_windows(canonicalize_event_block(frame.sample(frac=1, random_state=seed)))
    prestate = build_event_prestate(windows)
    before = frame_exactness_identity(prestate)
    actual = clean_lifecycle(_formal_lifecycle_events(windows), prestate, windows.window_spec)
    assert actual is not None, "the complete clean-ledger path must be exercised"
    expected = build_formal_lifecycle(windows, event_prestate=prestate, accelerated=False)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert actual.attrs == expected.attrs
    assert frame_exactness_identity(actual) == frame_exactness_identity(expected)
    assert frame_exactness_identity(prestate) == before
    pd.testing.assert_frame_equal(build_formal_lifecycle(windows, event_prestate=prestate), expected, check_exact=True)


@pytest.mark.parametrize("materialize_children", [False, True])
def test_lifecycle_keeps_the_exact_ledger_with_an_ordered_submit_axis(monkeypatch, materialize_children):
    from algobench import formal_lifecycle_accel
    windows = split_event_windows(canonicalize_event_block(clean_events(47)))
    events = _formal_lifecycle_events(windows)
    prestate = build_event_prestate(windows)
    submitted = prestate.loc[prestate.event_leg.eq('order')]
    births = events.loc[events.etype.eq('order')]
    assert _ordered_submit_index(submitted, births.seq.to_numpy(), births.order_id.to_numpy()) is not None
    actual = clean_lifecycle(events, prestate, windows.window_spec,
                             materialize_children=materialize_children)
    monkeypatch.setattr(formal_lifecycle_accel, '_ordered_submit_index', lambda *args: None)
    reference = clean_lifecycle(events, prestate, windows.window_spec,
                                materialize_children=materialize_children)
    pd.testing.assert_frame_equal(actual, reference, check_exact=True)
    assert actual.attrs == reference.attrs


@pytest.mark.parametrize("seed", [7, 47])
def test_clean_replay_reuses_exact_pair_children(seed):
    from dataclasses import fields, replace
    from algobench.formal_engine import _prepare_direct_pair_inputs
    from algobench.formal_lifecycle_accel import capture_replayed_pair_children
    from algobench.formal_pairing import _prepare_order_columns, _flatten_cancel_columns, _build_child_event_csr

    windows = split_event_windows(canonicalize_event_block(clean_events(seed)))
    prestate = build_event_prestate(windows)
    with capture_replayed_pair_children() as children:
        lifecycle = clean_lifecycle(_formal_lifecycle_events(windows), prestate, windows.window_spec)
    assert len(children) == 1
    orders = _prepare_order_columns(lifecycle)
    prepared = children[0].bind(orders)
    assert prepared is not None
    assert children[0].bind(replace(orders, submit_seq=orders.submit_seq + 1)) is None
    assert children[0].bind(replace(orders, submit_qty=orders.submit_qty + 1)) is None
    for actual, expected in ((prepared.cancels, _flatten_cancel_columns(orders)),
                             (prepared.child_csr, _build_child_event_csr(orders))):
        for column in fields(actual):
            left, right = getattr(actual, column.name), getattr(expected, column.name)
            assert left.dtype == right.dtype
            np.testing.assert_array_equal(left.view(np.uint8), right.view(np.uint8))

    with capture_replayed_pair_children() as compact:
        clean_lifecycle(_formal_lifecycle_events(windows), prestate, windows.window_spec,
                        materialize_children=False)
    _, baseline = _prepare_direct_pair_inputs(windows, prestate, materialize_lifecycle=False)
    _, reused = _prepare_direct_pair_inputs(windows, prestate, materialize_lifecycle=False,
                                           replayed_children=compact[0])
    assert reused.child_csr is compact[0].child_csr
    for actual, expected in ((reused.cancels, baseline.cancels), (reused.child_csr, baseline.child_csr)):
        for column in fields(actual):
            left, right = getattr(actual, column.name), getattr(expected, column.name)
            assert left.dtype == right.dtype
            np.testing.assert_array_equal(left.view(np.uint8), right.view(np.uint8))


@pytest.mark.parametrize("failure", ["missing_ref", "over_reduction", "negative_qty", "vendor_mismatch", "duplicate_order", "large_integer"])
def test_unproven_ledger_uses_scalar_replay_with_exact_anomalies(failure):
    frame = clean_events(7, 12)
    prestate = build_event_prestate(split_event_windows(frame))
    trade = frame.index[frame.etype.eq("trade")][0]
    cancel = frame.index[frame.etype.eq("cancel")][0]
    order = frame.index[frame.order_id.eq(1000) & frame.etype.eq("order")][0]
    if failure == "missing_ref":
        frame.at[trade, "ask_id"] = 9999999
    elif failure == "over_reduction":
        frame.at[cancel, "qty"] = 10**10
    elif failure == "negative_qty":
        frame.at[trade, "qty"] = -1
    elif failure == "vendor_mismatch":
        frame.at[cancel, "vendor_cancel_side_raw"] = "B"
        frame.loc[frame.order_id.eq(frame.at[cancel, "order_id"]) & frame.etype.eq("order"), "side"] = "S"
    elif failure == "duplicate_order":
        frame.at[order, "order_id"] = 1
    else:
        frame.at[order, "qty"] = 2**53 + 3
    windows = split_event_windows(frame)
    assert clean_lifecycle(_formal_lifecycle_events(windows), prestate, windows.window_spec) is None
    expected = build_formal_lifecycle(windows, event_prestate=prestate, accelerated=False)
    actual = build_formal_lifecycle(windows, event_prestate=prestate)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert actual.attrs == expected.attrs


def test_explicit_prestate_overrides_and_anomalous_reference_case_remain_exact():
    frame = clean_events(17, 12)
    prestate = build_event_prestate(split_event_windows(frame))
    trade = frame.index[frame.etype.eq('trade')][0]
    frame.at[trade, 'ask_id'] = 9999999
    windows = split_event_windows(frame)
    overrides = {3: {"best_bid_tick": 95, "best_ask_tick": 96}}
    expected = build_formal_lifecycle(windows, event_prestate=prestate, pre_state_by_submit_seq=overrides, accelerated=False)
    actual = build_formal_lifecycle(windows, event_prestate=prestate, pre_state_by_submit_seq=overrides)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert actual.attrs == expected.attrs


@pytest.mark.parametrize("mutation", ["only_orders", "missing_prestate", "unavailable_book", "unknown_side", "nanoseconds"])
def test_native_ledger_preserves_sparse_metadata_and_empty_child_columns(mutation):
    frame = clean_events(31, 5)
    if mutation == "only_orders":
        frame = resting_orders(frame)
    if mutation == "nanoseconds":
        frame["ts"] = frame.ts.astype("datetime64[ns]") + pd.Timedelta(nanoseconds=37)
    windows = split_event_windows(canonicalize_event_block(frame))
    prestate = build_event_prestate(windows)
    if mutation == "missing_prestate":
        prestate = prestate.iloc[:0]
    if mutation == "unavailable_book":
        for name in ("best_bid_tick_pre", "best_ask_tick_pre", "amount_reference_price_tick_pre"):
            prestate[name] = pd.array([pd.NA] * len(prestate), dtype="Int64")
    if mutation == "unknown_side":
        windows.canonical_block.frame.loc[windows.canonical_block.frame.order_id.eq(1001), "side"] = ""
    actual = clean_lifecycle(_formal_lifecycle_events(windows), prestate, windows.window_spec)
    assert actual is not None
    expected = build_formal_lifecycle(windows, event_prestate=prestate, accelerated=False)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert actual.attrs == expected.attrs
    assert frame_exactness_identity(actual) == frame_exactness_identity(expected)


def test_optional_compiler_uses_the_scalar_ledger(monkeypatch):
    import algobench.formal_lifecycle_accel as native
    windows = split_event_windows(clean_events(12, 8))
    prestate = build_event_prestate(windows)
    expected = build_formal_lifecycle(windows, event_prestate=prestate, accelerated=False)
    monkeypatch.setattr(native, "njit", None)
    actual = build_formal_lifecycle(windows, event_prestate=prestate)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
