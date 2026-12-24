"""预热期 (<=2024-06-28) 分层抽样 Doris 实盘逐笔与十档快照流式标定引擎。

严格遵守以下硬约束：
1. 预热期防火墙：硬断言 max(dates) <= '2024-06-28' 且 oof_label_days_touched == 0；
2. Doris IT 规范：单日 date='YYYY-MM-DD'、code 范围分页、零 SELECT */ORDER BY/OFFSET/大 IN、
   共享 account_sql.configure_account_sql(2)（/tmp/sirui-doris-sql-{uid}.lock）、
   l2.snapshot 接收时钟为 source_receive_time（业务时钟为 source_event_time）；
3. 零原始 L2 Parquet 落盘：全部封存底表经 DevSealedCatalog(max_date='2024-06-28').read_parquet_bytes(...)
   读入，全部输出 JSON 必须过 assert_zero_security_codes。
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date as date_type, datetime, timedelta, timezone
from hashlib import sha256
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd
import psutil

from research.t0_eval_fixture.dev_catalog import (
    CatalogBoundaryError,
    DevSealedCatalog,
    assert_zero_security_codes,
    validate_iso_date,
)
from research.t0_eval_fixture.execution import DAY
from research.t0_track_b.panel_v2_schema import (
    FLAG_BOOK_VALID,
    FLAG_IS_ST,
    FLAG_L1_HALTED,
    PM_AUCTION_NS,
    SECOND_NS,
)

from .maker_exit_queue_replay import (
    AsymmetricExecCostModel,
    BookSnapshotState,
    ConditionalExitCalibrationTable,
    F5SettlementInfo,
    L2TickEvent,
    MakerExitReplayRecord,
    WARMUP_CUTOFF_DATE,
    calibrate_from_replay_records,
    exit_side_sign,
    replay_maker_exit_window,
    validate_warmup_calibration_dates,
)
from .sliced_entry_impact import (
    BOOK_MARKET_BOARDS,
    BOOK_POOLS,
    DEFAULT_SEND_LAT_NS,
    DEFAULT_TICK_SIZE_RMB,
    LotRejectTelemetry,
    MANDATORY_POOL_SLICES,
    SlicedBookImpactModel,
    TARGET_TICKET_BUCKETS_RMB,
    TARGET_TICKET_BUCKETS_V2_RMB,
    load_stage0_latency_profile,
    size_sliced_t0_order,
)

# 已封存只读 S3 前缀（严禁写/删/改）
XSHE_PANEL_PREFIX = "outputs/sirui/trials/t0fp-trackb-xshe-snap-v2-20261223/"
XSHG_PANEL_PREFIX = "outputs/sirui/trials/t0fp-wave1-snap-20261222/"
INDEX_COMP_PREFIX = "outputs/sirui/published/rqdata-index-components/rq-components-202312-202610-r01/"
INDEX_COMP_MANIFEST_SHA = "a1d39b5c89a7bb7194767f7aa3926e8dec2c349777b30fcafe66a532c228e41d"
PRIOR_300_2000_KEY = (
    "outputs/sirui/published/rqdata-index-components/t0fp-prior-300-2000-dev-20261222/prior_300_2000_dev.json"
)
PRIOR_300_2000_SHA = "55b1555b6c0ee945c2ee2dd7f70c718dac74064eeabae890e4bcaf8ef1bacfe6"

INDEX_CODE_TO_POOL: dict[str, str] = {
    "000905.XSHG": "csi500",
    "000852.XSHG": "csi1000",
}
POOL_KEY_TO_SLICE: dict[str, str] = {
    "csi300": "CSI300",
    "csi500": "CSI500",
    "csi1000": "CSI1000",
    "csi2000": "CSI2000",
    "other": "NON_INDEX_LIQUID",
}

# 8 个互不重叠连续竞价平仓窗口，覆盖全部期限及波次 2 主锚 60m（含上午与下午）
DEFAULT_EXIT_WINDOW_SPECS: tuple[tuple[str, str, int], ...] = (
    ("09:40", "5m", 2),
    ("10:05", "15m", 5),
    ("10:35", "60m", 7),
    ("11:05", "30m", 9),
    ("11:29", "session_end", 10),
    ("14:05", "60m", 13),
    ("14:50", "60m", 17),
    ("14:56", "session_end", 17),
)

_PRE_SNAP_LOOKBACK_S = 15
_PRE_ORDER_LOOKBACK_S = 75
_SNAP_PRE_COND_LOOKBACK_S = 60
_TIMEOUT_SWEEP_LAG_S = 3
_SNAP_POST_TIMEOUT_S = 9
_NEXT_SNAP_MAX_WAIT_E_NS = 15 * SECOND_NS
_NEXT_SNAP_MAX_WAIT_R_NS = 60 * SECOND_NS
_AM_OPEN_S = 9 * 3600 + 30 * 60
_PM_OPEN_S = 13 * 3600
_MAX_CONT_S = PM_AUCTION_NS // SECOND_NS
_PX_EPS = 1e-6

PHI_BOARDS: tuple[str, ...] = ("00", "300", "60", "688")
PHI_FLOW_REGIMES: tuple[str, ...] = ("momentum_chase", "contrarian_absorb")
PHI_TERCILES: tuple[str, ...] = ("low", "mid", "high")
DEFAULT_PHI_QUANTILE = 0.20
DEFAULT_PHI_CLIP_RANGE: tuple[float, float] = (0.10, 1.00)

SNAPSHOT_PROJECTION_COLS: tuple[str, ...] = (
    "code",
    "source_event_time",
    "source_receive_time",
    "last_price",
    *(f"bid_price_{i}" for i in range(1, 11)),
    *(f"ask_price_{i}" for i in range(1, 11)),
    *(f"bid_qty_{i}" for i in range(1, 11)),
    *(f"ask_qty_{i}" for i in range(1, 11)),
)
_SIX_DIGIT_RE = re.compile(r"^[0-9]{6}$")
_EXACT_DATE_SQL_RE = re.compile(r"\bdate\s*=\s*'(\d{4}-\d{2}-\d{2})'", re.IGNORECASE)
_FORBIDDEN_SNAPSHOT_SQL_RE = re.compile(
    r"SELECT\s+\*|\bORDER\s+BY\b|\bOFFSET\b|\bIN\s*\(|\bJOIN\b|\bUNION\b|\bBETWEEN\b|"
    r"\bdate\s*[<>]|--|/\*",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SelectedWarmupDay:
    date: str
    prev_date: str
    next_date: str
    vol_regime: str
    median_abs_ret_5m_bp: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "prev_date": self.prev_date,
            "next_date": self.next_date,
            "vol_regime": self.vol_regime,
            "median_abs_ret_5m_bp": float(self.median_abs_ret_5m_bp),
        }


@dataclass(frozen=True)
class StratifiedStock:
    code: str
    market: str
    board: str  # kernel board: "00" | "300" | "60" | "688"
    native_pool: str  # "csi300" | "csi500" | "csi1000" | "csi2000" | "other"
    pool_slice: str
    prior_3m_turnover_med_rmb: float
    prior_vol_bp: float
    in_custom_basket: bool


@dataclass(frozen=True)
class ExitWindowSpec:
    hhmm: str
    horizon: str
    slot_idx: int
    t_exit_s: int
    t_exit_ns: int


@dataclass(frozen=True)
class PhiObservation:
    """Single causal D10_opp(t0+3s) / D10_opp(t0) retention observation on warmup days."""

    date: str
    board: str
    entry_side: str
    flow_regime: str
    signal_strength: float
    pre_d10_opp_rmb: float
    next_d10_opp_rmb: float
    raw_phi_ratio: float
    clipped_phi: float


def _l10_side_depth_rmb(levels: Sequence[tuple[float, int]]) -> float:
    total = 0.0
    for px_raw, qty_raw in levels[:10]:
        px = float(px_raw)
        qty = float(qty_raw)
        if not (math.isfinite(px) and math.isfinite(qty) and px > 0.0 and qty > 0.0):
            break
        total += px * qty
    return total


def extract_phi_observations_for_stock(
    date: str,
    board: str,
    stock_snaps: Sequence[BookSnapshotState],
    window_specs: Sequence[ExitWindowSpec],
    tau_seconds: int,
    *,
    clip_range: tuple[float, float] = DEFAULT_PHI_CLIP_RANGE,
    step_seconds: int = 20,
) -> list[PhiObservation]:
    """Extract strictly dual-clock causal D10_opp(t0+3s)/D10_opp(t0) observations from loaded snapshots."""
    d_checked = validate_iso_date(date)
    if d_checked > WARMUP_CUTOFF_DATE:
        raise CatalogBoundaryError(f"phi 标定禁止越过预热期: {d_checked}")
    if board not in PHI_BOARDS:
        raise ValueError(f"未知 phi 板块: {board!r}")
    lo_clip, hi_clip = float(clip_range[0]), float(clip_range[1])
    if not (0.0 < lo_clip <= hi_clip <= 1.0):
        raise ValueError(f"非法 phi clip_range: {clip_range!r}")
    if not stock_snaps:
        return []

    snap_times = [s.event_time_ns for s in stock_snaps]
    seen_t: set[int] = set()
    obs: list[PhiObservation] = []
    step_ns = max(1, int(step_seconds)) * SECOND_NS

    for w in window_specs:
        floor_s = _AM_OPEN_S if w.t_exit_s < 12 * 3600 else _PM_OPEN_S
        t_place_ns = max(floor_s, w.t_exit_s - int(tau_seconds)) * SECOND_NS
        t_exit_ns = int(w.t_exit_ns)
        cand_ts = [t_place_ns, t_place_ns + step_ns, t_place_ns + 2 * step_ns, t_exit_ns]
        for t_dec in cand_ts:
            if t_dec in seen_t or t_dec < floor_s * SECOND_NS or t_dec >= PM_AUCTION_NS:
                continue
            if t_dec > t_exit_ns:
                continue
            seen_t.add(t_dec)

            p_end = bisect_right(snap_times, t_dec)
            pre_snap: BookSnapshotState | None = None
            for idx in range(p_end - 1, -1, -1):
                cand = stock_snaps[idx]
                if t_dec - cand.event_time_ns > _PRE_SNAP_LOOKBACK_S * SECOND_NS:
                    break
                if max(cand.event_time_ns, cand.receive_time_ns) <= t_dec:
                    pre_snap = cand
                    break
            if pre_snap is None or pre_snap.mid_price() is None:
                continue

            # Strict Snap v3 dual-clock causality: e > t_dec AND r > t_dec, e <= t_dec + 15s, r <= t_dec + 60s.
            n_start = bisect_right(snap_times, t_dec)
            max_e = min(t_dec + _NEXT_SNAP_MAX_WAIT_E_NS, PM_AUCTION_NS - 1)
            max_r = t_dec + _NEXT_SNAP_MAX_WAIT_R_NS
            next_snap: BookSnapshotState | None = None
            for idx in range(n_start, len(stock_snaps)):
                cand = stock_snaps[idx]
                if cand.event_time_ns > max_e:
                    break
                if cand.event_time_ns <= t_dec:
                    continue
                if cand.receive_time_ns <= t_dec or cand.receive_time_ns > max_r:
                    continue
                next_snap = cand
                break
            if next_snap is None:
                continue

            pre_cond_lo = bisect_left(snap_times, max(0, t_dec - _SNAP_PRE_COND_LOOKBACK_S * SECOND_NS))
            pre_cond_snaps = [
                s
                for s in stock_snaps[pre_cond_lo:p_end]
                if max(s.event_time_ns, s.receive_time_ns) <= t_dec
            ]
            cs = compute_causal_cond_state(
                pre_cond_snaps,
                pre_snap,
                q_own_shares=100,
                entry_side="buy",
                tick_size=DEFAULT_TICK_SIZE_RMB,
            )
            pred_drift_bp = float(cs["pred_drift_bp"])
            sig_strength = abs(pred_drift_bp)

            for entry_side in ("buy", "sell"):
                side_sign = 1.0 if entry_side == "buy" else -1.0
                flow_regime = "momentum_chase" if (side_sign * pred_drift_bp > 0.0) else "contrarian_absorb"
                pre_d10 = _l10_side_depth_rmb(
                    pre_snap.ask_levels if entry_side == "buy" else pre_snap.bid_levels
                )
                if pre_d10 <= 0.0:
                    continue
                # Include locked/empty opposite book as 0.0 without survivorship dropping.
                next_d10 = _l10_side_depth_rmb(
                    next_snap.ask_levels if entry_side == "buy" else next_snap.bid_levels
                )
                raw_ratio = next_d10 / pre_d10
                clipped = float(np.clip(raw_ratio, lo_clip, hi_clip))
                obs.append(
                    PhiObservation(
                        date=d_checked,
                        board=board,
                        entry_side=entry_side,
                        flow_regime=flow_regime,
                        signal_strength=sig_strength,
                        pre_d10_opp_rmb=float(pre_d10),
                        next_d10_opp_rmb=float(next_d10),
                        raw_phi_ratio=float(raw_ratio),
                        clipped_phi=clipped,
                    )
                )
    return obs


def build_stratified_phi_table(
    observations: Sequence[PhiObservation],
    *,
    quantile: float = DEFAULT_PHI_QUANTILE,
    clip_range: tuple[float, float] = DEFAULT_PHI_CLIP_RANGE,
    min_cell_obs: int = 10,
) -> dict[str, Any]:
    """Build Route A P1-B stratified phi table keyed by <board>__<flow_regime>__<tercile>."""
    if not observations:
        raise ValueError("phi 观测样本为空")
    norm_dates, dates_sha = validate_warmup_calibration_dates([o.date for o in observations])
    lo_clip, hi_clip = float(clip_range[0]), float(clip_range[1])
    if not (0.0 < quantile < 1.0):
        raise ValueError(f"非法 phi quantile: {quantile!r}")
    if not (0.0 < lo_clip <= hi_clip <= 1.0):
        raise ValueError(f"非法 phi clip_range: {clip_range!r}")

    all_clipped = np.asarray([o.clipped_phi for o in observations], dtype=np.float64)
    all_sig = np.asarray([o.signal_strength for o in observations], dtype=np.float64)
    global_phi_p20 = float(np.clip(np.quantile(all_clipped, quantile), lo_clip, hi_clip))
    gq1, gq2 = (float(x) for x in np.quantile(all_sig, [1.0 / 3.0, 2.0 / 3.0]))

    by_board: dict[str, list[PhiObservation]] = {b: [] for b in PHI_BOARDS}
    for o in observations:
        if o.board not in by_board:
            raise ValueError(f"未知 phi 板块: {o.board!r}")
        if o.flow_regime not in PHI_FLOW_REGIMES:
            raise ValueError(f"未知 phi flow_regime: {o.flow_regime!r}")
        by_board[o.board].append(o)

    tercile_edges_by_board: dict[str, list[float]] = {}
    board_fallback: dict[str, float] = {}
    board_fallback_details: dict[str, dict[str, Any]] = {}
    cells: dict[str, dict[str, Any]] = {}

    for b in PHI_BOARDS:
        b_obs = by_board[b]
        if b_obs:
            b_clipped = np.asarray([o.clipped_phi for o in b_obs], dtype=np.float64)
            b_raw = np.asarray([o.raw_phi_ratio for o in b_obs], dtype=np.float64)
            b_sig = np.asarray([o.signal_strength for o in b_obs], dtype=np.float64)
            b_phi = float(np.clip(np.quantile(b_clipped, quantile), lo_clip, hi_clip))
            q33, q67 = (float(x) for x in np.quantile(b_sig, [1.0 / 3.0, 2.0 / 3.0]))
            if q67 <= q33:
                q33, q67 = gq1, gq2
            board_fallback[b] = b_phi
            board_fallback_details[b] = {
                "phi_p20": b_phi,
                "phi": b_phi,
                "phi_p50": float(np.clip(np.quantile(b_clipped, 0.50), lo_clip, hi_clip)),
                "phi_mean": float(np.mean(b_clipped)),
                "raw_ratio_p20": float(np.quantile(b_raw, quantile)),
                "locked_zero_rate": float(np.mean(b_raw <= 0.0)),
                "n_obs": len(b_obs),
                "n_days": len({o.date for o in b_obs}),
                "fallback_to_global": False,
            }
        else:
            b_phi = global_phi_p20
            q33, q67 = gq1, gq2
            board_fallback[b] = b_phi
            board_fallback_details[b] = {
                "phi_p20": b_phi,
                "phi": b_phi,
                "phi_p50": float(np.clip(np.quantile(all_clipped, 0.50), lo_clip, hi_clip)),
                "phi_mean": float(np.mean(all_clipped)),
                "raw_ratio_p20": float(np.quantile(all_clipped, quantile)),
                "locked_zero_rate": 0.0,
                "n_obs": 0,
                "n_days": 0,
                "fallback_to_global": True,
            }
        tercile_edges_by_board[b] = [q33, q67]

        buckets: dict[tuple[str, str], list[PhiObservation]] = {
            (fr, tc): [] for fr in PHI_FLOW_REGIMES for tc in PHI_TERCILES
        }
        for o in b_obs:
            if o.signal_strength <= q33:
                tc = "low"
            elif o.signal_strength <= q67:
                tc = "mid"
            else:
                tc = "high"
            buckets[(o.flow_regime, tc)].append(o)

        for fr in PHI_FLOW_REGIMES:
            for tc in PHI_TERCILES:
                key = f"{b}__{fr}__{tc}"
                grp = buckets[(fr, tc)]
                n_obs = len(grp)
                if n_obs >= int(min_cell_obs):
                    g_clip = np.asarray([o.clipped_phi for o in grp], dtype=np.float64)
                    g_raw = np.asarray([o.raw_phi_ratio for o in grp], dtype=np.float64)
                    phi_val = float(np.clip(np.quantile(g_clip, quantile), lo_clip, hi_clip))
                    cells[key] = {
                        "board": b,
                        "flow_regime": fr,
                        "tercile": tc,
                        "phi_p20": phi_val,
                        "phi": phi_val,
                        "phi_p50": float(np.clip(np.quantile(g_clip, 0.50), lo_clip, hi_clip)),
                        "phi_mean": float(np.mean(g_clip)),
                        "raw_ratio_p20": float(np.quantile(g_raw, quantile)),
                        "locked_zero_rate": float(np.mean(g_raw <= 0.0)),
                        "n_obs": n_obs,
                        "n_days": len({o.date for o in grp}),
                        "fallback_used": False,
                    }
                else:
                    g_clip = np.asarray([o.clipped_phi for o in grp], dtype=np.float64) if grp else None
                    g_raw = np.asarray([o.raw_phi_ratio for o in grp], dtype=np.float64) if grp else None
                    cells[key] = {
                        "board": b,
                        "flow_regime": fr,
                        "tercile": tc,
                        "phi_p20": b_phi,
                        "phi": b_phi,
                        "phi_p50": (
                            float(np.clip(np.quantile(g_clip, 0.50), lo_clip, hi_clip))
                            if g_clip is not None
                            else board_fallback_details[b]["phi_p50"]
                        ),
                        "phi_mean": (
                            float(np.mean(g_clip))
                            if g_clip is not None
                            else board_fallback_details[b]["phi_mean"]
                        ),
                        "raw_ratio_p20": (
                            float(np.quantile(g_raw, quantile))
                            if g_raw is not None
                            else board_fallback_details[b]["raw_ratio_p20"]
                        ),
                        "locked_zero_rate": (
                            float(np.mean(g_raw <= 0.0))
                            if g_raw is not None
                            else board_fallback_details[b]["locked_zero_rate"]
                        ),
                        "n_obs": n_obs,
                        "n_days": len({o.date for o in grp}),
                        "fallback_used": True,
                    }

    out = {
        "schema": "t0fp.wave4.stratified_phi_table.v1",
        "quantile": float(quantile),
        "clip_range": [lo_clip, hi_clip],
        "warmup_cutoff_date": WARMUP_CUTOFF_DATE,
        "max_calibration_date": norm_dates[-1],
        "warmup_dates_count": len(norm_dates),
        "warmup_dates_sha256": dates_sha,
        "oof_days_touched": 0,
        "key_format": "<board>__<flow_regime>__<tercile>",
        "boards": list(PHI_BOARDS),
        "flow_regimes": list(PHI_FLOW_REGIMES),
        "terciles": list(PHI_TERCILES),
        "n_obs_total": len(observations),
        "n_days": len(norm_dates),
        "min_cell_obs": int(min_cell_obs),
        "signal_definition": "abs(causal_pred_drift_bp); momentum_chase iff side_sign * pred_drift_bp > 0 else contrarian_absorb",
        "global_phi_p20": global_phi_p20,
        "tercile_edges_by_board": tercile_edges_by_board,
        "board_fallback": board_fallback,
        "board_fallback_details": board_fallback_details,
        "cells": cells,
    }
    assert_zero_security_codes(out)
    return out


def parse_exit_window_specs(
    specs: Sequence[tuple[str, str, int]] = DEFAULT_EXIT_WINDOW_SPECS,
) -> tuple[ExitWindowSpec, ...]:
    parsed: list[ExitWindowSpec] = []
    for hhmm, horizon, slot_idx in specs:
        h_str, m_str = hhmm.strip().split(":")
        t_exit_s = int(h_str) * 3600 + int(m_str) * 60
        if not (_AM_OPEN_S + 120 <= t_exit_s < _MAX_CONT_S):
            raise ValueError(f"平仓窗口时刻越界: {hhmm!r}")
        parsed.append(
            ExitWindowSpec(
                hhmm=hhmm.strip(),
                horizon=str(horizon).strip(),
                slot_idx=int(slot_idx),
                t_exit_s=t_exit_s,
                t_exit_ns=t_exit_s * SECOND_NS,
            )
        )
    parsed.sort(key=lambda w: w.t_exit_s)
    return tuple(parsed)


def _fmt_dt(day: str, sec_of_day: int) -> str:
    return f"{day} {sec_of_day // 3600:02d}:{(sec_of_day % 3600) // 60:02d}:{sec_of_day % 60:02d}"


def build_window_intervals(
    day: str,
    window_specs: Sequence[ExitWindowSpec],
    tau_seconds: int,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]], list[tuple[str, str]]]:
    """返回 (order_intervals, trade_cancel_intervals, snapshot_intervals)，保证无重叠且严格覆盖 <= t_snap。"""
    day_checked = validate_iso_date(day)
    if day_checked > WARMUP_CUTOFF_DATE:
        raise CatalogBoundaryError(f"预热期时间窗禁止越界日期: {day_checked}")

    def _merge(raw: list[tuple[int, int]]) -> list[tuple[str, str]]:
        raw_sorted = sorted(raw)
        merged: list[tuple[int, int]] = []
        for s_v, e_v in raw_sorted:
            if s_v >= e_v:
                continue
            if not merged or s_v > merged[-1][1]:
                merged.append((s_v, e_v))
            else:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e_v))
        return [(_fmt_dt(day_checked, s_v), _fmt_dt(day_checked, e_v)) for s_v, e_v in merged]

    ord_raw: list[tuple[int, int]] = []
    tc_raw: list[tuple[int, int]] = []
    sn_raw: list[tuple[int, int]] = []
    for w in window_specs:
        floor_s = _AM_OPEN_S if w.t_exit_s < 12 * 3600 else _PM_OPEN_S
        t_place_s = max(floor_s, w.t_exit_s - int(tau_seconds))
        end_tick_s = min(_MAX_CONT_S, w.t_exit_s + _TIMEOUT_SWEEP_LAG_S)
        end_snap_s = min(_MAX_CONT_S, w.t_exit_s + _SNAP_POST_TIMEOUT_S)
        ord_raw.append((max(floor_s, t_place_s - _PRE_ORDER_LOOKBACK_S), end_tick_s))
        tc_raw.append((max(floor_s, t_place_s - _PRE_SNAP_LOOKBACK_S), end_tick_s))
        sn_raw.append((max(floor_s, t_place_s - _SNAP_PRE_COND_LOOKBACK_S), end_snap_s))
    return _merge(ord_raw), _merge(tc_raw), _merge(sn_raw)


def build_compact_code_pages(
    codes: Sequence[str],
    *,
    max_gap: int = 40,
    max_page_codes: int = 20,
) -> tuple[tuple[str, ...], ...]:
    """按 code 前两位板块、最大间距与最大页宽切分紧凑互不重叠范围页。"""
    if max_gap < 1 or max_page_codes < 1:
        raise ValueError("max_gap 与 max_page_codes 必须为正整数")
    cleaned = sorted({str(c).strip().zfill(6) for c in codes})
    for c in cleaned:
        if not _SIX_DIGIT_RE.fullmatch(c):
            raise ValueError(f"非法六位代码: {c!r}")
    if not cleaned:
        return ()

    pages: list[tuple[str, ...]] = []
    cur: list[str] = [cleaned[0]]
    for c in cleaned[1:]:
        prev = cur[-1]
        if (
            c[:2] != prev[:2]
            or (int(c) - int(prev)) > int(max_gap)
            or len(cur) >= int(max_page_codes)
        ):
            pages.append(tuple(cur))
            cur = [c]
        else:
            cur.append(c)
    pages.append(tuple(cur))
    return tuple(pages)


def build_snapshot_code_range_sql(
    day: str,
    code_lo: str,
    code_hi: str,
    intervals: Sequence[tuple[str, str]],
) -> str:
    """构造合规的 l2.snapshot 单日 code 范围分页 SQL（使用 source_event_time / source_receive_time）。"""
    d_checked = validate_iso_date(day)
    if d_checked > WARMUP_CUTOFF_DATE:
        raise CatalogBoundaryError(f"l2.snapshot 标定查询禁止越过预热期: {d_checked}")
    lo = str(code_lo).strip()
    hi = str(code_hi).strip()
    if not (_SIX_DIGIT_RE.fullmatch(lo) and _SIX_DIGIT_RE.fullmatch(hi)) or lo > hi:
        raise ValueError(f"非法 code_range: ({lo!r}, {hi!r})")
    if not intervals:
        raise ValueError("intervals 不能为空")

    time_clauses: list[str] = []
    prev_end: str | None = None
    for s_dt, e_dt in intervals:
        if not (s_dt.startswith(d_checked + " ") and e_dt.startswith(d_checked + " ") and s_dt < e_dt):
            raise ValueError(f"非法单日时间窗: ({s_dt!r}, {e_dt!r})")
        if prev_end is not None and s_dt < prev_end:
            raise ValueError("时间窗必须按序且互不重叠")
        time_clauses.append(f"(source_event_time >= '{s_dt}' AND source_event_time < '{e_dt}')")
        prev_end = e_dt

    time_pred = "(" + " OR ".join(time_clauses) + ")"
    sql = (
        f"SELECT {', '.join(SNAPSHOT_PROJECTION_COLS)}\n"
        f"FROM snapshot\n"
        f"WHERE date = '{d_checked}' AND {time_pred} AND code >= '{lo}' AND code <= '{hi}';"
    )
    validate_snapshot_sql(sql, d_checked)
    return sql


def validate_snapshot_sql(sql: str, expected_day: str) -> None:
    """校验 l2.snapshot SQL 严格满足公司 IT 与时钟列名规约。"""
    day_checked = validate_iso_date(expected_day)
    stmt = sql.strip()
    if not stmt.startswith("SELECT ") or stmt.count(";") != 1 or not stmt.endswith(";"):
        raise ValueError("snapshot SQL 必须为单条 SELECT 语句")
    if _FORBIDDEN_SNAPSHOT_SQL_RE.search(stmt):
        raise ValueError("snapshot SQL 含有禁用结构（SELECT */ORDER BY/OFFSET/IN/JOIN/UNION/日期范围）")
    dates = _EXACT_DATE_SQL_RE.findall(stmt)
    if dates != [day_checked]:
        raise ValueError(f"snapshot SQL 必须包含且仅包含精确单日条件 date = '{day_checked}'")
    if "source_event_time" not in stmt or "source_receive_time" not in stmt:
        raise ValueError("snapshot SQL 必须显式读取 source_event_time 与 source_receive_time")
    if re.search(r"\breceived_time\b", stmt, re.IGNORECASE):
        raise ValueError("l2.snapshot 接收时间列为 source_receive_time，严禁误用 received_time")
    if re.search(r"\bcode\s*>=", stmt, re.IGNORECASE) is None or re.search(r"\bcode\s*<=", stmt, re.IGNORECASE) is None:
        raise ValueError("snapshot SQL 必须使用 code 范围条件分页")


def _extract_snapshot_rows_from_tsv(
    raw_bytes: bytes,
    target_codes: set[str],
    day_midnight_ns: int,
) -> tuple[dict[str, list[BookSnapshotState]], int, int]:
    """用 4 线程 PyArrow 解析完整 l2.snapshot 有界页并按股构建因果快照列表。"""
    if not raw_bytes:
        return {}, 0, 0
    import pyarrow as pa
    import pyarrow.csv as pacsv

    col_types: dict[str, Any] = {
        "code": pa.string(),
        "source_event_time": pa.timestamp("ns"),
        "source_receive_time": pa.timestamp("ns"),
    }
    for col in SNAPSHOT_PROJECTION_COLS[3:]:
        col_types[col] = pa.float64()

    tbl = pacsv.read_csv(
        pa.BufferReader(raw_bytes),
        read_options=pacsv.ReadOptions(
            column_names=list(SNAPSHOT_PROJECTION_COLS),
            block_size=4 << 20,
            use_threads=True,
        ),
        parse_options=pacsv.ParseOptions(delimiter="\t"),
        convert_options=pacsv.ConvertOptions(
            column_types=col_types,
            null_values=[r"\N", "NULL", ""],
            strings_can_be_null=True,
        ),
    )
    read_rows = int(tbl.num_rows)
    if read_rows == 0:
        return {}, 0, 0

    codes_raw = tbl["code"].to_pylist()
    keep_idx: list[int] = []
    keep_codes: list[str] = []
    for i, c_val in enumerate(codes_raw):
        if c_val is None:
            continue
        cs = str(c_val).strip().zfill(6)
        if cs in target_codes:
            keep_idx.append(i)
            keep_codes.append(cs)
    retained = len(keep_idx)
    if retained == 0:
        return {}, read_rows, 0

    idx_arr = np.asarray(keep_idx, dtype=np.int64)
    # Doris DATETIME 为 naive 北京时间裸值，禁止再做 UTC->上海转换
    e_ns_all = tbl["source_event_time"].to_numpy(zero_copy_only=False).astype("datetime64[ns]")
    r_ns_all = tbl["source_receive_time"].to_numpy(zero_copy_only=False).astype("datetime64[ns]")
    e_valid = ~np.isnat(e_ns_all[idx_arr])
    r_valid = ~np.isnat(r_ns_all[idx_arr])
    e_ns = e_ns_all[idx_arr].astype(np.int64) - day_midnight_ns
    r_ns = r_ns_all[idx_arr].astype(np.int64) - day_midnight_ns

    bp = np.column_stack([tbl[f"bid_price_{k}"].to_numpy(zero_copy_only=False).astype(np.float64)[idx_arr] for k in range(1, 11)])
    ap = np.column_stack([tbl[f"ask_price_{k}"].to_numpy(zero_copy_only=False).astype(np.float64)[idx_arr] for k in range(1, 11)])
    bq = np.column_stack([tbl[f"bid_qty_{k}"].to_numpy(zero_copy_only=False).astype(np.float64)[idx_arr] for k in range(1, 11)])
    aq = np.column_stack([tbl[f"ask_qty_{k}"].to_numpy(zero_copy_only=False).astype(np.float64)[idx_arr] for k in range(1, 11)])

    by_code_map: dict[str, dict[int, BookSnapshotState]] = defaultdict(dict)
    for row_i in range(retained):
        if not (e_valid[row_i] and r_valid[row_i]):
            continue
        ev_t = int(e_ns[row_i])
        rc_t = int(r_ns[row_i])
        if not (0 <= ev_t < PM_AUCTION_NS and 0 <= rc_t < DAY):
            continue
        bids: list[tuple[float, int]] = []
        for k in range(10):
            px_v = float(bp[row_i, k])
            qt_v = float(bq[row_i, k])
            if not (math.isfinite(px_v) and math.isfinite(qt_v) and px_v > 0.0 and qt_v > 0.0):
                break
            bids.append((px_v, int(round(qt_v))))
        asks: list[tuple[float, int]] = []
        for k in range(10):
            px_v = float(ap[row_i, k])
            qt_v = float(aq[row_i, k])
            if not (math.isfinite(px_v) and math.isfinite(qt_v) and px_v > 0.0 and qt_v > 0.0):
                break
            asks.append((px_v, int(round(qt_v))))

        sn = BookSnapshotState(
            event_time_ns=ev_t,
            receive_time_ns=rc_t,
            bid_levels=tuple(bids),
            ask_levels=tuple(asks),
            halted=False,
        )
        c_dict = by_code_map[keep_codes[row_i]]
        prev = c_dict.get(ev_t)
        if prev is None or rc_t < prev.receive_time_ns:
            c_dict[ev_t] = sn

    out: dict[str, list[BookSnapshotState]] = {
        c: sorted(d.values(), key=lambda s: (s.event_time_ns, s.receive_time_ns))
        for c, d in by_code_map.items()
    }
    return out, read_rows, retained


def load_bounded_snapshot_day(
    day: str,
    codes: Sequence[str],
    intervals: Sequence[tuple[str, str]],
    *,
    arrow_threads: int = 4,
    max_bytes: int = 64 << 20,
    max_rows: int = 1_000_000,
    timeout_s: float = 120.0,
    max_gap: int = 40,
    max_page_codes: int = 20,
) -> tuple[dict[str, list[BookSnapshotState]], dict[str, Any]]:
    """受共享 account_sql(2) 锁、100万行/64MiB 页预算二分与交易保护窗保护的 l2.snapshot 单日窄窗读取。"""
    import pyarrow as pa
    from sirui_trading_window import ActiveTimer
    from snapshot.account_sql import account_sql_limit, query_slot
    from snapshot.bounded_page_io import PageBudgetExceeded, seconds_until_page_allowed
    from snapshot.io import (
        DorisQueryError,
        _StderrDrain,
        _mysql_command,
        _process_running,
        _safe_diagnostic,
        _terminate_process,
        _wait_process,
    )
    from snapshot.paths import DB_LOGIN_PATH, DB_NAME

    day_checked = validate_iso_date(day)
    if day_checked > WARMUP_CUTOFF_DATE:
        raise CatalogBoundaryError(f"预热期 snapshot 读取越界: {day_checked}")

    pa.set_cpu_count(max(1, int(arrow_threads)))
    day_midnight_ns = int(pd.Timestamp(day_checked).value)
    pages = build_compact_code_pages(codes, max_gap=max_gap, max_page_codes=max_page_codes)
    if not pages:
        return {}, {
            "query_count": 0, "splits": 0, "read_rows": 0, "retained_rows": 0,
            "bytes_read": 0, "max_query_rows": 0, "max_query_bytes": 0, "wall_seconds": 0.0,
        }

    t0 = time.perf_counter()
    lock = threading.Lock()
    stats = {
        "query_count": 0,
        "splits": 0,
        "read_rows": 0,
        "retained_rows": 0,
        "bytes_read": 0,
        "max_query_rows": 0,
        "max_query_bytes": 0,
    }

    def _query_one_raw(lo: str, hi: str, sub_intervals: Sequence[tuple[str, str]]) -> bytes:
        sql = build_snapshot_code_range_sql(day_checked, lo, hi, sub_intervals)
        with query_slot():
            while (remaining := seconds_until_page_allowed(timeout_s)) > 0:
                time.sleep(min(60.0, remaining))
            proc = subprocess.Popen(
                _mysql_command(login_path=DB_LOGIN_PATH, database=DB_NAME),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
            if proc.stdin is None or proc.stdout is None or proc.stderr is None:
                _terminate_process(proc)
                raise DorisQueryError("mysql 子进程未暴露完整管道")
            stderr = _StderrDrain(proc.stderr)
            stderr.start()
            expired = threading.Event()

            def _abort() -> None:
                expired.set()
                if _process_running(proc):
                    proc.kill()

            timer = ActiveTimer(timeout_s, _abort)
            timer.daemon = True
            timer.start()
            chunks: list[bytes] = []
            total_b = 0
            total_lines = 0
            last_byte = b""
            completed = False
            try:
                proc.stdin.write((sql + "\n").encode("utf-8"))
                proc.stdin.close()
                while True:
                    chunk = proc.stdout.read(1 << 20)
                    if not chunk:
                        break
                    total_b += len(chunk)
                    total_lines += chunk.count(b"\n")
                    last_byte = chunk[-1:]
                    rows_now = total_lines + int(bool(total_b) and last_byte != b"\n")
                    if total_b > max_bytes or rows_now > max_rows:
                        raise PageBudgetExceeded("l2.snapshot 页超出 64 MiB 或 100 万行预算")
                    chunks.append(chunk)
                completed = True
            finally:
                timer.cancel()
                if not completed and _process_running(proc):
                    _terminate_process(proc)
                try:
                    proc.stdout.close()
                except Exception:  # noqa: BLE001
                    pass
                rc = _wait_process(proc)
                stderr.join()
                rows_final = total_lines + int(bool(total_b) and last_byte != b"\n")
                with lock:
                    stats["query_count"] += 1
                    stats["bytes_read"] += total_b
                    if completed and rc == 0:
                        stats["max_query_rows"] = max(stats["max_query_rows"], rows_final)
                        stats["max_query_bytes"] = max(stats["max_query_bytes"], total_b)
                if expired.is_set():
                    raise DorisQueryError("l2.snapshot 查询超出 120s 超时预算")
                if completed and rc != 0:
                    raise DorisQueryError(_safe_diagnostic(stderr.text()))
        return b"".join(chunks)

    def _fetch_page(page: tuple[str, ...], sub_intervals: Sequence[tuple[str, str]]) -> dict[str, list[BookSnapshotState]]:
        try:
            raw = _query_one_raw(page[0], page[-1], sub_intervals)
        except PageBudgetExceeded:
            with lock:
                stats["splits"] += 1
            if len(page) > 1:
                mid = len(page) // 2
                left = _fetch_page(page[:mid], sub_intervals)
                right = _fetch_page(page[mid:], sub_intervals)
                left.update(right)
                return left
            if len(sub_intervals) > 1:
                mid = len(sub_intervals) // 2
                merged = _fetch_page(page, sub_intervals[:mid])
                for c_k, s_list in _fetch_page(page, sub_intervals[mid:]).items():
                    merged.setdefault(c_k, []).extend(s_list)
                for c_k in merged:
                    merged[c_k].sort(key=lambda s: (s.event_time_ns, s.receive_time_ns))
                return merged
            raise
        parsed, r_cnt, k_cnt = _extract_snapshot_rows_from_tsv(raw, set(page), day_midnight_ns)
        with lock:
            stats["read_rows"] += r_cnt
            stats["retained_rows"] += k_cnt
        return parsed

    eff_workers = max(1, min(2, int(account_sql_limit())))
    all_snaps: dict[str, list[BookSnapshotState]] = {}
    with ThreadPoolExecutor(max_workers=eff_workers, thread_name_prefix="doris-snap-cal") as pool:
        futs = [pool.submit(_fetch_page, p, intervals) for p in pages]
        for fut in futs:
            for c_k, s_list in fut.result().items():
                if c_k in all_snaps:
                    by_e = {s.event_time_ns: s for s in all_snaps[c_k]}
                    for s in s_list:
                        prev = by_e.get(s.event_time_ns)
                        if prev is None or s.receive_time_ns < prev.receive_time_ns:
                            by_e[s.event_time_ns] = s
                    all_snaps[c_k] = sorted(by_e.values(), key=lambda s: (s.event_time_ns, s.receive_time_ns))
                else:
                    all_snaps[c_k] = s_list

    stats["wall_seconds"] = time.perf_counter() - t0
    return all_snaps, stats


def _list_warmup_days(store: Any) -> list[str]:
    xshe_keys, _, xshe_ok = store.list_level(XSHE_PANEL_PREFIX, limit=1000)
    xshg_keys, _, xshg_ok = store.list_level(XSHG_PANEL_PREFIX, limit=1000)
    if not (xshe_ok and xshg_ok):
        raise RuntimeError("S3 预热期面板列举未完整返回")
    xshe_days = {
        k.rsplit("/", 1)[-1][:-8]
        for k in xshe_keys
        if k.endswith(".parquet") and k.rsplit("/", 1)[-1][:-8] <= WARMUP_CUTOFF_DATE
    }
    xshg_days = {
        k.rsplit("/", 1)[-1][:-8]
        for k in xshg_keys
        if k.endswith(".parquet") and k.rsplit("/", 1)[-1][:-8] <= WARMUP_CUTOFF_DATE
    }
    inter = sorted(xshe_days & xshg_days)
    norm, _ = validate_warmup_calibration_dates(inter)
    return norm


def select_stratified_warmup_dates(
    store: Any,
    *,
    n_days: int = 12,
    max_workers: int = 8,
) -> tuple[list[SelectedWarmupDay], list[str]]:
    """从 <=2024-06-28 预热期 117 日中按深市 panel_v2 日波动率三等分确定性抽取代表日。"""
    if n_days < 3 or n_days % 3 != 0:
        raise ValueError(f"n_days 必须为 >=3 且可被 3 整除的整数: {n_days}")
    all_warmup = _list_warmup_days(store)
    if len(all_warmup) < n_days + 2:
        raise RuntimeError(f"预热期交集交易日不足: {len(all_warmup)}")

    # 排除首尾日以保证每个入选日 D 均具备 D-1 (>=2024-01-02) 与 D+1 (<=2024-06-28)
    cat = DevSealedCatalog(max_date=WARMUP_CUTOFF_DATE)
    idx_by_day = {d: i for i, d in enumerate(all_warmup)}
    candidates = all_warmup[1:-1]

    def _day_vol(d: str) -> tuple[str, float]:
        key = f"{XSHE_PANEL_PREFIX}{d}.parquet"
        raw = store.get(key)
        if raw is None:
            raise FileNotFoundError(f"缺失预热日深市面板: {key}")
        tbl = cat.read_parquet_bytes(
            raw,
            columns=["date", "trigger_kind", "ret_5m_bp"],
            has_verified_partition_bound=False,
            source_label=key,
            date_col="date",
        )
        tk = tbl["trigger_kind"].to_numpy(zero_copy_only=False)
        r5 = tbl["ret_5m_bp"].to_numpy(zero_copy_only=False).astype(np.float64)
        mask = (tk == 0) & np.isfinite(r5)
        if not np.any(mask):
            return d, 0.0
        return d, float(np.median(np.abs(r5[mask])))

    with ThreadPoolExecutor(max_workers=max(1, min(8, max_workers))) as pool:
        vols = list(pool.map(_day_vol, candidates))

    vols_sorted = sorted(vols, key=lambda x: (x[1], x[0]))
    m = len(vols_sorted)
    t1 = m // 3
    t2 = (2 * m) // 3
    buckets = (
        ("low", sorted(vols_sorted[:t1], key=lambda x: x[0])),
        ("mid", sorted(vols_sorted[t1:t2], key=lambda x: x[0])),
        ("high", sorted(vols_sorted[t2:], key=lambda x: x[0])),
    )
    per_b = n_days // 3
    selected: list[SelectedWarmupDay] = []
    for regime, b_items in buckets:
        n_b = len(b_items)
        for i in range(per_b):
            pos = min(n_b - 1, int((i + 0.5) * n_b / per_b))
            d_sel, v_sel = b_items[pos]
            di = idx_by_day[d_sel]
            selected.append(
                SelectedWarmupDay(
                    date=d_sel,
                    prev_date=all_warmup[di - 1],
                    next_date=all_warmup[di + 1],
                    vol_regime=regime,
                    median_abs_ret_5m_bp=v_sel,
                )
            )
    selected.sort(key=lambda x: x.date)
    validate_warmup_calibration_dates([x.date for x in selected] + [x.prev_date for x in selected] + [x.next_date for x in selected])
    return selected, all_warmup


def load_warmup_index_pools(store: Any, target_days: Sequence[str]) -> dict[str, dict[str, str]]:
    """加载严格 <= D-1 月末快照的原生指数池（csi300 > csi500 > csi1000 > csi2000 > other）。"""
    norm_days, _ = validate_warmup_calibration_dates(target_days)
    man_raw = store.get(INDEX_COMP_PREFIX + "manifest.json")
    if man_raw is None or sha256(man_raw).hexdigest() != INDEX_COMP_MANIFEST_SHA:
        raise RuntimeError("指数成分 manifest 校验失败")
    manifest = json.loads(man_raw)

    extra_raw = store.get(PRIOR_300_2000_KEY)
    if extra_raw is None or sha256(extra_raw).hexdigest() != PRIOR_300_2000_SHA:
        raise RuntimeError("prior_300_2000_dev.json 校验失败")
    extra = json.loads(extra_raw)

    available = sorted(d for d in manifest["dates"] if d <= WARMUP_CUTOFF_DATE)
    stamp_by_day: dict[str, str] = {}
    for d in norm_days:
        before = (date_type.fromisoformat(d) - timedelta(days=1)).isoformat()
        cands = [s for s in available if s < before and s[:7] < d[:7]]
        if not cands:
            raise RuntimeError(f"日期 {d} 缺少前置月度指数成分快照")
        stamp = max(cands)
        if stamp not in extra["sets"]:
            raise RuntimeError(f"prior_300_2000_dev.json 缺少月度快照 {stamp}")
        stamp_by_day[d] = stamp

    wanted_stamps = sorted(set(stamp_by_day.values()))
    sets_by_stamp: dict[str, dict[str, list[str]]] = {
        s: {
            "csi300": list(extra["sets"][s].get("csi300", ())),
            "csi2000": list(extra["sets"][s].get("csi2000", ())),
        }
        for s in wanted_stamps
    }
    cat = DevSealedCatalog(max_date=WARMUP_CUTOFF_DATE)
    for f_entry in manifest["files"]:
        rel = str(f_entry["path"])
        if not (rel.startswith("index_components/") and rel.endswith(".parquet")):
            continue
        match = re.search(r"__(\d{4}-\d\d-\d\d)_(\d{4}-\d\d-\d\d)\.parquet$", rel)
        if not match or match[1] != match[2]:
            continue
        stamp = match[1]
        if stamp not in sets_by_stamp:
            continue
        key = INDEX_COMP_PREFIX + rel
        raw = store.get(key)
        if raw is None or sha256(raw).hexdigest() != f_entry["sha256"]:
            raise RuntimeError(f"指数成分分片 SHA 校验失败: {key}")
        tbl = cat.read_parquet_bytes(
            raw,
            columns=["date", "code", "index_code"],
            has_verified_partition_bound=False,
            source_label=key,
            date_col="date",
        )
        data = tbl.to_pydict()
        idx_ids = set(str(x) for x in data["index_code"])
        if len(idx_ids) != 1:
            raise RuntimeError(f"指数成分分片含多个 index_code: {idx_ids}")
        pk = INDEX_CODE_TO_POOL.get(next(iter(idx_ids)))
        if pk is not None:
            sets_by_stamp[stamp][pk] = [str(c) for c in data["code"]]

    def _to_code_map(s_dict: Mapping[str, Sequence[str]]) -> dict[str, str]:
        cmap: dict[str, str] = {}
        # 优先级：csi300 > csi500 > csi1000 > csi2000 > other
        for pk in ("csi2000", "csi1000", "csi500", "csi300"):
            for raw_c in s_dict.get(pk, ()):
                c6 = str(raw_c).strip().split(".", 1)[0].zfill(6)
                if _SIX_DIGIT_RE.fullmatch(c6):
                    cmap[c6] = pk
        return cmap

    maps_by_stamp = {s: _to_code_map(v) for s, v in sets_by_stamp.items()}
    return {d: maps_by_stamp[stamp_by_day[d]] for d in norm_days}


def _code_to_market_board(code: str) -> tuple[str, str] | None:
    if code.startswith("00"):
        return "XSHE", "00"
    if code.startswith(("300", "301")):
        return "XSHE", "300"
    if code.startswith("60"):
        return "XSHG", "60"
    if code.startswith("688"):
        return "XSHG", "688"
    return None


def select_stratified_stocks_for_day(
    store: Any,
    day_info: SelectedWarmupDay,
    pool_map: Mapping[str, str],
    *,
    stocks_per_stratum: int = 10,
) -> tuple[list[StratifiedStock], dict[str, int]]:
    """严格用 D-1 封存面板按 4 板块 × 5 池分层确定性选取活跃股，并因果标注自定义波动×深度篮子。"""
    if day_info.prev_date > WARMUP_CUTOFF_DATE or day_info.date > WARMUP_CUTOFF_DATE:
        raise CatalogBoundaryError("股票抽样越过预热期上界")

    cat = DevSealedCatalog(max_date=WARMUP_CUTOFF_DATE)
    req_cols = [
        "date", "code", "trigger_kind", "state_flags",
        "turnover_3m_rmb", "ret_5m_bp", "pre_bid1", "pre_ask1",
    ]
    rows_stats: list[tuple[str, str, str, str, float, float, float]] = []

    for prefix in (XSHE_PANEL_PREFIX, XSHG_PANEL_PREFIX):
        key = f"{prefix}{day_info.prev_date}.parquet"
        raw = store.get(key)
        if raw is None:
            raise FileNotFoundError(f"缺少前置日封存面板: {key}")
        tbl = cat.read_parquet_bytes(
            raw,
            columns=req_cols,
            has_verified_partition_bound=False,
            source_label=key,
            date_col="date",
        )
        codes_col = tbl["code"].to_pylist()
        tk = tbl["trigger_kind"].to_numpy(zero_copy_only=False)
        sf = tbl["state_flags"].to_numpy(zero_copy_only=False)
        to3 = tbl["turnover_3m_rmb"].to_numpy(zero_copy_only=False).astype(np.float64)
        r5 = tbl["ret_5m_bp"].to_numpy(zero_copy_only=False).astype(np.float64)
        b1 = tbl["pre_bid1"].to_numpy(zero_copy_only=False).astype(np.float64)
        a1 = tbl["pre_ask1"].to_numpy(zero_copy_only=False).astype(np.float64)

        valid_mask = (
            (tk == 0)
            & ((sf & FLAG_BOOK_VALID) != 0)
            & ((sf & FLAG_IS_ST) == 0)
            & ((sf & FLAG_L1_HALTED) == 0)
            & np.isfinite(to3) & (to3 > 0.0)
            & np.isfinite(b1) & (b1 > 0.0)
            & np.isfinite(a1) & (a1 >= b1)
        )
        by_code_to: dict[str, list[float]] = defaultdict(list)
        by_code_r5: dict[str, list[float]] = defaultdict(list)
        for i in np.flatnonzero(valid_mask):
            c_raw = codes_col[int(i)]
            if c_raw is None:
                continue
            cs = str(c_raw).strip().split(".", 1)[0].zfill(6)
            if _code_to_market_board(cs) is None:
                continue
            by_code_to[cs].append(float(to3[int(i)]))
            rv = float(r5[int(i)])
            if math.isfinite(rv):
                by_code_r5[cs].append(abs(rv))

        for cs, to_list in by_code_to.items():
            mb = _code_to_market_board(cs)
            if mb is None:
                continue
            m_code, k_board = mb
            npool = pool_map.get(cs, "other")
            med_to = float(np.median(to_list))
            med_v = float(np.median(by_code_r5[cs])) if by_code_r5[cs] else 0.0
            score = med_v * math.sqrt(max(med_to, 1.0))
            rows_stats.append((cs, m_code, k_board, npool, med_to, med_v, score))

    if not rows_stats:
        raise RuntimeError(f"{day_info.prev_date} 无可用分层抽样候选股")

    scores = np.asarray([r[6] for r in rows_stats], dtype=np.float64)
    custom_thr = float(np.quantile(scores, 0.80))

    strata: dict[tuple[str, str, str], list[StratifiedStock]] = defaultdict(list)
    for cs, m_code, k_board, npool, med_to, med_v, score in rows_stats:
        strata[(m_code, k_board, npool)].append(
            StratifiedStock(
                code=cs,
                market=m_code,
                board=k_board,
                native_pool=npool,
                pool_slice=POOL_KEY_TO_SLICE[npool],
                prior_3m_turnover_med_rmb=med_to,
                prior_vol_bp=med_v,
                in_custom_basket=(score >= custom_thr),
            )
        )

    selected: list[StratifiedStock] = []
    strata_counts: dict[str, int] = {}
    board_map = {"00": "main", "300": "chinext", "60": "main", "688": "star"}
    for m_code, book_b in BOOK_MARKET_BOARDS:
        k_board = "60" if (m_code == "XSHG" and book_b == "main") else (
            "688" if m_code == "XSHG" else ("00" if book_b == "main" else "300")
        )
        for pk in BOOK_POOLS:
            cands = strata.get((m_code, k_board, pk), [])
            s_key = f"{m_code}.{board_map[k_board]}.{pk}"
            if not cands:
                strata_counts[s_key] = 0
                continue
            cands.sort(key=lambda x: (x.prior_3m_turnover_med_rmb, x.code))
            if len(cands) > stocks_per_stratum:
                # 仅从流动性前 60% 活跃股中等分位抽取，兼顾活跃度与覆盖广度
                lo_idx = int(len(cands) * 0.40)
                active_pool = cands[lo_idx:]
                if len(active_pool) < stocks_per_stratum:
                    active_pool = cands[-stocks_per_stratum:]
                picks = [
                    active_pool[min(len(active_pool) - 1, int((i + 0.5) * len(active_pool) / stocks_per_stratum))]
                    for i in range(stocks_per_stratum)
                ]
            else:
                picks = cands
            # 去重保持排序稳定
            seen_c: set[str] = set()
            uniq_picks: list[StratifiedStock] = []
            for p in picks:
                if p.code not in seen_c:
                    seen_c.add(p.code)
                    uniq_picks.append(p)
            selected.extend(uniq_picks)
            strata_counts[s_key] = len(uniq_picks)

    selected.sort(key=lambda x: x.code)
    return selected, strata_counts


def load_f5_fallback_quotes(
    store: Any,
    day_info: SelectedWarmupDay,
    selected_codes: set[str],
) -> dict[str, dict[str, tuple[float, float]]]:
    """从封存 D 14:56 与 D+1 09:31 (<=2024-06-28) 提取涨跌停锁死时真实因果 F5 兜底清算报价。"""
    cat = DevSealedCatalog(max_date=WARMUP_CUTOFF_DATE)
    out: dict[str, dict[str, tuple[float, float]]] = {}
    for target_d, cols, tag in (
        (day_info.date, ["date", "code", "close_1456_bid1", "close_1456_ask1"], "d_close"),
        (day_info.next_date, ["date", "code", "trigger_kind", "decision_at_ns", "pre_bid1", "pre_ask1"], "next_open"),
    ):
        if target_d > WARMUP_CUTOFF_DATE:
            raise CatalogBoundaryError(f"F5 回落日期越界: {target_d}")
        for prefix in (XSHE_PANEL_PREFIX, XSHG_PANEL_PREFIX):
            key = f"{prefix}{target_d}.parquet"
            raw = store.get(key)
            if raw is None:
                continue
            tbl = cat.read_parquet_bytes(
                raw,
                columns=cols,
                has_verified_partition_bound=False,
                source_label=key,
                date_col="date",
            )
            c_col = tbl["code"].to_pylist()
            if tag == "d_close":
                b_arr = tbl["close_1456_bid1"].to_numpy(zero_copy_only=False).astype(np.float64)
                a_arr = tbl["close_1456_ask1"].to_numpy(zero_copy_only=False).astype(np.float64)
                for i, c_raw in enumerate(c_col):
                    if c_raw is None:
                        continue
                    cs = str(c_raw).strip().split(".", 1)[0].zfill(6)
                    if cs not in selected_codes or cs in out and tag in out[cs]:
                        continue
                    bv, av = float(b_arr[i]), float(a_arr[i])
                    if (math.isfinite(bv) and bv > 0.0) or (math.isfinite(av) and av > 0.0):
                        out.setdefault(cs, {})[tag] = (bv if math.isfinite(bv) and bv > 0.0 else 0.0, av if math.isfinite(av) and av > 0.0 else 0.0)
            else:
                tk = tbl["trigger_kind"].to_numpy(zero_copy_only=False)
                dn = tbl["decision_at_ns"].to_numpy(zero_copy_only=False)
                b_arr = tbl["pre_bid1"].to_numpy(zero_copy_only=False).astype(np.float64)
                a_arr = tbl["pre_ask1"].to_numpy(zero_copy_only=False).astype(np.float64)
                for i in np.flatnonzero(tk == 0):
                    c_raw = c_col[int(i)]
                    if c_raw is None:
                        continue
                    cs = str(c_raw).strip().split(".", 1)[0].zfill(6)
                    if cs not in selected_codes:
                        continue
                    if cs in out and tag in out[cs]:
                        continue
                    if int(dn[int(i)]) > (9 * 3600 + 35 * 60) * SECOND_NS:
                        continue
                    bv, av = float(b_arr[int(i)]), float(a_arr[int(i)])
                    if (math.isfinite(bv) and bv > 0.0) or (math.isfinite(av) and av > 0.0):
                        out.setdefault(cs, {})[tag] = (bv if math.isfinite(bv) and bv > 0.0 else 0.0, av if math.isfinite(av) and av > 0.0 else 0.0)
    return out


def _resolve_f5_info(
    day_info: SelectedWarmupDay,
    entry_side: str,
    quotes: Mapping[str, tuple[float, float]] | None,
) -> F5SettlementInfo | None:
    if not quotes:
        return None
    for tag, s_date, s_clk in (
        ("d_close", day_info.date, (14 * 3600 + 56 * 60) * SECOND_NS),
        ("next_open", day_info.next_date, (9 * 3600 + 31 * 60) * SECOND_NS),
    ):
        pair = quotes.get(tag)
        if pair is None:
            continue
        bv, av = pair
        # 买先平仓卖出取买一（退化取卖一）；卖先平仓买入取卖一（退化取买一）
        px = (bv if bv > 0.0 else av) if entry_side == "buy" else (av if av > 0.0 else bv)
        if px > 0.0 and math.isfinite(px):
            return F5SettlementInfo(settle_px=float(px), settle_date=s_date, settle_clock_ns=s_clk)
    return None


def compute_causal_cond_state(
    pre_snaps: Sequence[BookSnapshotState],
    pre_snap: BookSnapshotState,
    *,
    q_own_shares: int,
    entry_side: str,
    tick_size: float = DEFAULT_TICK_SIZE_RMB,
) -> dict[str, float | int]:
    """严格用 <= t_place 的十档快照计算 R2 因果条件状态（不含任何未来信息）。"""
    b1 = pre_snap.valid_bid1()
    a1 = pre_snap.valid_ask1()
    if b1 is None or a1 is None:
        raise ValueError("pre_snap 缺少合法双边一档")
    bid1_px, bid1_qty = b1
    ask1_px, ask1_qty = a1
    mid = 0.5 * (bid1_px + ask1_px)
    spread_px = max(0.0, ask1_px - bid1_px)
    spread_bp = spread_px / mid * 1e4
    spread_ticks = spread_px / max(float(tick_size), 1e-9)

    l1_imb = (bid1_qty - ask1_qty) / float(bid1_qty + ask1_qty)
    b5_qty = sum(q for _, q in pre_snap.bid_levels[:5] if q > 0)
    a5_qty = sum(q for _, q in pre_snap.ask_levels[:5] if q > 0)
    l5_imb = (b5_qty - a5_qty) / float(max(b5_qty + a5_qty, 1))

    ofi_num = 0.0
    ofi_den = 0.0
    valid_series: list[BookSnapshotState] = [
        s for s in pre_snaps if s.valid_bid1() is not None and s.valid_ask1() is not None
    ]
    for prev_s, cur_s in zip(valid_series, valid_series[1:]):
        pb, pq_b = prev_s.valid_bid1()  # type: ignore[misc]
        pa_p, pq_a = prev_s.valid_ask1()  # type: ignore[misc]
        cb, cq_b = cur_s.valid_bid1()  # type: ignore[misc]
        ca, cq_a = cur_s.valid_ask1()  # type: ignore[misc]
        if cb > pb + _PX_EPS:
            bf = float(cq_b)
        elif abs(cb - pb) <= _PX_EPS:
            bf = float(cq_b - pq_b)
        else:
            bf = -float(pq_b)
        if ca < pa_p - _PX_EPS:
            af = float(cq_a)
        elif abs(ca - pa_p) <= _PX_EPS:
            af = float(cq_a - pq_a)
        else:
            af = -float(pq_a)
        ofi_num += bf - af
        ofi_den += abs(bf) + abs(af)
    ofi_60s = max(-1.0, min(1.0, ofi_num / max(ofi_den, 1.0))) if ofi_den > 0.0 else 0.0

    ret_60s_bp = 0.0
    if len(valid_series) >= 2:
        m0 = valid_series[0].mid_price()
        if m0 is not None and m0 > 0.0:
            ret_60s_bp = (mid - m0) / m0 * 1e4

    # 因果预测未来价格绝对漂移（bp）：买先平仓=卖（正漂移有利），卖先平仓=买（负漂移有利）
    pred_drift_bp = (
        0.50 * (l1_imb * spread_bp)
        + 0.35 * (l5_imb * spread_bp)
        + 0.30 * (ofi_60s * max(spread_bp, 5.0))
        + 0.15 * max(-30.0, min(30.0, ret_60s_bp))
    )
    q_ahead_init = ask1_qty if entry_side == "buy" else bid1_qty
    avail_ns = max(int(pre_snap.event_time_ns), int(pre_snap.receive_time_ns))
    return {
        "pred_drift_bp": float(pred_drift_bp),
        "queue_ahead_ratio": float(q_ahead_init) / float(max(q_own_shares, 1)),
        "ofi_60s": float(ofi_60s),
        "spread_ticks": float(spread_ticks),
        "available_at_ns": int(avail_ns),
    }


def _df_to_tick_events(
    order_df: pd.DataFrame,
    trade_df: pd.DataFrame,
    cancel_df: pd.DataFrame,
    day_midnight_ns: int,
) -> list[L2TickEvent]:
    """向量化转换单股 order/trade/cancel DataFrame 为按 (event_time_ns, seq, kind) 排序的 L2TickEvent。"""
    events: list[L2TickEvent] = []

    def _ts_to_ns(series: pd.Series) -> tuple[np.ndarray, np.ndarray]:
        arr = series.to_numpy(dtype="datetime64[ns]", copy=False)
        valid = ~np.isnat(arr)
        ns = arr.astype(np.int64) - day_midnight_ns
        return ns, valid

    if order_df is not None and not order_df.empty:
        ev_ns, ev_ok = _ts_to_ns(order_df["data_time"])
        rc_ns, rc_ok = _ts_to_ns(order_df["received_time"])
        ch = order_df["channel_no"].to_numpy(dtype=np.int64, copy=False)
        sq = order_df["seq"].to_numpy(dtype=np.int64, copy=False)
        px = order_df["price"].to_numpy(dtype=np.float64, copy=False)
        qt = order_df["qty"].to_numpy(dtype=np.int64, copy=False)
        oid = order_df["order_id"].to_numpy(dtype=np.int64, copy=False)
        sd_col = order_df["side"].tolist()
        ot_col = order_df["ord_type"].tolist()
        for i in range(len(order_df)):
            if not (ev_ok[i] and rc_ok[i]):
                continue
            s_raw = sd_col[i]
            s_ch = "B" if s_raw == "B" else ("S" if s_raw == "S" else "N")
            o_raw = ot_col[i]
            ot = "L" if o_raw == "L" else (str(o_raw).strip()[:1] if o_raw is not None and pd.notna(o_raw) else "?")
            pv = float(px[i])
            if not math.isfinite(pv):
                pv = 0.0
            events.append(
                L2TickEvent(
                    event_time_ns=int(ev_ns[i]),
                    receive_time_ns=int(rc_ns[i]),
                    kind="order",
                    channel_no=int(ch[i]),
                    seq=int(sq[i]),
                    price=pv,
                    qty=int(qt[i]),
                    side=s_ch,
                    order_id=int(oid[i]),
                    ord_type=ot,
                )
            )

    if trade_df is not None and not trade_df.empty:
        ev_ns, ev_ok = _ts_to_ns(trade_df["data_time"])
        rc_ns, rc_ok = _ts_to_ns(trade_df["received_time"])
        ch = trade_df["channel_no"].to_numpy(dtype=np.int64, copy=False)
        sq = trade_df["seq"].to_numpy(dtype=np.int64, copy=False)
        px = trade_df["price"].to_numpy(dtype=np.float64, copy=False)
        qt = trade_df["qty"].to_numpy(dtype=np.int64, copy=False)
        bid_id = trade_df["bid_id"].to_numpy(dtype=np.int64, copy=False)
        ask_id = trade_df["ask_id"].to_numpy(dtype=np.int64, copy=False)
        sd_col = trade_df["side"].tolist()
        for i in range(len(trade_df)):
            if not (ev_ok[i] and rc_ok[i]):
                continue
            s_raw = sd_col[i]
            s_ch = "B" if s_raw == "B" else ("S" if s_raw == "S" else "N")
            pv = float(px[i])
            if not math.isfinite(pv):
                continue
            events.append(
                L2TickEvent(
                    event_time_ns=int(ev_ns[i]),
                    receive_time_ns=int(rc_ns[i]),
                    kind="trade",
                    channel_no=int(ch[i]),
                    seq=int(sq[i]),
                    price=pv,
                    qty=int(qt[i]),
                    side=s_ch,
                    bid_id=int(bid_id[i]),
                    ask_id=int(ask_id[i]),
                )
            )

    if cancel_df is not None and not cancel_df.empty:
        ev_ns, ev_ok = _ts_to_ns(cancel_df["data_time"])
        rc_ns, rc_ok = _ts_to_ns(cancel_df["received_time"])
        ch = cancel_df["channel_no"].to_numpy(dtype=np.int64, copy=False)
        sq = cancel_df["seq"].to_numpy(dtype=np.int64, copy=False)
        qt = cancel_df["qty"].to_numpy(dtype=np.int64, copy=False)
        oid = cancel_df["order_id"].to_numpy(dtype=np.int64, copy=False)
        sd_col = cancel_df["side"].tolist()
        for i in range(len(cancel_df)):
            if not (ev_ok[i] and rc_ok[i]):
                continue
            s_raw = sd_col[i]
            s_ch = "B" if s_raw == "B" else ("S" if s_raw == "S" else "N")
            events.append(
                L2TickEvent(
                    event_time_ns=int(ev_ns[i]),
                    receive_time_ns=int(rc_ns[i]),
                    kind="cancel",
                    channel_no=int(ch[i]),
                    seq=int(sq[i]),
                    price=0.0,
                    qty=int(qt[i]),
                    side=s_ch,
                    order_id=int(oid[i]),
                )
            )

    events.sort(
        key=lambda e: (e.event_time_ns, e.seq, 0 if e.kind == "order" else (1 if e.kind == "trade" else 2))
    )
    return events


def run_warmup_doris_calibration(
    *,
    book_json_path: Path,
    out_json_path: Path,
    r7_report_json_path: Path | None = None,
    run_receipt_json_path: Path | None = None,
    explicit_dates: Sequence[str] | None = None,
    n_stratified_days: int = 12,
    speed_gate_2d: bool = False,
    stocks_per_stratum: int = 10,
    tau_seconds: int = 60,
    require_guard: bool = False,
    arrow_threads: int = 4,
    min_bin_obs: int = 10,
    ticket_buckets_rmb: Sequence[float] = TARGET_TICKET_BUCKETS_RMB,
    enable_stratified_phi: bool = False,
    phi_quantile: float = DEFAULT_PHI_QUANTILE,
    phi_clip_range: tuple[float, float] = DEFAULT_PHI_CLIP_RANGE,
    min_large_ticket_fill_ratio: float = 0.70,
    min_phi_cell_obs: int = 10,
) -> dict[str, Any]:
    """在 wenjie 上执行 <=2024-06-28 预热期实盘 Doris 逐笔分层标定并输出零证券代码 JSON。"""
    from research.t0_wave1_xshg.panel_runner import PayloadNativeS3, check_cgroup_zero_swap
    from snapshot.account_sql import account_sql_limit, configure_account_sql
    from snapshot.io import DataTimeInterval
    from snapshot.query_plan import QueryPlan, QueryTelemetry, iter_raw_day_by_code

    if tau_seconds not in (60, 120):
        raise ValueError(f"tau_seconds 必须为 60 或 120，实收: {tau_seconds}")

    guard_start: dict[str, int] | None = None
    if require_guard:
        guard_start = check_cgroup_zero_swap()

    # 强制对齐共享账户 Doris SQL 并发槽上限为 2
    cfg_res = configure_account_sql(2)
    eff_limit = account_sql_limit()
    if eff_limit != 2:
        raise RuntimeError(f"account_sql_limit 必须严格为 2，实得: {eff_limit}")

    t_total0 = time.perf_counter()
    store = PayloadNativeS3("wenjie")
    selected_all, all_warmup_days = select_stratified_warmup_dates(store, n_days=n_stratified_days)

    if explicit_dates:
        norm_explicit, _ = validate_warmup_calibration_dates(explicit_dates)
        by_sel = {x.date: x for x in selected_all}
        idx_map = {d: i for i, d in enumerate(all_warmup_days)}
        chosen_days: list[SelectedWarmupDay] = []
        for d in norm_explicit:
            if d in by_sel:
                chosen_days.append(by_sel[d])
            else:
                di = idx_map[d]
                prev_d = all_warmup_days[max(0, di - 1)]
                next_d = all_warmup_days[min(len(all_warmup_days) - 1, di + 1)]
                chosen_days.append(SelectedWarmupDay(d, prev_d, next_d, "explicit", 0.0))
    elif speed_gate_2d:
        first_high = next(x for x in selected_all if x.vol_regime == "high")
        first_low = next(x for x in selected_all if x.vol_regime == "low")
        chosen_days = sorted([first_low, first_high], key=lambda x: x.date)
    else:
        chosen_days = list(selected_all)

    validate_warmup_calibration_dates(
        [x.date for x in chosen_days] + [x.prev_date for x in chosen_days] + [x.next_date for x in chosen_days]
    )
    pool_maps_by_day = load_warmup_index_pools(store, [x.date for x in chosen_days])
    window_specs = parse_exit_window_specs()

    all_records: list[MakerExitReplayRecord] = []
    all_phi_obs: list[PhiObservation] = []
    lot_tel = LotRejectTelemetry()
    day_summaries: list[dict[str, Any]] = []
    skip_counters: dict[str, int] = defaultdict(int)

    tot_snap_queries = 0
    tot_snap_splits = 0
    tot_snap_read_rows = 0
    tot_snap_bytes = 0
    tot_otc_queries = 0
    tot_otc_read_rows = 0
    tot_otc_bytes = 0
    max_q_rows = 0
    max_q_bytes = 0

    for day_info in chosen_days:
        d = day_info.date
        t_d0 = time.perf_counter()
        day_midnight_ns = int(pd.Timestamp(d).value)
        stocks, strata_counts = select_stratified_stocks_for_day(
            store,
            day_info,
            pool_maps_by_day[d],
            stocks_per_stratum=stocks_per_stratum,
        )
        stock_by_code = {s.code: s for s in stocks}
        sorted_codes = sorted(stock_by_code.keys())
        f5_quotes_by_code = load_f5_fallback_quotes(store, day_info, set(sorted_codes))

        ord_iv_str, tc_iv_str, snap_iv_str = build_window_intervals(d, window_specs, tau_seconds)
        snaps_by_code, snap_stats = load_bounded_snapshot_day(
            d,
            sorted_codes,
            snap_iv_str,
            arrow_threads=arrow_threads,
            max_gap=40,
            max_page_codes=20,
        )
        tot_snap_queries += int(snap_stats["query_count"])
        tot_snap_splits += int(snap_stats["splits"])
        tot_snap_read_rows += int(snap_stats["read_rows"])
        tot_snap_bytes += int(snap_stats["bytes_read"])
        max_q_rows = max(max_q_rows, int(snap_stats["max_query_rows"]))
        max_q_bytes = max(max_q_bytes, int(snap_stats["max_query_bytes"]))

        plan = QueryPlan.for_research(
            d,
            tuple(sorted_codes),
            tables=("order", "trade", "cancel"),
            columns_by_table={
                "order": ("seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side", "order_id", "ord_type"),
                "trade": ("seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side", "bid_id", "ask_id"),
                "cancel": ("seq", "channel_no", "code", "qty", "data_time", "received_time", "side", "order_id"),
            },
            data_time_intervals_by_table={
                "order": tuple(DataTimeInterval(s, e) for s, e in ord_iv_str),
                "trade": tuple(DataTimeInterval(s, e) for s, e in tc_iv_str),
                "cancel": tuple(DataTimeInterval(s, e) for s, e in tc_iv_str),
            },
            code_range_page_size=20,
            adaptive_page_size=True,
            code_range_max_gap=80,
        )

        day_otc_tel: list[QueryTelemetry] = []
        day_rec_count = 0
        day_skip_count = 0
        t_otc0 = time.perf_counter()

        for stock_frames in iter_raw_day_by_code(
            plan,
            arrow_threads=arrow_threads,
            telemetry_sink=day_otc_tel.append,
        ):
            code = stock_frames.code
            st_meta = stock_by_code.get(code)
            stock_snaps = snaps_by_code.pop(code, None)
            if st_meta is None or not stock_snaps:
                skip_counters["missing_snapshot_stock"] += 1
                day_skip_count += 1
                continue

            snap_times = [s.event_time_ns for s in stock_snaps]
            events = _df_to_tick_events(
                stock_frames.order, stock_frames.trade, stock_frames.cancel, day_midnight_ns
            )
            ev_times = [e.event_time_ns for e in events]
            f5_quotes = f5_quotes_by_code.get(code)

            if enable_stratified_phi:
                all_phi_obs.extend(
                    extract_phi_observations_for_stock(
                        d,
                        st_meta.board,
                        stock_snaps,
                        window_specs,
                        tau_seconds,
                        clip_range=phi_clip_range,
                    )
                )

            for w in window_specs:
                t_place_ns = (w.t_exit_s - int(tau_seconds)) * SECOND_NS
                t_exit_ns = w.t_exit_ns
                if t_place_ns < 0 or t_place_ns >= t_exit_ns or t_exit_ns >= PM_AUCTION_NS:
                    skip_counters["window_bounds"] += 1
                    continue

                # pre_place_snapshot: 严格因果 max(e, r) <= t_place_ns
                p_end = bisect_right(snap_times, t_place_ns)
                pre_snap: BookSnapshotState | None = None
                for idx in range(p_end - 1, -1, -1):
                    cand = stock_snaps[idx]
                    if t_place_ns - cand.event_time_ns > _PRE_SNAP_LOOKBACK_S * SECOND_NS:
                        break
                    if max(cand.event_time_ns, cand.receive_time_ns) <= t_place_ns:
                        pre_snap = cand
                        break
                if pre_snap is None or pre_snap.mid_price() is None:
                    skip_counters["missing_pre_snap"] += 1
                    day_skip_count += 1
                    continue

                t_lo = bisect_left(snap_times, t_exit_ns - _PRE_SNAP_LOOKBACK_S * SECOND_NS)
                t_hi = bisect_right(snap_times, t_exit_ns)
                t_snap = stock_snaps[t_hi - 1] if (t_hi > t_lo) else None
                if t_snap is None:
                    skip_counters["missing_T_snap"] += 1
                    day_skip_count += 1
                    continue

                t3_target = t_exit_ns + _TIMEOUT_SWEEP_LAG_S * SECOND_NS
                t3_lo = bisect_left(snap_times, t3_target)
                t3_hi = bisect_right(snap_times, min(PM_AUCTION_NS - 1, t_exit_ns + _SNAP_POST_TIMEOUT_S * SECOND_NS))
                t3_snap = stock_snaps[t3_lo] if (t3_lo < t3_hi) else None
                if t3_snap is None:
                    skip_counters["missing_T3_snap"] += 1
                    day_skip_count += 1
                    continue

                pre_cond_lo = bisect_left(snap_times, max(0, t_place_ns - _SNAP_PRE_COND_LOOKBACK_S * SECOND_NS))
                pre_cond_snaps = stock_snaps[pre_cond_lo:p_end]
                inter_lo = bisect_right(snap_times, t_place_ns + DEFAULT_SEND_LAT_NS)
                inter_hi = bisect_right(snap_times, t_exit_ns)
                inter_snaps = stock_snaps[inter_lo:inter_hi]

                # 逐笔起点硬覆盖 <= t_snap (B-1)
                ev_start_ns = min(pre_snap.event_time_ns, t_place_ns - _PRE_ORDER_LOOKBACK_S * SECOND_NS)
                e_lo = bisect_left(ev_times, max(0, ev_start_ns))
                e_hi = bisect_right(ev_times, t_exit_ns)
                win_events = events[e_lo:e_hi]

                ref_mid = float(pre_snap.mid_price())  # type: ignore[arg-type]
                for entry_side in ("buy", "sell"):
                    opp_levels = pre_snap.ask_levels if entry_side == "buy" else pre_snap.bid_levels
                    opp_depth_rmb = sum(px * qty for px, qty in opp_levels[:10] if px > 0.0 and qty > 0)
                    f5_info = _resolve_f5_info(day_info, entry_side, f5_quotes)

                    for ticket_rmb in ticket_buckets_rmb:
                        sizing = size_sliced_t0_order(
                            board=st_meta.board,
                            market=st_meta.market,
                            side=entry_side,
                            ref_price=ref_mid,
                            target_ticket_rmb=float(ticket_rmb),
                            prior_20d_3m_turnover_med_rmb=st_meta.prior_3m_turnover_med_rmb,
                            pre_opp_l2_depth_rmb=opp_depth_rmb,
                            min_notional_mode="auto",
                        )
                        lot_tel.record(st_meta.pool_slice, sizing)
                        if st_meta.pool_slice in ("CSI500", "CSI1000"):
                            lot_tel.record("CSI1800", sizing)
                        if st_meta.in_custom_basket:
                            lot_tel.record("CUSTOM_VOL_DEPTH_TOP_BASKET", sizing)

                        if sizing.shares <= 0:
                            skip_counters["sizing_rejected"] += 1
                            continue
                        if (
                            float(ticket_rmb) > 100_000.0
                            and sizing.planned_notional_rmb < float(min_large_ticket_fill_ratio) * float(ticket_rmb)
                        ):
                            skip_counters["large_ticket_liquidity_capped"] += 1
                            continue

                        try:
                            cs = compute_causal_cond_state(
                                pre_cond_snaps,
                                pre_snap,
                                q_own_shares=int(sizing.shares),
                                entry_side=entry_side,
                                tick_size=DEFAULT_TICK_SIZE_RMB,
                            )
                            rec = replay_maker_exit_window(
                                date=d,
                                market=st_meta.market,
                                board=st_meta.board,
                                pool_slice=st_meta.pool_slice,
                                slot_idx=w.slot_idx,
                                horizon=w.horizon,
                                entry_side=entry_side,
                                q_own_shares=int(sizing.shares),
                                t_place_ns=t_place_ns,
                                t_exit_ns=t_exit_ns,
                                send_lat_ns=DEFAULT_SEND_LAT_NS,
                                pre_place_snapshot=pre_snap,
                                horizon_T_snapshot=t_snap,
                                timeout_sweep_snapshot=t3_snap,
                                events=win_events,
                                cond_state=cs,
                                intermediate_snapshots=inter_snaps,
                                f5_settlement=f5_info,
                                timeout_sweep_lag_ns=_TIMEOUT_SWEEP_LAG_S * SECOND_NS,
                                ticket_rmb=float(ticket_rmb),
                                native_pool=st_meta.native_pool,
                                in_custom_basket=st_meta.in_custom_basket,
                            )
                            all_records.append(rec)
                            day_rec_count += 1
                        except ValueError:
                            skip_counters["replay_value_error"] += 1
                            day_skip_count += 1

        snaps_by_code.clear()
        day_otc_wall = time.perf_counter() - t_otc0
        d_otc_q = sum(int(t.query_count) for t in day_otc_tel)
        d_otc_r = sum(int(t.read_rows) for t in day_otc_tel)
        d_otc_b = sum(int(t.bytes_read) for t in day_otc_tel)
        tot_otc_queries += d_otc_q
        tot_otc_read_rows += d_otc_r
        tot_otc_bytes += d_otc_b
        for t in day_otc_tel:
            max_q_rows = max(max_q_rows, int(t.max_completed_query_rows))
            max_q_bytes = max(max_q_bytes, int(t.max_completed_query_bytes))

        day_wall = time.perf_counter() - t_d0
        rss_mib = psutil.Process(os.getpid()).memory_info().rss / float(1024 * 1024)
        ds = {
            "date": d,
            "vol_regime": day_info.vol_regime,
            "stocks_selected": len(stocks),
            "strata_nonempty_count": sum(1 for v in strata_counts.values() if v > 0),
            "strata_counts": strata_counts,
            "snap_queries": int(snap_stats["query_count"]),
            "snap_splits": int(snap_stats["splits"]),
            "snap_read_rows": int(snap_stats["read_rows"]),
            "snap_wall_seconds": float(snap_stats["wall_seconds"]),
            "otc_queries": d_otc_q,
            "otc_read_rows": d_otc_r,
            "otc_wall_seconds": float(day_otc_wall),
            "replay_records": day_rec_count,
            "skipped_events": day_skip_count,
            "day_wall_seconds": float(day_wall),
            "rss_mib": float(rss_mib),
        }
        day_summaries.append(ds)
        print(
            json.dumps({"progress_day": d, "vol_regime": day_info.vol_regime, "records": day_rec_count,
                        "snap_q": ds["snap_queries"], "otc_q": d_otc_q, "wall_s": round(day_wall, 2),
                        "rss_mib": round(rss_mib, 1)}, ensure_ascii=False),
            flush=True,
        )

    if not all_records:
        raise RuntimeError("实盘 Doris 预热标定未产出任何有效回放记录")

    total_wall_s = time.perf_counter() - t_total0
    guard_end: dict[str, int] | None = check_cgroup_zero_swap() if require_guard else None
    cal_meta = {
        "host_alias": "sirui-server-wenjie",
        "account_sql_limit": int(eff_limit),
        "account_sql_config_schema": str(cfg_res.get("schema", "")),
        "tau_seconds": int(tau_seconds),
        "stocks_per_stratum": int(stocks_per_stratum),
        "ticket_buckets_rmb": [float(x) for x in ticket_buckets_rmb],
        "exit_window_specs": [f"{w.hhmm}|{w.horizon}|slot{w.slot_idx}" for w in window_specs],
        "warmup_pool_days_total": len(all_warmup_days),
        "selected_days": [x.to_dict() for x in chosen_days],
        "speed_gate_2d": bool(speed_gate_2d),
        "raw_l2_parquet_written": 0,
        "skip_counters": dict(sorted(skip_counters.items())),
        "lot_reject_telemetry": lot_tel.to_dict(),
        "doris_telemetry": {
            "snapshot_queries": tot_snap_queries,
            "snapshot_splits": tot_snap_splits,
            "snapshot_read_rows": tot_snap_read_rows,
            "snapshot_bytes_read": tot_snap_bytes,
            "otc_queries": tot_otc_queries,
            "otc_read_rows": tot_otc_read_rows,
            "otc_bytes_read": tot_otc_bytes,
            "max_query_rows": max_q_rows,
            "max_query_bytes": max_q_bytes,
            "page_budget_compliant": (max_q_rows <= 1_000_000 and max_q_bytes <= (64 << 20)),
        },
    }

    phi_table: dict[str, Any] | None = None
    if enable_stratified_phi:
        phi_table = build_stratified_phi_table(
            all_phi_obs,
            quantile=phi_quantile,
            clip_range=phi_clip_range,
            min_cell_obs=min_phi_cell_obs,
        )

    cal_schema = (
        "t0fp.wave4.asymmetric_exec_cost_and_phi_calibration.v2"
        if enable_stratified_phi
        else "t0fp.wave3.conditional_exit_calibration.v1"
    )
    cal_table = calibrate_from_replay_records(
        all_records,
        use_empirical_terciles=True,
        min_bin_obs=min_bin_obs,
        source_mode="wenjie_warmup_doris_l2_replay" if not speed_gate_2d else "wenjie_warmup_doris_speed_gate_2d",
        calibration_metadata=cal_meta,
        schema=cal_schema,
        max_calibrated_maker_exit_notional_rmb=(
            float(max(ticket_buckets_rmb)) if enable_stratified_phi else None
        ),
        maker_exit_notional_buckets_rmb=(
            [int(round(x)) for x in ticket_buckets_rmb] if enable_stratified_phi else None
        ),
        stratified_phi_table=phi_table,
    )
    cal_doc = cal_table.to_dict()
    assert_zero_security_codes(cal_doc)

    out_json_path.parent.mkdir(parents=True, exist_ok=True)
    cal_text = json.dumps(cal_doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    out_json_path.write_text(cal_text, encoding="utf-8")
    cal_sha = sha256(cal_text.encode("utf-8")).hexdigest()

    # 往返加载与 7 切片 × {20k, 30k, 50k, 100k} × {60m, 5m} 接口自检
    stage0_dir = book_json_path.resolve().parent
    lat_prof = load_stage0_latency_profile(stage0_dir)
    loaded_model = AsymmetricExecCostModel.from_calibration_json(
        book_json_path, out_json_path, latency_profile=lat_prof
    )
    probe_checks = 0
    for sl in MANDATORY_POOL_SLICES:
        for tk in ticket_buckets_rmb:
            for h_tag in ("60m", "5m"):
                res = loaded_model.estimate(
                    "XSHE", "chinext", sl, 7, "buy", float(tk), 20.0, 10.0, 400_000.0, h_tag,
                    {"pred_drift_bp": -10.0, "queue_ahead_ratio": 1.5, "ofi_60s": -0.3, "spread_ticks": 2.0},
                )
                if not math.isfinite(res["total_roundtrip_cost_bp"]) or not math.isfinite(res["total_roundtrip_cost_ucb_bp"]):
                    raise RuntimeError(f"往返估计出现非有限成本: {sl} {tk} {h_tag}")
                probe_checks += 1

    r7_report = {
        "schema": "t0fp.wave3.exec_r7_warmup_deviation_report.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_mode": cal_doc["source_mode"],
        "calibration_json_sha256": cal_sha,
        "max_calibration_date": cal_doc["max_calibration_date"],
        "warmup_dates_count": cal_doc["warmup_dates_count"],
        "warmup_dates_sha256": cal_doc["warmup_dates_sha256"],
        "oof_label_days_touched": 0,
        "drift_bin_edges": cal_doc["drift_bin_edges"],
        "r7_overall": cal_doc["r7_falsification_audit"],
        "r7_by_ticket_rmb": cal_doc["r7_by_ticket_rmb"],
        "r7_by_horizon": cal_doc["r7_by_horizon"],
        "r7_by_market_board": cal_doc["r7_by_market_board"],
        "r7_by_slice": cal_doc["r7_by_slice"],
        "global_by_bin": cal_doc["global_by_bin"],
        "roundtrip_estimate_probes_passed": probe_checks,
    }
    assert_zero_security_codes(r7_report)
    if r7_report_json_path is not None:
        r7_report_json_path.parent.mkdir(parents=True, exist_ok=True)
        r7_text = json.dumps(r7_report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        r7_report_json_path.write_text(r7_text, encoding="utf-8")

    mean_day_wall = float(np.mean([x["day_wall_seconds"] for x in day_summaries]))
    run_receipt = {
        "schema": "t0fp.wave3.exec_wenjie_warmup_run_receipt.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "speed_gate_2d": bool(speed_gate_2d),
        "max_calibration_date": cal_doc["max_calibration_date"],
        "warmup_dates_count": cal_doc["warmup_dates_count"],
        "warmup_dates_sha256": cal_doc["warmup_dates_sha256"],
        "oof_label_days_touched": 0,
        "oof_days_touched": 0,
        "calibration_json_sha256": cal_sha,
        "calibration_json_bytes": len(cal_text.encode("utf-8")),
        "max_calibrated_maker_exit_notional_rmb": float(max(ticket_buckets_rmb)),
        "maker_exit_notional_buckets_rmb": [int(round(x)) for x in ticket_buckets_rmb],
        "stratified_phi_summary": (
            {
                "global_phi_p20": phi_table["global_phi_p20"],
                "board_fallback": phi_table["board_fallback"],
                "n_obs_total": phi_table["n_obs_total"],
                "n_days": phi_table["n_days"],
                "cells_count": len(phi_table["cells"]),
                "fallback_cells_count": sum(
                    1 for c in phi_table["cells"].values() if c["fallback_used"]
                ),
            }
            if phi_table is not None
            else None
        ),
        "total_replay_records": len(all_records),
        "total_wall_seconds": float(total_wall_s),
        "mean_day_wall_seconds": mean_day_wall,
        "projected_12d_wall_seconds": float(mean_day_wall * 12.0),
        "account_sql_limit": int(eff_limit),
        "raw_l2_parquet_written": 0,
        "roundtrip_estimate_probes_passed": probe_checks,
        "guard_start": guard_start,
        "guard_end": guard_end,
        "doris_telemetry": cal_meta["doris_telemetry"],
        "skip_counters": cal_meta["skip_counters"],
        "day_summaries": day_summaries,
    }
    assert_zero_security_codes(run_receipt)
    if run_receipt_json_path is not None:
        run_receipt_json_path.parent.mkdir(parents=True, exist_ok=True)
        rec_text = json.dumps(run_receipt, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        run_receipt_json_path.write_text(rec_text, encoding="utf-8")

    return run_receipt


def _cli_main(argv: Sequence[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("v1", "v2_phi_300k"), default="v2_phi_300k")
    parser.add_argument("--book-json", type=Path, required=True)
    parser.add_argument("--out-json", type=Path, required=True)
    parser.add_argument("--r7-report-json", type=Path, default=None)
    parser.add_argument("--run-receipt-json", type=Path, default=None)
    parser.add_argument("--dates", type=str, default=None)
    parser.add_argument("--auto-stratify-days", type=int, default=12)
    parser.add_argument("--speed-gate-2d", action="store_true")
    parser.add_argument("--stocks-per-stratum", type=int, default=10)
    parser.add_argument("--tau-seconds", type=int, default=60, choices=(60, 120))
    parser.add_argument("--min-bin-obs", type=int, default=10)
    parser.add_argument("--min-phi-cell-obs", type=int, default=10)
    parser.add_argument("--min-large-ticket-fill-ratio", type=float, default=0.70)
    parser.add_argument("--arrow-threads", type=int, default=4)
    parser.add_argument("--require-guard", action="store_true")
    args = parser.parse_args(argv)

    explicit = [x.strip() for x in args.dates.split(",") if x.strip()] if args.dates else None
    is_v2 = args.mode == "v2_phi_300k"
    receipt = run_warmup_doris_calibration(
        book_json_path=args.book_json,
        out_json_path=args.out_json,
        r7_report_json_path=args.r7_report_json,
        run_receipt_json_path=args.run_receipt_json,
        explicit_dates=explicit,
        n_stratified_days=args.auto_stratify_days,
        speed_gate_2d=bool(args.speed_gate_2d),
        stocks_per_stratum=args.stocks_per_stratum,
        tau_seconds=args.tau_seconds,
        require_guard=bool(args.require_guard),
        arrow_threads=args.arrow_threads,
        min_bin_obs=args.min_bin_obs,
        ticket_buckets_rmb=(TARGET_TICKET_BUCKETS_V2_RMB if is_v2 else TARGET_TICKET_BUCKETS_RMB),
        enable_stratified_phi=is_v2,
        min_large_ticket_fill_ratio=args.min_large_ticket_fill_ratio,
        min_phi_cell_obs=args.min_phi_cell_obs,
    )
    print(
        json.dumps(
            {
                "mode": args.mode,
                "status": "ok",
                "warmup_dates_count": receipt["warmup_dates_count"],
                "max_calibration_date": receipt["max_calibration_date"],
                "total_replay_records": receipt["total_replay_records"],
                "total_wall_seconds": receipt["total_wall_seconds"],
                "calibration_json_sha256": receipt["calibration_json_sha256"],
                "stratified_phi_summary": receipt["stratified_phi_summary"],
            },
            ensure_ascii=False,
            sort_keys=True,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
