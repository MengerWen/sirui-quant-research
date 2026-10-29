import numpy as np
import pandas as pd
import pytest

from algobench.event_prestate import build_event_prestate
from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_exactness import _canonical_cell, frame_exactness_identity, frame_exactness_identities
from algobench.formal_lifecycle import _formal_lifecycle_events, build_formal_lifecycle
from algobench.formal_lifecycle_accel import clean_lifecycle
from algobench import formal_lifecycle_identity as native
from test_formal_lifecycle_accel import clean_events, resting_orders


@pytest.mark.parametrize("seed", range(8))
@pytest.mark.parametrize("variant", ["complete", "only_orders", "missing_book", "vendor", "nanoseconds", "large_ids"])
def test_owned_child_hashes_match_every_canonical_cell_and_full_ledger(seed, variant):
    frame = clean_events(seed, 120)
    frame["price_tick"] *= 100
    if variant == "only_orders":
        frame = resting_orders(frame)
        frame['price_tick'] *= 100
    if variant == "vendor":
        trade = np.flatnonzero(frame.etype.eq("trade"))
        for number, pos in enumerate(trade):
            frame.at[frame.index[pos], "vendor_aggressor_side_raw"] = [None, "B", "S", "N", "买\n\\\"", "é", "", " nan "][number % 8]
        frame.loc[frame.etype.eq("cancel"), "vendor_cancel_side_raw"] = " 未知\\\" "
    if variant == "nanoseconds":
        frame["ts"] = frame.ts.astype("datetime64[ns]") + pd.Timedelta(nanoseconds=37)
    if variant == "large_ids":
        for name in ("order_id", "bid_id", "ask_id"):
            frame.loc[frame[name] > 0, name] += 2**54 + 17
    windows = split_event_windows(canonicalize_event_block(frame))
    prestate = build_event_prestate(windows)
    if variant == "missing_book":
        for name in ("best_bid_tick_pre", "best_ask_tick_pre", "amount_reference_price_tick_pre"):
            prestate[name] = pd.array([pd.NA] * len(prestate), dtype="Int64")
    hashes = {}
    actual = clean_lifecycle(_formal_lifecycle_events(windows), prestate, windows.window_spec, _column_hashes=hashes)
    assert actual is not None
    assert set(hashes) == {"trade_events", "cancel_events", "date", "code", "anomaly_reasons"}
    expected = build_formal_lifecycle(windows, event_prestate=prestate, accelerated=False)
    pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    assert actual.attrs == expected.attrs
    for name, values in hashes.items():
        reference = pd.util.hash_array(expected[name].map(_canonical_cell).to_numpy())
        np.testing.assert_array_equal(values, reference)
        assert not values.flags.writeable
    observed = frame_exactness_identities(actual, {"full": tuple(actual.columns)}, _column_hashes=hashes)["full"]
    assert observed == frame_exactness_identity(expected)


def test_child_encoder_preserves_extreme_numbers_types_utf8_and_empty_lists():
    assert native.prepare_lifecycle_identity_kernel()
    fields = ("flag", "integer", "optional", "text", "time")
    texts = [None, "", "买\n\\\"é", "N"]
    data = np.array([[1, -(2**63), 0, 0, -(2**63)],
        [0, 2**63 - 1, 2**54 + 19, 1, 1789181217000000037],
        [1, 0, 17, 2, -123456789], [0, -1, 29, 3, 0]], dtype=np.int64)
    offsets = np.array([0, 0, 1, 3, 3, 4], dtype=np.int64)
    rows = [dict(flag=bool(row[0]), integer=int(row[1]), optional=int(row[2]) if row[2] else None,
        text=texts[row[3]], time=pd.Timestamp(int(row[4]))) for row in data]
    expected = pd.util.hash_array(np.array([_canonical_cell(rows[a:b]) for a, b in zip(offsets[:-1], offsets[1:])], dtype=object))
    actual = native._column_hashes(data, offsets, fields, (2, 0, 4, 3, 1),
        [_canonical_cell(value).encode("utf-8") for value in texts])
    np.testing.assert_array_equal(actual, expected)


def test_bounded_encoder_preserves_generic_identity_when_cell_exceeds_buffer(monkeypatch):
    windows = split_event_windows(canonicalize_event_block(clean_events(981, 35)))
    prestate = build_event_prestate(windows)
    reference = build_formal_lifecycle(windows, event_prestate=prestate, accelerated=False)
    monkeypatch.setattr(native, "_MAX_CELL_BUFFER_BYTES", 1)
    hashes = {}
    actual = build_formal_lifecycle(windows, event_prestate=prestate, _column_hashes=hashes)
    assert set(hashes) == {"date", "code", "anomaly_reasons"}
    pd.testing.assert_frame_equal(actual, reference, check_exact=True)
    assert frame_exactness_identities(actual, {"full": tuple(actual.columns)}, _column_hashes=hashes)["full"] == frame_exactness_identity(reference)


@pytest.mark.parametrize("mode", ["legacy", "shadow", "fused"])
def test_shared_replay_binds_hashes_to_the_returned_ledger(mode):
    from algobench.formal_event_replay import build_formal_event_replay
    windows = split_event_windows(canonicalize_event_block(clean_events(349, 45)))
    hashes = {}
    result = build_formal_event_replay(windows, mode=mode, _lifecycle_column_hashes=hashes)
    if mode != "legacy":
        assert set(hashes) == {"trade_events", "cancel_events", "date", "code", "anomaly_reasons"}
    actual = frame_exactness_identities(result.lifecycle, {"full": tuple(result.lifecycle.columns)}, _column_hashes=hashes)["full"]
    assert actual == frame_exactness_identity(result.lifecycle)
