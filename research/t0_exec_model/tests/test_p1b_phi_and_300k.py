"""Route A P1-B unit tests: stratified phi p20 calibration & 200k/300k maker exit buckets."""
from __future__ import annotations

import pytest

from research.t0_eval_fixture.dev_catalog import (
    CatalogBoundaryError,
    assert_zero_security_codes,
    scan_ast_raw_parquet_violations,
)
from research.t0_exec_model import (
    BookSnapshotState,
    ConditionalExitCalibrationTable,
    DEFAULT_SEND_LAT_NS,
    PHI_BOARDS,
    PHI_FLOW_REGIMES,
    PHI_TERCILES,
    TARGET_TICKET_BUCKETS_RMB,
    TARGET_TICKET_BUCKETS_V2_RMB,
    WARMUP_CUTOFF_DATE,
    build_stratified_phi_table,
    calibrate_from_replay_records,
    extract_phi_observations_for_stock,
    parse_exit_window_specs,
    replay_maker_exit_window,
)
from research.t0_exec_model.maker_exit_queue_replay import _ticket_bucket_label
from research.t0_track_b.panel_v2_schema import DECISION_CUTOFFS_NS_V2, SECOND_NS


def _make_snap(
    e_ns: int,
    r_ns: int,
    bid1: float,
    ask1: float,
    bid_qty: int = 1000,
    ask_qty: int = 1000,
    *,
    levels: int = 10,
) -> BookSnapshotState:
    bids = tuple((round(bid1 - 0.01 * k, 4), bid_qty) for k in range(levels)) if bid1 > 0 and bid_qty > 0 else ()
    asks = tuple((round(ask1 + 0.01 * k, 4), ask_qty) for k in range(levels)) if ask1 > 0 and ask_qty > 0 else ()
    return BookSnapshotState(
        event_time_ns=e_ns,
        receive_time_ns=r_ns,
        bid_levels=bids,
        ask_levels=asks,
        halted=False,
    )


def test_p1b_ticket_buckets_backward_compatible_and_v2_300k() -> None:
    assert TARGET_TICKET_BUCKETS_RMB == (20_000.0, 30_000.0, 50_000.0, 100_000.0)
    assert TARGET_TICKET_BUCKETS_V2_RMB == (20_000.0, 30_000.0, 50_000.0, 100_000.0, 200_000.0, 300_000.0)
    assert _ticket_bucket_label(20_000.0) == "20k"
    assert _ticket_bucket_label(30_000.0) == "30k"
    assert _ticket_bucket_label(50_000.0) == "50k"
    assert _ticket_bucket_label(100_000.0) == "100k"
    assert _ticket_bucket_label(200_000.0) == "200k"
    assert _ticket_bucket_label(300_000.0) == "300k"


def test_p1b_extract_phi_dual_clock_and_locked_zero_retention() -> None:
    specs = parse_exit_window_specs((("09:40", "5m", 2),))
    t_place = (9 * 3600 + 39 * 60) * SECOND_NS
    # Build causal pre-window snapshots producing positive drift (bid_qty >> ask_qty -> pred_drift_bp > 0).
    snaps = [
        _make_snap(t_place - 30 * SECOND_NS, t_place - 30 * SECOND_NS + 10_000_000, 10.00, 10.02, 500, 500),
        _make_snap(t_place - 3 * SECOND_NS, t_place - 3 * SECOND_NS + 10_000_000, 10.01, 10.03, 2000, 200),
        # Delayed old-book trap: e <= t_place < r -> MUST be rejected as next_snap!
        _make_snap(t_place - 1 * SECOND_NS, t_place + 500_000_000, 10.01, 10.03, 99999, 99999),
        # True dual-clock next_snap: ask collapses to 50% (raw ratio ~0.5), bid locked empty (0.0 -> clipped 0.10!)
        _make_snap(t_place + 3 * SECOND_NS, t_place + 3 * SECOND_NS + 20_000_000, 0.0, 10.03, 0, 100),
    ]
    obs = extract_phi_observations_for_stock("2024-03-04", "00", snaps, specs, tau_seconds=60)
    assert len(obs) == 2
    by_side = {o.entry_side: o for o in obs}
    assert by_side["buy"].flow_regime == "momentum_chase"
    assert by_side["buy"].raw_phi_ratio == pytest.approx(0.5, rel=1e-2)
    assert by_side["buy"].clipped_phi == pytest.approx(0.5, rel=1e-2)
    # Sell entry observes opposite bid side locked empty (0.0) without survivorship filtering!
    assert by_side["sell"].flow_regime == "contrarian_absorb"
    assert by_side["sell"].next_d10_opp_rmb == 0.0
    assert by_side["sell"].clipped_phi == pytest.approx(0.10)

    # Hard warmup cutoff firewall blocks > 2024-06-28
    with pytest.raises(CatalogBoundaryError):
        extract_phi_observations_for_stock("2024-07-01", "00", snaps, specs, tau_seconds=60)


def test_p1b_stratified_phi_table_24_cells_and_v2_roundtrip() -> None:
    specs = parse_exit_window_specs((("09:40", "5m", 2),))
    t_place = (9 * 3600 + 39 * 60) * SECOND_NS
    all_obs = []
    for d in ("2024-01-10", "2024-03-22", "2024-06-04"):
        for b in PHI_BOARDS:
            for k in range(6):
                # Alternate positive vs negative imbalance to populate both momentum_chase & contrarian_absorb
                b_qty = 1800 if k % 2 == 0 else 200
                a_qty = 200 if k % 2 == 0 else 1800
                scale_q = 1 + (k % 3)
                snaps = [
                    _make_snap(t_place - 30 * SECOND_NS, t_place - 30 * SECOND_NS + 10_000_000, 10.00, 10.02, 500, 500),
                    _make_snap(t_place - 3 * SECOND_NS, t_place - 3 * SECOND_NS + 10_000_000, 10.01, 10.03, b_qty * scale_q, a_qty * scale_q),
                    _make_snap(t_place + 3 * SECOND_NS, t_place + 3 * SECOND_NS + 20_000_000, 10.01, 10.03, 500, 400),
                ]
                all_obs.extend(extract_phi_observations_for_stock(d, b, snaps, specs, tau_seconds=60))

    phi_tbl = build_stratified_phi_table(all_obs, quantile=0.20, clip_range=(0.10, 1.00), min_cell_obs=1)
    assert phi_tbl["oof_days_touched"] == 0
    assert phi_tbl["max_calibration_date"] <= WARMUP_CUTOFF_DATE
    assert 0.10 <= phi_tbl["global_phi_p20"] <= 1.00
    assert set(phi_tbl["tercile_edges_by_board"].keys()) == set(PHI_BOARDS)
    assert set(phi_tbl["board_fallback"].keys()) == set(PHI_BOARDS)
    expected_keys = {f"{b}__{fr}__{tc}" for b in PHI_BOARDS for fr in PHI_FLOW_REGIMES for tc in PHI_TERCILES}
    assert set(phi_tbl["cells"].keys()) == expected_keys
    for cell in phi_tbl["cells"].values():
        assert 0.10 <= cell["phi_p20"] <= 1.00
        assert cell["phi"] == cell["phi_p20"]
    assert_zero_security_codes(phi_tbl)

    # Roundtrip with 200k & 300k buckets preserving all 22 v1 top-level keys
    t_exit = DECISION_CUTOFFS_NS_V2[2]
    pre = _make_snap(t_exit - 61 * SECOND_NS, t_exit - 61 * SECOND_NS, 9.99, 10.01, 10_000, 10_000)
    t_s = _make_snap(t_exit, t_exit, 9.99, 10.01, 20_000, 20_000)
    recs = []
    for d in ("2024-01-10", "2024-06-04"):
        for tk in TARGET_TICKET_BUCKETS_V2_RMB:
            recs.append(
                replay_maker_exit_window(
                    date=d, market="XSHG", board="60", pool_slice="CSI300", slot_idx=2, horizon="5m",
                    entry_side="buy", q_own_shares=int(tk // 1000) * 100,
                    t_place_ns=t_exit - 60 * SECOND_NS, t_exit_ns=t_exit,
                    send_lat_ns=DEFAULT_SEND_LAT_NS, pre_place_snapshot=pre,
                    horizon_T_snapshot=t_s, timeout_sweep_snapshot=t_s, events=[],
                    cond_state={"pred_drift_bp": 0.0, "queue_ahead_ratio": 1.0, "ofi_60s": 0.0, "spread_ticks": 2.0},
                    ticket_rmb=tk, native_pool="csi300",
                )
            )
    cal = calibrate_from_replay_records(
        recs,
        min_bin_obs=1,
        schema="t0fp.wave4.asymmetric_exec_cost_and_phi_calibration.v2",
        max_calibrated_maker_exit_notional_rmb=300_000.0,
        maker_exit_notional_buckets_rmb=TARGET_TICKET_BUCKETS_V2_RMB,
        stratified_phi_table=phi_tbl,
    )
    doc = cal.to_dict()
    v1_required = {
        "calibration_metadata", "cells_by_board_ticket", "cells_by_board_ticket_horizon",
        "cells_by_horizon", "cells_by_key", "cells_by_slice_ticket_horizon", "ci_z",
        "drift_bin_edges", "fallback_by_side_bin", "global_by_bin", "max_calibration_date",
        "min_bin_obs", "oof_label_days_touched", "r7_by_horizon", "r7_by_market_board",
        "r7_by_slice", "r7_by_ticket_rmb", "r7_falsification_audit", "schema", "source_mode",
        "warmup_dates_count", "warmup_dates_sha256",
    }
    assert v1_required.issubset(doc.keys())
    assert doc["max_calibrated_maker_exit_notional_rmb"] == 300_000.0
    assert doc["oof_days_touched"] == 0
    assert doc["oof_label_days_touched"] == 0
    assert set(doc["r7_by_ticket_rmb"].keys()) == {"20k", "30k", "50k", "100k", "200k", "300k"}
    assert "XSHG.60.200k.buy.neutral" in doc["cells_by_board_ticket"]
    assert "XSHG.60.300k.buy.neutral" in doc["cells_by_board_ticket"]
    assert_zero_security_codes(doc)

    reloaded = ConditionalExitCalibrationTable.from_dict(doc)
    assert reloaded.max_calibrated_maker_exit_notional_rmb == 300_000.0
    assert reloaded.maker_exit_notional_buckets_rmb == (20000, 30000, 50000, 100000, 200000, 300000)
    assert reloaded.stratified_phi_table is not None
    assert scan_ast_raw_parquet_violations("research/t0_exec_model") == []
