from __future__ import annotations

from dataclasses import replace

import pandas as pd
import pytest

from algobench.event_windows import canonicalize_event_block, split_event_windows
from algobench.formal_event_replay import (
    EVENT_REPLAY_MODES,
    build_formal_event_replay,
)
from algobench.formal_evaluation_specs import load_formal_evaluation_specs
from algobench.formal_lifecycle import FormalLifecycleReplay
from algobench.replay_options import ReplayOptions


DAY = "2024-01-02"


def test_observable_shared_exactness_reuses_only_matching_table_hashes(monkeypatch):
    import algobench.formal_engine as module
    from algobench.formal_artifact_graph import Artifact
    from algobench.cancel_phase_panel import WINDOW
    original = module.frame_exactness_identities
    reused = []

    def checked(frame, projections, **kwargs):
        actual = original(frame, projections, **kwargs)
        supplied = kwargs.get('_column_hashes')
        if supplied:
            reused.append(set(supplied))
            uncached = {key:value for key,value in kwargs.items() if key != '_column_hashes'}
            assert actual == original(frame, projections, **uncached)
        return actual

    monkeypatch.setattr(module, 'frame_exactness_identities', checked)
    events = pd.DataFrame([
        _event(1, '09:29:59.999', 'order', order_id=900, qty=100, price_tick=101, side='S', ord_type='L'),
        _event(2, '09:30:00.000', 'order', order_id=10, qty=100, price_tick=0, side='B', ord_type='M'),
        _event(3, '09:30:00.010', 'trade', bid_id=10, ask_id=900, qty=40, price_tick=101),
        _event(4, '09:30:00.010', 'cancel', order_id=10, qty=60, side='B'),
        _event(5, '09:30:00.100', 'order', order_id=20, qty=100, price_tick=99, side='B', ord_type='L'),
        _event(6, '09:30:00.200', 'cancel', order_id=20, qty=100, side='B'),
    ])
    result = module.build_shared_artifacts(canonicalize_event_block(events, window_spec=WINDOW), window_spec=WINDOW,
        event_replay_mode='fused', replay_options=ReplayOptions.corrected(),
        required_artifacts=(Artifact.PRESTATE, Artifact.LIFECYCLE, Artifact.ORDER_PRESTATE),
        capture_exactness_evidence=True)
    assert result.event_prestate.attrs.get('szse_observable_projection')
    assert len(reused) >= 2


def _event(
    seq: int,
    time: str,
    etype: str,
    *,
    order_id: int = 0,
    bid_id: int = 0,
    ask_id: int = 0,
    qty: int = 0,
    price_tick: int = 0,
    side: str = "",
    ord_type: str = "",
    channel_no: int = 2014,
) -> dict[str, object]:
    return {
        "date": DAY,
        "code": "000001",
        "channel_no": channel_no,
        "seq": seq,
        "ts": pd.Timestamp(f"{DAY} {time}"),
        "etype": etype,
        "side": side,
        "price_tick": price_tick,
        "qty": qty,
        "order_id": order_id,
        "bid_id": bid_id,
        "ask_id": ask_id,
        "ord_type": ord_type,
        "vendor_aggressor_side_raw": pd.NA,
        "vendor_cancel_side_raw": pd.NA,
    }


def _windows():
    events = pd.DataFrame(
        [
            _event(
                1,
                "09:29:59.998",
                "order",
                order_id=901,
                qty=100,
                price_tick=99,
                side="B",
                ord_type="L",
            ),
            _event(
                2,
                "09:29:59.999",
                "order",
                order_id=900,
                qty=100,
                price_tick=101,
                side="S",
                ord_type="L",
            ),
            _event(
                10,
                "09:30:00.000",
                "order",
                order_id=10,
                qty=100,
                price_tick=101,
                side="B",
                ord_type="L",
            ),
            _event(
                11,
                "09:30:00.010",
                "trade",
                bid_id=10,
                ask_id=900,
                qty=40,
                price_tick=101,
            ),
            _event(
                12,
                "09:30:00.020",
                "cancel",
                order_id=10,
                qty=60,
            ),
            _event(
                20,
                "09:31:00.000",
                "order",
                order_id=20,
                qty=20,
                price_tick=101,
                side="B",
                ord_type="L",
            ),
            _event(
                21,
                "09:31:00.010",
                "trade",
                bid_id=20,
                ask_id=999,
                qty=5,
                price_tick=101,
            ),
            _event(
                30,
                "09:32:00.000",
                "cancel",
                order_id=777,
                qty=1,
            ),
            _event(
                100,
                "10:30:00.000",
                "cancel",
                order_id=20,
                qty=15,
            ),
        ]
    )
    return split_event_windows(canonicalize_event_block(events))


@pytest.mark.parametrize("mode", EVENT_REPLAY_MODES)
def test_replay_modes_preserve_schemas_and_causal_boundaries(mode):
    result = build_formal_event_replay(
        _windows(),
        mode=mode,
        top_n=2,
        trade_lookback_ms=1000,
        replay_options=ReplayOptions(),
    )

    assert result.lifecycle["order_id"].tolist() == [10, 20]
    assert result.lifecycle.loc[0, "traded_qty"] == 40
    assert result.lifecycle.loc[0, "cancelled_qty"] == 60
    assert result.lifecycle.loc[1, "cancelled_qty"] == 0
    assert not bool(result.lifecycle.loc[1, "ref_complete"])
    assert result.lifecycle.attrs["orphan_event_anomalies"] == (
        "missing_order_ref:cancel:order_id=777:seq=30",
    )
    assert result.event_prestate.attrs["top_n"] == 2
    assert result.phase_seconds["event_replay_total"] >= 0.0


def test_event_replay_reports_open3m_window_identity() -> None:
    window = load_formal_evaluation_specs().factor_windows["open3m_v1"]
    windows = split_event_windows(
        _windows().canonical_block,
        window_spec=window,
    )

    result = build_formal_event_replay(windows, mode="fused", replay_options=ReplayOptions())

    assert result.factor_window_id == "open3m_v1"
    assert result.factor_window_token == "win_0930_0933"
    assert result.factor_window_spec_hash == window.spec_hash
    assert result.lifecycle.attrs["window"] == "win_0930_0933"


def test_projected_fused_replay_matches_projected_legacy() -> None:
    columns = (
        "seq",
        "event_leg",
        "action_order_id",
        "best_bid_tick_pre",
        "best_ask_tick_pre",
        "amount_reference_price_tick_pre",
        "amount_reference_reason_pre",
        "count_eligible_pre",
        "qty_eligible_pre",
        "amount_eligible_pre",
    )
    kwargs = {
        "projected_columns": columns,
        "emitted_event_legs": ("order", "trade_bid", "cancel"),
    }

    legacy = build_formal_event_replay(_windows(), mode="legacy", **kwargs, replay_options=ReplayOptions())
    fused = build_formal_event_replay(_windows(), mode="fused", **kwargs, replay_options=ReplayOptions())

    pd.testing.assert_frame_equal(
        fused.event_prestate,
        legacy.event_prestate,
        check_exact=True,
    )
    pd.testing.assert_frame_equal(
        fused.lifecycle,
        legacy.lifecycle,
        check_exact=True,
    )


def test_fused_consumes_each_context_or_evidence_event_once(monkeypatch):
    calls: list[int] = []
    original = FormalLifecycleReplay.consume

    def counted(self, row, *, submit_pre=None):
        calls.append(int(row.seq))
        return original(self, row, submit_pre=submit_pre)

    monkeypatch.setattr(FormalLifecycleReplay, "consume", counted)

    build_formal_event_replay(_windows(), mode="fused", replay_options=ReplayOptions())

    assert calls == [1, 2, 10, 11, 12, 20, 21, 30]


def test_shadow_fails_closed_on_any_fused_difference(monkeypatch):
    import algobench.formal_event_replay as module

    original = module._build_fused

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)
        lifecycle = result.lifecycle.copy(deep=True)
        lifecycle.loc[0, "traded_qty"] += 1
        return replace(result, lifecycle=lifecycle)

    monkeypatch.setattr(module, "_build_fused", changed)

    with pytest.raises(RuntimeError, match="lifecycle fused replay differs"):
        build_formal_event_replay(_windows(), mode="shadow", replay_options=ReplayOptions())


def test_duplicate_sequence_is_rejected_in_legacy_and_fused():
    events = pd.DataFrame(
        [
            _event(
                10,
                "09:30:00.000",
                "order",
                order_id=10,
                qty=1,
                price_tick=100,
                side="B",
                ord_type="L",
            ),
            _event(
                10,
                "09:30:00.001",
                "cancel",
                order_id=10,
                qty=1,
            ),
        ]
    )
    windows = split_event_windows(canonicalize_event_block(events))

    for mode in ("legacy", "fused"):
        with pytest.raises(ValueError, match="unique seq"):
            build_formal_event_replay(windows, mode=mode, replay_options=ReplayOptions())


@pytest.mark.parametrize("mode", EVENT_REPLAY_MODES)
def test_empty_stock_day_preserves_both_empty_schemas(mode):
    empty = pd.DataFrame(
        columns=[
            "date",
            "code",
            "channel_no",
            "seq",
            "ts",
            "etype",
            "side",
            "price_tick",
            "qty",
            "order_id",
            "bid_id",
            "ask_id",
            "ord_type",
        ]
    )

    result = build_formal_event_replay(split_event_windows(empty), mode=mode, replay_options=ReplayOptions())

    assert result.event_prestate.empty
    assert result.lifecycle.empty
