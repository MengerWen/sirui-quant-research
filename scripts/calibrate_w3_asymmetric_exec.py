"""波次 3 轨 B（P1/P6/R1–R7）预热期标定、契约校验与本机工程速度门 CLI 入口。

提供四类子命令：
- validate-contracts：核验冻结 4 文件 SHA-256、AST 零裸读 Parquet、20 组×7 切片单调性与时延直方图画像；
- benchmark-local：纯本机工程速度门（2,000 合成平仓窗 × 200 逐笔事件 + 50,000 次 estimate 调用）；
- calibrate-synthetic：在 <=2024-06-28 合成预热样本上运行端到端 R1–R7 标定与回读自检（零 OOF、零 SQL）；
- calibrate-warmup-doris：供 wenjie 解锁并拿重锁后执行的预热期（<=2024-06-28）Doris 分窗标定入口，
  强制 `tau in {60, 120}`、有界 `QueryPlan.for_research`（严控共享并发上限 2 与不落盘原始 L2 Parquet），
  支持 `--dry-run-plan` 纯本机校验查询计划与预热防火墙。
"""
from __future__ import annotations

import os

for _env_var in (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "NUMEXPR_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
):
    os.environ.setdefault(_env_var, "1")

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import random
import sys
import time
from typing import Any, Mapping, Sequence

import numpy as np
import psutil

REPO_ROOT = Path(__file__).resolve().parent.parent
for _p in (
    str(REPO_ROOT),
    str(REPO_ROOT / "scripts"),
    str(REPO_ROOT / "因子" / "algobench" / "src"),
    str(REPO_ROOT / "lv2_snapshot_workspace" / "src"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from research.t0_eval_fixture import dev_catalog, eval_kernel, wave_spec_schema
from research.t0_eval_fixture.dev_catalog import (
    assert_zero_security_codes,
    file_sha256,
    scan_ast_raw_parquet_violations,
    scan_source_for_raw_parquet_violations,
)
from research.t0_eval_fixture.eval_kernel import eval_kernel_sha256
from research.t0_exec_model.maker_exit_queue_replay import (
    AsymmetricExecCostModel,
    BookSnapshotState,
    ConditionalExitCalibrationTable,
    F5SettlementInfo,
    L2TickEvent,
    MakerExitReplayRecord,
    WARMUP_CUTOFF_DATE,
    calibrate_from_replay_records,
    replay_maker_exit_window,
    validate_warmup_calibration_dates,
)
from research.t0_exec_model.sliced_entry_impact import (
    BOOK_MARKET_BOARDS,
    BOOK_POOLS,
    DEFAULT_SEND_LAT_NS,
    EXPECTED_BOOK_JSON_SHA256,
    EXPECTED_DEV_CATALOG_SHA256,
    EXPECTED_EVAL_KERNEL_SHA256,
    EXPECTED_WAVE_SPEC_SCHEMA_SHA256,
    MANDATORY_POOL_SLICES,
    SlicedBookImpactModel,
    load_stage0_latency_profile,
    resolve_book_group_keys,
)
from research.t0_exec_model.warmup_doris_calibrator import (
    DEFAULT_EXIT_WINDOW_SPECS,
    build_window_intervals,
    parse_exit_window_specs,
    run_warmup_doris_calibration,
)
from research.t0_track_b.panel_v2_schema import (
    DECISION_CUTOFFS_NS_V2,
    MINUTE_NS,
    PM_AUCTION_NS,
    SECOND_NS,
)

DEFAULT_BOOK_JSON = Path(
    r"E:/MG/_TaskRuntime/sirui/active/t0-fp-20261222/stage0-wenjie-doris/book.json"
)
SYNTHETIC_WARMUP_DATES: tuple[str, ...] = (
    "2024-01-02", "2024-01-10", "2024-01-22", "2024-02-05", "2024-02-20",
    "2024-03-04", "2024-03-18", "2024-04-02", "2024-04-16", "2024-04-30",
    "2024-05-14", "2024-05-28", "2024-06-11", "2024-06-24",
)
VALID_TAUS_S = (60, 120)
_PRE_ORDER_LOOKBACK_S = 75
_PRE_SNAP_LOOKBACK_S = 15
_TIMEOUT_SWEEP_LAG_S = 3


def _round_px(px: float) -> float:
    return round(float(px), 2)


def _write_json_zero_codes(path: Path, payload: Mapping[str, Any]) -> str:
    data = dict(payload)
    assert_zero_security_codes(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8")
    return sha256(text.encode("utf-8")).hexdigest()


def _verify_frozen_and_ast(book_json_path: Path) -> dict[str, Any]:
    k_sha = eval_kernel_sha256()
    c_sha = file_sha256(Path(dev_catalog.__file__).resolve())
    w_sha = file_sha256(Path(wave_spec_schema.__file__).resolve())
    b_sha = file_sha256(book_json_path.resolve())
    checks = {
        "eval_kernel.py": (k_sha, EXPECTED_EVAL_KERNEL_SHA256),
        "dev_catalog.py": (c_sha, EXPECTED_DEV_CATALOG_SHA256),
        "wave_spec_schema.py": (w_sha, EXPECTED_WAVE_SPEC_SCHEMA_SHA256),
        "book.json": (b_sha, EXPECTED_BOOK_JSON_SHA256),
    }
    for name, (actual, expected) in checks.items():
        if actual != expected:
            raise RuntimeError(f"冻结文件 {name} SHA-256 漂移: {actual} != {expected}")

    exec_pkg_dir = REPO_ROOT / "research" / "t0_exec_model"
    cli_path = Path(__file__).resolve()
    violations = list(scan_ast_raw_parquet_violations(exec_pkg_dir))
    violations.extend(
        scan_source_for_raw_parquet_violations(cli_path.read_text(encoding="utf-8"), rel_path=cli_path.name)
    )
    if violations:
        raise RuntimeError(f"检测到绕过 DevSealedCatalog 的裸 Parquet 调用: {violations}")

    return {
        "eval_kernel_sha256": k_sha,
        "dev_catalog_sha256": c_sha,
        "wave_spec_schema_sha256": w_sha,
        "book_json_sha256": b_sha,
        "ast_raw_parquet_violations": 0,
    }


def validate_contracts(book_json_path: Path) -> dict[str, Any]:
    frozen = _verify_frozen_and_ast(book_json_path)
    book_model = SlicedBookImpactModel.from_book_json_path(book_json_path)
    stage0_dir = book_json_path.resolve().parent
    lat_global = load_stage0_latency_profile(stage0_dir)
    lat_xshe = load_stage0_latency_profile(stage0_dir, group_key="XSHE.chinext.csi1000")
    lat_xshg = load_stage0_latency_profile(stage0_dir, group_key="XSHG.main.csi300")

    # 校验全部 20 组 × 2 方向在 [20k, 30k, 50k, 100k, 200k, 500k, 1000k] 上严格单调不减
    probe_qs = (20_000.0, 30_000.0, 50_000.0, 100_000.0, 200_000.0, 500_000.0, 1_000_000.0)
    mono_checks = 0
    for m, b in BOOK_MARKET_BOARDS:
        for pk in BOOK_POOLS:
            g_key = f"{m}.{b}.{pk}"
            for c_idx in range(len(book_model.cutoffs)):
                for s in ("buy", "sell"):
                    vals = [
                        book_model.interpolate_extra_sweep_bp(g_key, c_idx, s, q)
                        for q in probe_qs
                    ]
                    if vals[0] < -1e-12 or any(vals[i + 1] + 1e-12 < vals[i] for i in range(len(vals) - 1)):
                        raise AssertionError(f"非单调曲线: {g_key} cutoff={book_model.cutoffs[c_idx]} side={s} vals={vals}")
                    mono_checks += 1

    # 校验全部 7 大切片到 20 组的精确映射
    slice_mapping_audit: dict[str, int] = {}
    for sl in MANDATORY_POOL_SLICES:
        total_keys = 0
        for m, b in BOOK_MARKET_BOARDS:
            ks = resolve_book_group_keys(m, b, sl)
            for k in ks:
                if k not in book_model.half_spread_by_key:
                    raise AssertionError(f"切片映射缺失分组: {k}")
            total_keys += len(ks)
        slice_mapping_audit[sl] = total_keys

    # 校验低价股 1-tick 地板
    low_px_res = book_model.estimate_entry_impact_bp(
        "XSHE", "main", "CSI300", 1, "buy", 20_000.0, pre_mid=5.0, spread_bp=2.0
    )
    expected_floor_bp = 0.5 * 0.01 / 5.0 * 1e4
    if low_px_res["half_spread_used_bp"] + 1e-9 < expected_floor_bp:
        raise AssertionError("低价股 1-tick 地板校验失败")

    payload = {
        "schema": "t0fp.wave3.exec_contracts_validation_receipt.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "database_queries": 0,
        "oof_days_touched": 0,
        "frozen_verification": frozen,
        "book_groups_count": len(book_model.group_keys_present),
        "book_cutoffs_count": len(book_model.cutoffs),
        "book_date_count": book_model.book_date_count,
        "monotonic_curve_checks_passed": mono_checks,
        "slice_mapping_group_counts": slice_mapping_audit,
        "latency_profiles": {
            "global": lat_global.to_dict(),
            "xshe_chinext_csi1000": lat_xshe.to_dict(),
            "xshg_main_csi300": lat_xshg.to_dict(),
        },
        "low_price_tick_floor_check_bp": low_px_res["half_spread_used_bp"],
        "status": "ok",
    }
    assert_zero_security_codes(payload)
    return payload


def _build_synthetic_regime_window(
    *,
    rng: random.Random,
    date: str,
    market: str,
    board: str,
    entry_side: str,
    regime: str,
    slot_idx: int = 1,
    n_ticks: int = 200,
    q_own: int = 500,
    base_mid: float = 20.0,
) -> dict[str, Any]:
    """构造带真实条件逆向漂移机制的合成平仓逐笔窗口。"""
    t_exit = DECISION_CUTOFFS_NS_V2[slot_idx % len(DECISION_CUTOFFS_NS_V2)]
    t_place = t_exit - 60 * SECOND_NS
    send_lat = DEFAULT_SEND_LAT_NS
    sign_exit = 1.0 if entry_side == "buy" else -1.0

    # 有符号平仓预测漂移：adverse < -5bp，neutral 在 (-5, 5)，favorable > +5bp
    if regime == "adverse":
        signed_pred_drift = -12.0 + rng.uniform(-3.0, 2.0)
        signed_realized_drift_to_T = signed_pred_drift + rng.uniform(-3.0, 2.0)
        signed_post_T_drift = -10.0 + rng.uniform(-4.0, 2.0)
        opp_trade_qty = 100  # 队尾不易成交
        q_ahead = 1200
        signed_ofi = -0.65
    elif regime == "favorable":
        signed_pred_drift = 10.0 + rng.uniform(-2.0, 3.0)
        signed_realized_drift_to_T = signed_pred_drift + rng.uniform(-2.0, 3.0)
        signed_post_T_drift = 2.0 + rng.uniform(-1.0, 2.0)
        opp_trade_qty = 1800  # 主动成交充沛，易被动成交
        q_ahead = 400
        signed_ofi = 0.60
    else:
        signed_pred_drift = rng.uniform(-2.0, 2.0)
        signed_realized_drift_to_T = signed_pred_drift + rng.uniform(-1.5, 1.5)
        signed_post_T_drift = rng.uniform(-1.0, 1.0)
        opp_trade_qty = 900
        q_ahead = 600
        signed_ofi = 0.15

    # 将有符号平仓漂移还原为绝对价格变动（买先平仓=卖：不利=下跌；卖先平仓=买：不利=上涨）
    abs_ret_to_T = sign_exit * signed_realized_drift_to_T * 1e-4
    abs_ret_post_T = sign_exit * signed_post_T_drift * 1e-4

    hs = 0.01  # 20 元股票半价差 1 分钱 = 5 bp
    bid0 = _round_px(base_mid - hs)
    ask0 = _round_px(base_mid + hs)
    p_lim = ask0 if entry_side == "buy" else bid0

    m_T = round(base_mid * (1.0 + abs_ret_to_T), 4)
    bid_T = round(m_T - hs, 4)
    ask_T = round(m_T + hs, 4)

    m_T3 = round(m_T * (1.0 + abs_ret_post_T), 4)
    bid_T3 = round(m_T3 - hs, 4)
    ask_T3 = round(m_T3 + hs, 4)

    pre_snap = BookSnapshotState(
        event_time_ns=t_place - SECOND_NS,
        receive_time_ns=t_place - 500_000_000,
        bid_levels=((bid0, q_ahead if entry_side == "sell" else 2000), (round(bid0 - 0.01, 4), 4000)),
        ask_levels=((ask0, q_ahead if entry_side == "buy" else 2000), (round(ask0 + 0.01, 4), 4000)),
        halted=False,
    )
    T_snap = BookSnapshotState(
        event_time_ns=t_exit,
        receive_time_ns=t_exit + 50_000_000,
        bid_levels=((bid_T, 2000), (round(bid_T - 0.01, 4), 4000)),
        ask_levels=((ask_T, 2000), (round(ask_T + 0.01, 4), 4000)),
        halted=False,
    )
    T3_snap = BookSnapshotState(
        event_time_ns=t_exit + 3 * SECOND_NS,
        receive_time_ns=t_exit + 3 * SECOND_NS + 50_000_000,
        bid_levels=((bid_T3, 2000), (round(bid_T3 - 0.01, 4), 4000)),
        ask_levels=((ask_T3, 2000), (round(ask_T3 + 0.01, 4), 4000)),
        halted=False,
    )

    events: list[L2TickEvent] = []
    # 生成确定性背景逐笔流 + 定向对手主动成交
    step_ns = max(1, (59 * SECOND_NS) // max(n_ticks, 1))
    opp_agg_char = "B" if entry_side == "buy" else "S"
    passive_char = "S" if entry_side == "buy" else "B"
    mid_idx = n_ticks // 2
    for i in range(n_ticks):
        ev_t = t_place + send_lat + (i + 1) * step_ns
        if ev_t >= t_exit:
            ev_t = t_exit - 1_000_000
        if i == mid_idx:
            # 关键对手主动成交
            events.append(
                L2TickEvent(
                    event_time_ns=ev_t,
                    receive_time_ns=ev_t + 20_000_000,
                    kind="trade",
                    channel_no=1,
                    seq=i + 1,
                    price=p_lim,
                    qty=opp_trade_qty,
                    side=opp_agg_char,
                    bid_id=5000 + i if opp_agg_char == "B" else 100,
                    ask_id=100 if opp_agg_char == "B" else 5000 + i,
                )
            )
        elif i % 3 == 0:
            events.append(
                L2TickEvent(
                    event_time_ns=ev_t,
                    receive_time_ns=ev_t + 20_000_000,
                    kind="order",
                    channel_no=1,
                    seq=i + 1,
                    price=p_lim,
                    qty=100,
                    side=passive_char,
                    order_id=10_000 + i,
                    ord_type="L",
                )
            )
        elif i % 3 == 1:
            events.append(
                L2TickEvent(
                    event_time_ns=ev_t,
                    receive_time_ns=ev_t + 20_000_000,
                    kind="cancel",
                    channel_no=1,
                    seq=i + 1,
                    price=p_lim,
                    qty=100,
                    side=passive_char,
                    order_id=9_999_000 + i,  # 未证排在前的撤单，须保守置后
                )
            )
        else:
            events.append(
                L2TickEvent(
                    event_time_ns=ev_t,
                    receive_time_ns=ev_t + 20_000_000,
                    kind="trade",
                    channel_no=1,
                    seq=i + 1,
                    price=p_lim,
                    qty=100,
                    side=passive_char,  # 同向主动（非本方被动成交；bid_id/ask_id 序号与主动侧一致）
                    bid_id=6000 + i if passive_char == "B" else 100,
                    ask_id=100 if passive_char == "B" else 6000 + i,
                )
            )

    cond_state = {
        "pred_drift_bp": sign_exit * signed_pred_drift,
        "queue_ahead_ratio": float(q_ahead) / float(q_own),
        "ofi_60s": sign_exit * signed_ofi,
        "spread_ticks": 2.0,
        "available_at_ns": t_place - 10_000_000,
    }
    return {
        "date": date,
        "market": market,
        "board": board,
        "pool_slice": "CSI1000",
        "slot_idx": slot_idx,
        "horizon": "5m",
        "entry_side": entry_side,
        "q_own_shares": q_own,
        "t_place_ns": t_place,
        "t_exit_ns": t_exit,
        "send_lat_ns": send_lat,
        "pre_place_snapshot": pre_snap,
        "horizon_T_snapshot": T_snap,
        "timeout_sweep_snapshot": T3_snap,
        "events": events,
        "cond_state": cond_state,
    }


def run_synthetic_calibration(book_json_path: Path, *, seed: int = 20261223) -> dict[str, Any]:
    rng = random.Random(seed)
    records: list[MakerExitReplayRecord] = []
    for d in SYNTHETIC_WARMUP_DATES:
        for market, board in (("XSHE", "chinext"), ("XSHG", "main")):
            for entry_side in ("buy", "sell"):
                for regime in ("adverse", "neutral", "favorable"):
                    kwargs = _build_synthetic_regime_window(
                        rng=rng,
                        date=d,
                        market=market,
                        board=board,
                        entry_side=entry_side,
                        regime=regime,
                        n_ticks=60,
                    )
                    records.append(replay_maker_exit_window(**kwargs))

    cal_table = calibrate_from_replay_records(
        records,
        drift_bin_edges=(-5.0, 5.0),
        min_bin_obs=10,
        source_mode="synthetic_phase1_smoke",
    )
    cal_doc = cal_table.to_dict()
    assert_zero_security_codes(cal_doc)

    # 往返加载与估计接口核验
    reloaded = ConditionalExitCalibrationTable.from_dict(cal_doc)
    book_model = SlicedBookImpactModel.from_book_json_path(book_json_path)
    lat = load_stage0_latency_profile(book_json_path.resolve().parent)
    model = AsymmetricExecCostModel(book_model, reloaded, latency_profile=lat)

    probe_adv = model.estimate(
        "XSHE", "chinext", "CSI1000", 1, "buy", 30_000.0, 20.0, 10.0, 400_000.0, "5m",
        {"pred_drift_bp": -12.0, "queue_ahead_ratio": 2.4, "ofi_60s": -0.6, "spread_ticks": 2.0},
    )
    probe_neu = model.estimate(
        "XSHE", "chinext", "CSI1000", 1, "buy", 30_000.0, 20.0, 10.0, 400_000.0, "5m",
        {"pred_drift_bp": 0.0, "queue_ahead_ratio": 1.2, "ofi_60s": 0.1, "spread_ticks": 2.0},
    )
    cal_doc["estimate_roundtrip_probes"] = {
        "adverse_buy_exit_mode": probe_adv["recommended_exit_mode"],
        "adverse_buy_exit_cost_bp": probe_adv["exit_expected_cost_bp"],
        "neutral_buy_exit_mode": probe_neu["recommended_exit_mode"],
        "neutral_buy_exit_cost_bp": probe_neu["exit_expected_cost_bp"],
    }
    assert_zero_security_codes(cal_doc)
    return cal_doc


def run_local_speed_gate(book_json_path: Path, *, n_windows: int = 2000, ticks_per_window: int = 200, n_estimates: int = 50_000) -> dict[str, Any]:
    rng = random.Random(20261223)
    book_model = SlicedBookImpactModel.from_book_json_path(book_json_path)
    lat = load_stage0_latency_profile(book_json_path.resolve().parent)

    # 预生成代表性窗口模板池，避免把夹具构造时间混入纯引擎测速
    templates = [
        _build_synthetic_regime_window(
            rng=rng,
            date=SYNTHETIC_WARMUP_DATES[i % len(SYNTHETIC_WARMUP_DATES)],
            market="XSHE" if i % 2 == 0 else "XSHG",
            board="chinext" if i % 2 == 0 else "main",
            entry_side="buy" if (i // 2) % 2 == 0 else "sell",
            regime=("adverse", "neutral", "favorable")[i % 3],
            n_ticks=ticks_per_window,
        )
        for i in range(12)
    ]

    t0 = time.perf_counter()
    replay_recs: list[MakerExitReplayRecord] = []
    for i in range(n_windows):
        replay_recs.append(replay_maker_exit_window(**templates[i % len(templates)]))
    replay_wall_s = time.perf_counter() - t0
    total_ticks = n_windows * ticks_per_window

    cal_table = calibrate_from_replay_records(replay_recs, min_bin_obs=10, source_mode="local_speed_gate")
    model = AsymmetricExecCostModel(book_model, cal_table, latency_profile=lat)

    cond_states = (
        {"pred_drift_bp": -12.0, "queue_ahead_ratio": 2.4, "ofi_60s": -0.6, "spread_ticks": 2.0},
        {"pred_drift_bp": 0.0, "queue_ahead_ratio": 1.2, "ofi_60s": 0.1, "spread_ticks": 2.0},
        {"pred_drift_bp": 10.0, "queue_ahead_ratio": 0.8, "ofi_60s": 0.6, "spread_ticks": 2.0},
    )
    t1 = time.perf_counter()
    sink = 0.0
    for i in range(n_estimates):
        out = model.estimate(
            "XSHE" if i % 2 == 0 else "XSHG",
            "chinext" if i % 2 == 0 else "main",
            MANDATORY_POOL_SLICES[i % len(MANDATORY_POOL_SLICES)],
            i % 18,
            "buy" if (i // 3) % 2 == 0 else "sell",
            (20_000.0, 30_000.0, 50_000.0, 100_000.0)[i % 4],
            25.0,
            10.0,
            500_000.0,
            "5m",
            cond_states[i % 3],
        )
        sink += out["total_roundtrip_cost_bp"]
    estimate_wall_s = time.perf_counter() - t1

    rss_mib = psutil.Process(os.getpid()).memory_info().rss / float(1024 * 1024)
    # 假设 wenjie 12 个抽样预热日、每日 4,000 个平仓窗口、8 核并发
    est_12d_windows = 12 * 4_000
    windows_per_s = n_windows / max(replay_wall_s, 1e-6)
    projected_12d_8w_s = (est_12d_windows / max(windows_per_s, 1e-6)) / 8.0
    passed = (replay_wall_s <= 30.0) and (estimate_wall_s <= 5.0) and np.isfinite(sink)

    payload = {
        "schema": "t0fp.wave3.exec_local_speed_gate_receipt.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "database_queries": 0,
        "oof_days_touched": 0,
        "n_windows": n_windows,
        "ticks_per_window": ticks_per_window,
        "total_ticks": total_ticks,
        "replay_wall_seconds": replay_wall_s,
        "replay_windows_per_second": windows_per_s,
        "replay_ticks_per_second": total_ticks / max(replay_wall_s, 1e-6),
        "n_estimates": n_estimates,
        "estimate_wall_seconds": estimate_wall_s,
        "estimate_calls_per_second": n_estimates / max(estimate_wall_s, 1e-6),
        "process_rss_mib": rss_mib,
        "projected_wenjie_12d_48k_windows_8w_replay_only_seconds": projected_12d_8w_s,
        "speed_gate_thresholds": {
            "max_replay_wall_seconds_for_2000w": 30.0,
            "max_estimate_wall_seconds_for_50000": 5.0,
        },
        "estimate_checksum": float(sink),
        "passed": bool(passed),
    }
    assert_zero_security_codes(payload)
    return payload


def build_warmup_doris_query_plan_summary(
    *,
    dates: Sequence[str],
    sample_codes: Sequence[str],
    tau_seconds: int,
    exit_cutoffs_hhmm: Sequence[str] = ("09:40", "10:35", "14:45"),
) -> dict[str, Any]:
    """构建 wenjie 解锁后预热期抽样分窗标定的 `QueryPlan.for_research` 计划（硬拦 OOF 日期）。"""
    norm_dates, dates_sha = validate_warmup_calibration_dates(dates)
    if tau_seconds not in VALID_TAUS_S:
        raise ValueError(f"tau_seconds 必须属于 {VALID_TAUS_S}，实收: {tau_seconds}")

    from snapshot.io import DataTimeInterval
    from snapshot.query_plan import QueryPlan

    if not sample_codes:
        raise ValueError("sample_codes 不能为空")

    planned_days: list[dict[str, Any]] = []
    for d in norm_dates:
        intervals_order: list[DataTimeInterval] = []
        intervals_tc: list[DataTimeInterval] = []
        window_labels: list[str] = []
        for hhmm in exit_cutoffs_hhmm:
            h, m = (int(x) for x in hhmm.strip().split(":"))
            t_exit_s = h * 3600 + m * 60
            max_cont_s = PM_AUCTION_NS // SECOND_NS
            end_s = min(t_exit_s + _TIMEOUT_SWEEP_LAG_S, max_cont_s)
            floor_s = 9 * 3600 + 30 * 60 if t_exit_s < 12 * 3600 else 13 * 3600
            start_tc_s = max(floor_s, t_exit_s - int(tau_seconds) - _PRE_SNAP_LOOKBACK_S)
            start_ord_s = max(floor_s, t_exit_s - int(tau_seconds) - _PRE_ORDER_LOOKBACK_S)
            if start_tc_s >= end_s:
                continue

            def _fmt(sec_val: int) -> str:
                return f"{d} {sec_val // 3600:02d}:{(sec_val % 3600) // 60:02d}:{sec_val % 60:02d}"

            intervals_order.append(DataTimeInterval(_fmt(start_ord_s), _fmt(end_s)))
            intervals_tc.append(DataTimeInterval(_fmt(start_tc_s), _fmt(end_s)))
            window_labels.append(
                f"{hhmm}|order=[-{int(tau_seconds) + _PRE_ORDER_LOOKBACK_S}s,+{_TIMEOUT_SWEEP_LAG_S}s]"
                f"|tc=[-{int(tau_seconds) + _PRE_SNAP_LOOKBACK_S}s,+{_TIMEOUT_SWEEP_LAG_S}s]"
            )

        plan = QueryPlan.for_research(
            d,
            tuple(sorted(set(sample_codes))),
            tables=("order", "trade", "cancel"),
            columns_by_table={
                "order": ("seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side", "order_id", "ord_type"),
                "trade": ("seq", "channel_no", "code", "qty", "price", "data_time", "received_time", "side", "bid_id", "ask_id"),
                "cancel": ("seq", "channel_no", "code", "qty", "data_time", "received_time", "side", "order_id"),
            },
            data_time_intervals_by_table={
                "order": tuple(intervals_order),
                "trade": tuple(intervals_tc),
                "cancel": tuple(intervals_tc),
            },
            code_range_page_size=80,
            adaptive_page_size=True,
        )
        planned_days.append({
            "date": plan.date,
            "tables": list(plan.tables),
            "code_count": len(plan.codes or ()),
            "order_interval_count": len(intervals_order),
            "trade_cancel_interval_count": len(intervals_tc),
            "order_intervals": [
                {"start": iv.start_inclusive, "end": iv.end_exclusive} for iv in intervals_order
            ],
            "trade_cancel_intervals": [
                {"start": iv.start_inclusive, "end": iv.end_exclusive} for iv in intervals_tc
            ],
            "snapshot_intervals_default": [
                {"start": s, "end": e}
                for s, e in build_window_intervals(d, parse_exit_window_specs(DEFAULT_EXIT_WINDOW_SPECS), tau_seconds)[2]
            ],
            "window_specs": window_labels,
            "code_range_page_size": plan.code_range_page_size,
            "adaptive_page_size": plan.adaptive_page_size,
        })

    payload = {
        "schema": "t0fp.wave3.exec_warmup_doris_plan.v1",
        "max_calibration_date": norm_dates[-1],
        "warmup_dates_count": len(norm_dates),
        "warmup_dates_sha256": dates_sha,
        "oof_label_days_touched": 0,
        "tau_seconds": int(tau_seconds),
        "pre_snap_lookback_seconds": _PRE_SNAP_LOOKBACK_S,
        "pre_order_lookback_seconds": _PRE_ORDER_LOOKBACK_S,
        "snapshot_receive_time_col": "source_receive_time",
        "snapshot_event_time_col": "source_event_time",
        "account_sql_limit_required": 2,
        "arrow_threads": 4,
        "raw_l2_parquet_cache_forbidden": True,
        "database_queries": 0,
        "dry_run_only": True,
        "planned_days": planned_days,
    }
    assert_zero_security_codes(payload)
    return payload


def _parse_csv(raw: str) -> list[str]:
    return [x.strip() for x in raw.split(",") if x.strip()]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate-contracts", help="核验冻结哈希、AST、20组单调曲线、7切片映射与时延画像")
    p_val.add_argument("--book-json", type=Path, default=DEFAULT_BOOK_JSON)
    p_val.add_argument("--out-json", type=Path, default=None)

    p_bench = sub.add_parser("benchmark-local", help="运行纯本机工程速度门")
    p_bench.add_argument("--book-json", type=Path, default=DEFAULT_BOOK_JSON)
    p_bench.add_argument("--n-windows", type=int, default=2000)
    p_bench.add_argument("--ticks-per-window", type=int, default=200)
    p_bench.add_argument("--n-estimates", type=int, default=50_000)
    p_bench.add_argument("--out-json", type=Path, required=True)

    p_syn = sub.add_parser("calibrate-synthetic", help="运行 <=2024-06-28 合成逐笔 R1–R7 端到端标定冒烟")
    p_syn.add_argument("--book-json", type=Path, default=DEFAULT_BOOK_JSON)
    p_syn.add_argument("--seed", type=int, default=20261223)
    p_syn.add_argument("--out-json", type=Path, required=True)

    p_doris = sub.add_parser("calibrate-warmup-doris", help="wenjie 预热期 (<=2024-06-28) Doris 分窗流式标定入口")
    p_doris.add_argument("--book-json", type=Path, default=DEFAULT_BOOK_JSON)
    p_doris.add_argument("--dates", type=str, default=None, help="逗号分隔预热交易日，严禁 >2024-06-28")
    p_doris.add_argument("--auto-stratify-days", type=int, default=12, help="从预热期 117 日按波动率三等分自动抽取代表日数")
    p_doris.add_argument("--speed-gate-2d", action="store_true", help="仅运行 1 高波 + 1 低波代表日速度门")
    p_doris.add_argument("--stocks-per-stratum", type=int, default=10, help="4板块x5池每层抽取活跃股数")
    p_doris.add_argument("--codes-file", type=Path, default=None, help="--dry-run-plan 必需的抽样股票池文件（每行一个六位代码）")
    p_doris.add_argument("--tau-seconds", type=int, default=60, choices=list(VALID_TAUS_S))
    p_doris.add_argument("--exit-cutoffs", type=str, default="09:40,10:35,14:45")
    p_doris.add_argument("--min-bin-obs", type=int, default=10)
    p_doris.add_argument("--arrow-threads", type=int, default=4)
    p_doris.add_argument("--require-guard", action="store_true", help="强制断言运行在 run_guarded.py 0-swap scope 内")
    p_doris.add_argument("--dry-run-plan", action="store_true", help="仅生成并校验 QueryPlan 计划，不连接 Doris")
    p_doris.add_argument("--r7-report-json", type=Path, default=None, help="输出独立 R7 偏差报告 JSON")
    p_doris.add_argument("--run-receipt-json", type=Path, default=None, help="输出运行与 Doris 遥测回执 JSON")
    p_doris.add_argument("--out-json", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "validate-contracts":
        payload = validate_contracts(args.book_json)
        if args.out_json is not None:
            _write_json_zero_codes(args.out_json, payload)
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True), flush=True)
        return 0

    if args.command == "benchmark-local":
        payload = run_local_speed_gate(
            args.book_json,
            n_windows=args.n_windows,
            ticks_per_window=args.ticks_per_window,
            n_estimates=args.n_estimates,
        )
        _write_json_zero_codes(args.out_json, payload)
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True), flush=True)
        if not payload["passed"]:
            raise RuntimeError("本机工程速度门未通过")
        return 0

    if args.command == "calibrate-synthetic":
        payload = run_synthetic_calibration(args.book_json, seed=args.seed)
        _write_json_zero_codes(args.out_json, payload)
        print(json.dumps({
            "command": "calibrate-synthetic",
            "status": "ok",
            "max_calibration_date": payload["max_calibration_date"],
            "oof_label_days_touched": payload["oof_label_days_touched"],
            "r7_falsification_audit": payload["r7_falsification_audit"],
        }, ensure_ascii=False, sort_keys=True), flush=True)
        return 0

    if args.command == "calibrate-warmup-doris":
        explicit_dates = _parse_csv(args.dates) if args.dates else None
        if explicit_dates is not None:
            validate_warmup_calibration_dates(explicit_dates)
        if args.dry_run_plan:
            if not explicit_dates:
                raise ValueError("--dry-run-plan 必须显式提供 --dates")
            if args.codes_file is None:
                raise ValueError("--dry-run-plan 必须显式提供 --codes-file，禁止静默退化为单股样本")
            codes = [
                line.strip().split(".", 1)[0]
                for line in args.codes_file.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            if not codes:
                raise ValueError("--codes-file 内容为空")
            cutoffs = _parse_csv(args.exit_cutoffs)
            payload = build_warmup_doris_query_plan_summary(
                dates=explicit_dates,
                sample_codes=codes,
                tau_seconds=args.tau_seconds,
                exit_cutoffs_hhmm=cutoffs,
            )
            _write_json_zero_codes(args.out_json, payload)
            print(json.dumps(payload, ensure_ascii=False, sort_keys=True), flush=True)
            return 0

        receipt = run_warmup_doris_calibration(
            book_json_path=args.book_json,
            out_json_path=args.out_json,
            r7_report_json_path=args.r7_report_json,
            run_receipt_json_path=args.run_receipt_json,
            explicit_dates=explicit_dates,
            n_stratified_days=args.auto_stratify_days,
            speed_gate_2d=bool(args.speed_gate_2d),
            stocks_per_stratum=args.stocks_per_stratum,
            tau_seconds=args.tau_seconds,
            require_guard=bool(args.require_guard),
            arrow_threads=args.arrow_threads,
            min_bin_obs=args.min_bin_obs,
        )
        print(json.dumps({
            "command": "calibrate-warmup-doris",
            "status": "ok",
            "speed_gate_2d": receipt["speed_gate_2d"],
            "warmup_dates_count": receipt["warmup_dates_count"],
            "max_calibration_date": receipt["max_calibration_date"],
            "total_replay_records": receipt["total_replay_records"],
            "total_wall_seconds": receipt["total_wall_seconds"],
            "projected_12d_wall_seconds": receipt["projected_12d_wall_seconds"],
            "calibration_json_sha256": receipt["calibration_json_sha256"],
        }, ensure_ascii=False, sort_keys=True), flush=True)
        return 0

    raise ValueError(f"未知子命令: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
