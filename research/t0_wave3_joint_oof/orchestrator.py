"""波次 3 Step 4 三阶编排器：Step 4.0（4日速度门）、Step 4.A（117日真实预热曲线）、Step 4.B（唯一308日联合OOF）。"""
from __future__ import annotations

from datetime import datetime, timezone
import gc
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import pickle
try:
    import resource
except ImportError:  # Windows local tests
    resource = None  # type: ignore[assignment]
import shutil
import time
from typing import Any, Mapping, Sequence

import numpy as np

from research.t0_eval_fixture.dev_catalog import (
    DEV_MAX_DATE,
    DevSealedCatalog,
    assert_zero_security_codes,
    file_sha256,
)
from research.t0_eval_fixture.eval_kernel import infer_board
from research.t0_relay_ledger.dynamic_t1_ledger import (
    CandidateSignal,
    EQUITY_CONSERVATION_TOL_RMB,
    INITIAL_EQUITY_RMB,
)
from research.t0_relay_ledger.portfolio_templates import (
    BookSliceImpactModel,
    FORMAL_OOF_ARCHETYPES,
    MANDATORY_PORTFOLIO_SLICES,
    PRIMARY_SELECTION_HORIZON,
    WAVE2_LEGACY_ARM_NAME,
    _summarize_daily_series_hac,
    build_portfolio_template,
    record_wave3_joint_oof_trial_ledgers,
    run_formal_oof_evaluation_matrix,
    scan_warmup_capital_curves,
    verify_inherited_trial_ledgers,
)
from research.t0_wave3_synth.split_regime_lgbm import (
    AUTHORITATIVE_TRACK_A_GIT_REVISION,
    DEFAULT_THREADS_PER_WORKER,
    DEFAULT_WORKERS,
    MAX_ACCOUNT_CORES,
    WARMUP_CUTOFF_DATE,
    _SharedArrayPool,
    _malloc_trim_os,
    configure_worker_thread_env,
    load_authoritative_unlock_manifest,
    validate_core_budget,
)
from research.t0_wave3_synth.universe_slice_attrib import (
    LegacyV2FlatTakerCostModel,
    TrackBConditionalCostAdapter,
)

from .contracts import (
    load_admitted_factor_lists,
    verify_wave3_joint_contracts,
)
from .data_loader import (
    LargeObjectNativeS3,
    OOF_START_DATE,
    WARMUP_END_DATE,
    WARMUP_START_DATE,
    build_authoritative_plugin_registry,
    build_daily_limit_maps,
    build_pit_slice_weights,
    compute_chained_spot_index_marks,
    list_trading_dates_from_s3,
    load_dominant_futures_and_intraday,
    load_market_panel_compact,
    load_pit_index_memberships,
)
from .signal_engine import generate_market_signals_for_schedule

MARKET_REGIMES_308D: tuple[tuple[str, str, str], ...] = (
    ("2024Q3_grind_down", "2024-07-01", "2024-09-23"),
    ("2024_0924_1015_squeeze", "2024-09-24", "2024-10-15"),
    ("2024Q4_post_squeeze", "2024-10-16", "2024-12-31"),
    ("2025_01_smallcap_stampede", "2025-01-01", "2025-01-31"),
    ("2025_02_03_rebound", "2025-02-01", "2025-03-31"),
    ("2025Q2_Q3_steady", "2025-04-01", "2025-09-30"),
)
MIN_STEP4B_WATCH_MAX_HOURS = 6.0


def validate_step4b_watch_max_hours(
    watch_max_hours: float,
    *,
    nonlinear_projected_seconds: float | None = None,
    min_hours: float = MIN_STEP4B_WATCH_MAX_HOURS,
) -> float:
    """Fail-closed 校验 Step 4.B 远端监听上限 >= max(6.0h, ceil(2 * nonlinear_projected / 3600 * 10)/10)。"""
    if isinstance(watch_max_hours, bool):
        raise ValueError("watch_max_hours 不能为布尔值")
    wh = float(watch_max_hours)
    if not math.isfinite(wh) or wh <= 0.0:
        raise ValueError(f"watch_max_hours 必须为正有限数，实得 {watch_max_hours!r}")
    required_h = float(min_hours)
    if nonlinear_projected_seconds is not None:
        nl_s = float(nonlinear_projected_seconds)
        if math.isfinite(nl_s) and nl_s > 0.0:
            required_h = max(required_h, math.ceil(2.0 * nl_s / 3600.0 * 10.0) / 10.0)
    if wh + 1e-9 < required_h:
        raise ValueError(
            f"Step 4.B watch_max_hours={wh:.2f}h 低于硬下界 {required_h:.1f}h "
            f"(min_hours={float(min_hours):.1f}h, nonlinear_projected_seconds={nonlinear_projected_seconds})"
        )
    return wh


def compute_nonlinear_308d_oof_projection(
    *,
    load_seconds: float,
    ledger_replay_seconds: float,
    fit_seconds_by_market: Mapping[str, float],
    gate_train_rows_by_market: Mapping[str, int],
    n_gate_load_days: int,
    n_gate_eval_days: int,
    n_gate_mature_days: int,
    oof_fold_mature_days: Sequence[int],
    n_full_load_days: int = 425,
    n_oof_days: int = 308,
    gate_horizons_by_market: Mapping[str, int] | None = None,
    full_horizons_by_market: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """按 sum(各折成熟训练行数) × 期限组数 执行 308 日扩展折非线性工期外推。"""
    gate_h_map = dict(gate_horizons_by_market or {"XSHE": 1, "XSHG": 1})
    full_h_map = dict(full_horizons_by_market or {"XSHE": 3, "XSHG": 2})
    mature_days_sum = int(sum(max(0, int(d)) for d in oof_fold_mature_days))
    eff_gate_mature_days = max(1, int(n_gate_mature_days))

    proj_fit_total = 0.0
    gate_units_total = 0.0
    full_units_total = 0.0
    by_market: dict[str, dict[str, Any]] = {}
    for mkt in sorted(set(fit_seconds_by_market) | set(gate_train_rows_by_market)):
        g_rows = max(0.0, float(gate_train_rows_by_market.get(mkt, 0)))
        rows_per_day = g_rows / float(eff_gate_mature_days)
        full_rows_per_h = rows_per_day * float(mature_days_sum)
        g_h = max(1, int(gate_h_map.get(mkt, 1)))
        f_h = max(1, int(full_h_map.get(mkt, 1)))
        g_units = g_rows * float(g_h)
        f_units = full_rows_per_h * float(f_h)
        fit_s = max(0.0, float(fit_seconds_by_market.get(mkt, 0.0)))
        mult = (f_units / g_units) if g_units > 0.0 else 0.0
        p_fit_s = fit_s * mult
        proj_fit_total += p_fit_s
        gate_units_total += g_units
        full_units_total += f_units
        by_market[mkt] = {
            "gate_fit_seconds": round(fit_s, 3),
            "gate_train_rows": int(round(g_rows)),
            "gate_horizons": g_h,
            "full_horizons": f_h,
            "gate_train_units": round(g_units, 1),
            "full_train_units": round(f_units, 1),
            "workload_multiplier": round(mult, 4),
            "projected_fit_seconds": round(p_fit_s, 1),
        }

    proj_load_s = max(0.0, float(load_seconds)) * (float(n_full_load_days) / float(max(1, int(n_gate_load_days))))
    proj_ledger_s = max(0.0, float(ledger_replay_seconds)) * (float(n_oof_days) / float(max(1, int(n_gate_eval_days))))
    nl_proj_s = proj_load_s + proj_fit_total + proj_ledger_s
    rec_watch_h = max(
        MIN_STEP4B_WATCH_MAX_HOURS,
        math.ceil(2.0 * nl_proj_s / 3600.0 * 10.0) / 10.0,
    )
    return {
        "nonlinear_projected_308d_oof_seconds": round(nl_proj_s, 1),
        "recommended_watch_max_hours": rec_watch_h,
        "projected_load_seconds": round(proj_load_s, 1),
        "projected_fit_seconds": round(proj_fit_total, 1),
        "projected_ledger_seconds": round(proj_ledger_s, 1),
        "oof_fold_count": len(oof_fold_mature_days),
        "oof_fold_mature_days_sum": mature_days_sum,
        "gate_mature_days": eff_gate_mature_days,
        "gate_train_units_total": round(gate_units_total, 1),
        "full_train_units_total": round(full_units_total, 1),
        "workload_multiplier": round((full_units_total / gate_units_total) if gate_units_total > 0.0 else 0.0, 4),
        "full_horizons_by_market": full_h_map,
        "by_market": by_market,
    }


def _peak_rss_gib() -> float:
    if resource is None or os.name != "posix":
        return 0.0
    return float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) / (1024.0 * 1024.0)


def _write_clean_json(path: Path, payload: Mapping[str, Any]) -> str:
    assert_zero_security_codes(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def _max_drawdown_bp(daily_bp: Sequence[float]) -> float:
    if not daily_bp:
        return 0.0
    eq = np.cumsum(np.asarray(daily_bp, dtype=np.float64))
    peak = np.maximum.accumulate(np.concatenate(([0.0], eq)))[1:]
    dd = peak - eq
    return float(np.max(dd)) if len(dd) else 0.0


def _compute_regime_breakdown(
    dates: Sequence[str],
    arms: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """按四大核心市场体制 + 互补过渡段拆解每臂纯 T0、总净收益与回撤表现（覆盖全部 308 日）。"""
    out: dict[str, dict[str, Any]] = {}
    covered = 0
    for reg_name, d_lo, d_hi in MARKET_REGIMES_308D:
        idxs = [i for i, d in enumerate(dates) if d_lo <= d <= d_hi]
        if not idxs:
            continue
        covered += len(idxs)
        arm_reg: dict[str, Any] = {}
        for arm_key, arm in arms.items():
            if not (arm_key.endswith("__ARCH1_PURE_SPOT_BASE") or arm_key.endswith("__ARCH2_FUTURES_CUSHION_KNEE")
                    or arm_key.endswith("__ARCH3_MARGIN_INTRADAY_CREDIT") or arm_key.endswith("__ARCH4_DYNAMIC_FUTURES_ETF_HEDGE")
                    or arm_key.endswith(f"__{WAVE2_LEGACY_ARM_NAME}") or arm_key.endswith("__ARCH2_FIXED_20PCT_REF")
                    or arm_key.endswith("__ARCH3_FIXED_30M_REF")):
                continue
            p_arr = [float(arm["daily_pure_t0_net_bp"][i]) for i in idxs]
            f_arr = [float(arm["daily_four_col_excess_net_bp"][i]) for i in idxs]
            b_arr = [float(arm["daily_futures_overlay_basis_bp"][i]) for i in idxs]
            h_arr = [float(arm["daily_dynamic_hedge_net_bp"][i]) for i in idxs]
            m_arr = [float(arm["daily_margin_interest_bp"][i]) for i in idxs]
            t_arr = [float(arm["daily_total_pnl_bp"][i]) for i in idxs]
            arm_reg[arm_key] = {
                "n_days": len(idxs),
                "mean_pure_t0_net_bp": float(np.mean(p_arr)),
                "sum_pure_t0_net_bp": float(np.sum(p_arr)),
                "mean_four_col_excess_net_bp": float(np.mean(f_arr)),
                "sum_futures_overlay_basis_bp": float(np.sum(b_arr)),
                "sum_dynamic_hedge_net_bp": float(np.sum(h_arr)),
                "sum_margin_interest_bp": float(np.sum(m_arr)),
                "sum_total_pnl_bp": float(np.sum(t_arr)),
                "max_dd_pure_t0_bp": _max_drawdown_bp(p_arr),
            }
        out[reg_name] = {
            "start_date": d_lo,
            "end_date": d_hi,
            "n_days": len(idxs),
            "arms": arm_reg,
        }
    if covered != len(dates):
        raise RuntimeError(f"市场体制分段未完全覆盖 OOF 日期: covered={covered} != {len(dates)}")
    return out


def _enrich_arm_metrics(arm: Mapping[str, Any], n_days: int) -> dict[str, Any]:
    sm = arm["summary"]
    daily_p = arm["daily_pure_t0_net_bp"]
    daily_e = arm["daily_four_col_excess_net_bp"]
    daily_t = arm["daily_total_pnl_bp"]
    mean_p = float(np.mean(daily_p)) if daily_p else 0.0
    std_p = float(np.std(daily_p, ddof=1)) if len(daily_p) > 1 else 0.0
    mean_e = float(np.mean(daily_e)) if daily_e else 0.0
    std_e = float(np.std(daily_e, ddof=1)) if len(daily_e) > 1 else 0.0
    ann_factor = 252.0
    return {
        "slice_name": arm["slice_name"],
        "archetype": arm["archetype"],
        "is_legacy_parity_arm": bool(arm.get("is_legacy_parity_arm", False)),
        "is_diagnostic_floor": bool(arm.get("is_diagnostic_floor", False)),
        "is_non_selecting_structural_ref": bool(arm.get("is_non_selecting_structural_ref", False)),
        "n_constituents": int(arm["n_constituents"]),
        "futures_family": arm["futures_family"],
        "initial_spot_mv_rmb": float(arm["initial_spot_mv_rmb"]),
        "initial_free_cash_rmb": float(arm["initial_free_cash_rmb"]),
        "daily_mean_pure_t0_net_bp": mean_p,
        "annualized_pure_t0_net_bp": mean_p * ann_factor,
        "daily_mean_pure_t0_net_wan_rmb": mean_p * 1e-4 * INITIAL_EQUITY_RMB / 1e4,
        "annualized_pure_t0_net_wan_rmb": mean_p * ann_factor * 1e-4 * INITIAL_EQUITY_RMB / 1e4,
        "daily_mean_four_col_excess_net_bp": mean_e,
        "annualized_four_col_excess_net_bp": mean_e * ann_factor,
        "daily_mean_account_total_bp": float(np.mean(daily_t)) if daily_t else 0.0,
        "annualized_account_total_bp": (float(np.mean(daily_t)) * ann_factor) if daily_t else 0.0,
        "pure_t0_sharpe_ann": (mean_p / std_p * math.sqrt(ann_factor)) if std_p > 0.0 else 0.0,
        "four_col_excess_sharpe_ann": (mean_e / std_e * math.sqrt(ann_factor)) if std_e > 0.0 else 0.0,
        "max_dd_pure_t0_bp": _max_drawdown_bp(daily_p),
        "max_dd_four_col_excess_bp": _max_drawdown_bp(daily_e),
        "max_dd_pure_t0_wan_rmb": _max_drawdown_bp(daily_p) * 1e-4 * INITIAL_EQUITY_RMB / 1e4,
        "daily_turnover_multiple": float(sm["daily_turnover_multiple"]),
        "filled_entries": int(sm["filled_entries"]),
        "filled_exits": int(sm["filled_exits"]),
        "f5_locked_events": int(sm["f5_locked_events"]),
        "max_conservation_err_rmb": float(sm["max_conservation_err_rmb"]),
        "four_column_reconciliation_err_rmb": float(sm["four_column_reconciliation_err_rmb"]),
        "max_unbilled_overnight_margin_rmb": float(sm.get("max_unbilled_overnight_margin_rmb", 0.0)),
        "four_column_pnl_decomposition": arm["four_column_pnl_decomposition"],
        "by_side": arm["by_side"],
        "lot_reject_telemetry": sm["lot_reject_telemetry"],
        "n_days": int(n_days),
    }


def _monthly_fold_starts(dates: Sequence[str], start_date: str, end_date: str) -> list[str]:
    """返回 [start_date, end_date] 内每个自然月的首个交易日。"""
    seen_ym: set[str] = set()
    out: list[str] = []
    for d in dates:
        if d < start_date or d > end_date:
            continue
        ym = d[:7]
        if ym not in seen_ym:
            seen_ym.add(ym)
            out.append(d)
    return out


def _biweekly_warmup_fold_starts(warmup_dates: Sequence[str], *, seed_days: int = 25, step_days: int = 10) -> list[str]:
    """在 117 个预热日内生成严格因果扩展折起点（前 seed_days 为冷启动成熟历史）。"""
    out: list[str] = []
    idx = int(seed_days)
    while idx < len(warmup_dates):
        out.append(warmup_dates[idx])
        idx += int(step_days)
    return out


def _run_standalone_market_hac(
    *,
    market_tag: str,
    dates: Sequence[str],
    signals: Sequence[CandidateSignal],
    universe: Mapping[str, Mapping[str, Any]],
    slice_weights: Mapping[str, Mapping[str, float]],
    daily_close_marks: Mapping[str, Mapping[str, float]],
    daily_limit_ups: Mapping[str, Mapping[str, float]],
    daily_limit_downs: Mapping[str, Mapping[str, float]],
    daily_futures_marks: Mapping[str, Mapping[str, float]],
    daily_spot_index_marks: Mapping[str, Mapping[str, float]],
    intraday_futures_marks: Mapping[tuple[str, int], Mapping[str, float]],
) -> dict[str, Any]:
    """单市场（XSHE 或 XSHG）独立 308d OOF 账簿回放汇总，供 TrialLedger 原子递增（7->8, 2->3）。"""
    mkt_sigs = [s for s in signals if s.market == market_tag]
    # 选用覆盖全市场主要流动性的 CSI1800∪CSI2000 等权 1 亿底仓（严格按本市场独立评估）
    mkt_codes = sorted({c for s_n in ("CSI300", "CSI500", "CSI1000", "CSI2000") for c in slice_weights.get(s_n, {}) if universe.get(c, {}).get("market") == market_tag})
    if not mkt_codes:
        zeros = [0.0] * len(dates)
        return _summarize_daily_series_hac(dates, zeros)
    w = 1.0 / float(len(mkt_codes))
    w_map = {c: w for c in mkt_codes}
    init_px = {c: float(universe[c]["init_px"]) for c in mkt_codes if c in universe}
    tpl = build_portfolio_template(
        slice_name="CSI1800",
        cash_regime="PURE_SPOT_95_5",
        as_of_date=dates[0],
        weights=w_map,
        prev_close_prices=init_px,
        constituent_meta=universe,
        futures_marks=daily_futures_marks.get(dates[0], {"IF": 3800.0, "IC": 5500.0, "IM": 5800.0}),
    )
    ledger = tpl.make_ledger(charge_full_unpaid_margin_interest=True)
    res = ledger.run_signal_stream(
        trading_dates=dates,
        signals=mkt_sigs,
        daily_close_marks=daily_close_marks,
        daily_limit_ups=daily_limit_ups,
        daily_limit_downs=daily_limit_downs,
        daily_futures_marks=daily_futures_marks,
        daily_spot_index_marks=daily_spot_index_marks,
        intraday_futures_marks=intraday_futures_marks,
        target_ticket_rmb=30_000.0,
        min_notional_mode="sliced_20k_30k",
        strict_audit_each_day=True,
    )
    series_bp = [float(r["day_pure_t0_net_bp"]) for r in res["daily_records"]]
    hac = _summarize_daily_series_hac(dates, series_bp)
    return {
        "market": market_tag,
        "n_codes": len(mkt_codes),
        "n_signals": len(mkt_sigs),
        "filled_entries": int(res["summary"]["filled_entries"]),
        "pure_t0_net_bp_total": float(res["summary"]["pure_t0_net_bp"]),
        "max_conservation_err_rmb": float(res["summary"]["max_conservation_err_rmb"]),
        "four_column_reconciliation_err_rmb": float(res["summary"]["four_column_reconciliation_err_rmb"]),
        "max_unbilled_overnight_margin_rmb": float(res["summary"].get("max_unbilled_overnight_margin_rmb", 0.0)),
        "hac": hac,
        "neutral_hac_for_ledger": {
            "n_days": int(hac["n_days"]),
            "mean_delta_bp": float(hac["mean_bp"]),
            "se_bp": float(hac["se_bp"]),
            "t_stat": hac["t_stat"],
            "ci95_low_bp": float(hac["ci95_low_bp"]),
            "ci95_high_bp": float(hac["ci95_high_bp"]),
        },
    }


def _build_universe_and_reference(
    *,
    all_dates: Sequence[str],
    eval_first_date: str,
    close_marks: Mapping[str, Mapping[str, float]],
    turnover_3m: Mapping[str, Mapping[str, float]],
    vol_bp: Mapping[str, Mapping[str, float]],
    depth_rmb: Mapping[str, Mapping[str, float]],
    pit_members: Mapping[str, Any],
    code_market_map: Mapping[str, str],
    code_board_map: Mapping[str, str],
    code_beta20_map: Mapping[str, float],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, float]], dict[str, dict[str, float]], dict[str, dict[str, float]]]:
    prev_days = [d for d in all_dates if d < eval_first_date]
    ref_day = prev_days[-1] if prev_days else eval_first_date
    ref_closes = close_marks.get(ref_day, {})
    code_meta: dict[str, dict[str, Any]] = {}
    for c, px in ref_closes.items():
        if not (math.isfinite(px) and px > 0.0):
            continue
        code_meta[c] = {
            "market": code_market_map.get(c, ("XSHE" if c.startswith(("0", "3")) else "XSHG")),
            "board": code_board_map.get(c, infer_board(c)),
            "init_px": float(px),
            "beta": float(code_beta20_map.get(c, 1.0)),
        }
    slice_weights, native_pool_map = build_pit_slice_weights(
        as_of_date=eval_first_date,
        dates_all=all_dates,
        combined_close_marks=close_marks,
        combined_turnover_3m=turnover_3m,
        combined_vol_bp=vol_bp,
        combined_depth_rmb=depth_rmb,
        pit_members=pit_members,
        code_meta=code_meta,
    )
    for c, info in code_meta.items():
        npool = native_pool_map.get(c, "NON_INDEX_LIQUID")
        info["native_pool"] = "other" if npool == "NON_INDEX_LIQUID" else npool.lower()
    lim_up, lim_dn = build_daily_limit_maps(
        dates=all_dates,
        combined_close_marks=close_marks,
        code_meta=code_meta,
    )
    return code_meta, slice_weights, lim_up, lim_dn


def _merge_market_dicts(
    dst: dict[str, dict[str, float]],
    src: Mapping[str, Mapping[str, float]],
) -> None:
    for d, mp in src.items():
        cur = dst.setdefault(d, {})
        cur.update(mp)


def _execute_stage(
    *,
    stage: str,
    inputs_dir: Path,
    out_dir: Path,
    cache_dir: Path,
    workers: int = DEFAULT_WORKERS,
    threads_per_worker: int = DEFAULT_THREADS_PER_WORKER,
    watch_max_hours: float | None = None,
    loco_max_core_rows: int = 300_000,
    loco_max_val_rows: int = 150_000,
) -> dict[str, Any]:
    eff_workers, eff_tpw = validate_core_budget(workers, threads_per_worker)
    configure_worker_thread_env(eff_tpw)
    if stage == "step4-b-joint-oof" and watch_max_hours is not None:
        validate_step4b_watch_max_hours(watch_max_hours)

    t0 = time.monotonic()
    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir.mkdir(parents=True, exist_ok=True)

    contracts_p = inputs_dir / "wave3_four_track_contracts.json"
    unlock_p = inputs_dir / "column_unlock_manifest.json"
    lx_p = inputs_dir / "factor_screen_ledger_w3_xshe_warmup_v2.json"
    lg_p = inputs_dir / "factor_screen_ledger_w3_xshg_warmup_v2.json"
    tb_p = inputs_dir / "asymmetric_exec_cost_table_warmup117d.json"
    book_p = inputs_dir / "book.json"
    events_p = inputs_dir / "events.json"
    clock_p = inputs_dir / "clock.json"
    tl_xshe_in = inputs_dir / "trial_ledger_xshe_wave2.json"
    tl_xshg_in = inputs_dir / "trial_ledger_xshg.json"

    contract_check = verify_wave3_joint_contracts(
        contracts_json_path=contracts_p,
        unlock_manifest_path=unlock_p,
        xshe_screen_ledger_path=lx_p,
        xshg_screen_ledger_path=lg_p,
        track_b_cost_table_path=tb_p,
        book_json_path=book_p,
        events_json_path=events_p,
        clock_json_path=clock_p,
        trial_ledger_xshe_path=tl_xshe_in,
        trial_ledger_xshg_path=tl_xshg_in,
    )
    unlock_map, unlock_meta = load_authoritative_unlock_manifest(
        unlock_p, expected_git_revision=AUTHORITATIVE_TRACK_A_GIT_REVISION
    )
    admitted_map = load_admitted_factor_lists(lx_p, lg_p)
    registry = build_authoritative_plugin_registry(unlock_map, strict=True)
    book_entry_model = LegacyV2FlatTakerCostModel.from_book_json_path(book_p)
    book_slice_model = BookSliceImpactModel(json.loads(book_p.read_text(encoding="utf-8")))
    cost_adapter = TrackBConditionalCostAdapter.from_calibration_json(
        tb_p,
        entry_cost_model=book_entry_model,
        enforce_warmup_firewall=True,
        warmup_cutoff_date=WARMUP_CUTOFF_DATE,
    )

    s3 = LargeObjectNativeS3("wenjie")
    catalog = DevSealedCatalog(max_date=DEV_MAX_DATE)
    all_dates = list_trading_dates_from_s3(s3, max_date=DEV_MAX_DATE)
    warmup_dates = [d for d in all_dates if WARMUP_START_DATE <= d <= WARMUP_END_DATE]
    oof_dates = [d for d in all_dates if OOF_START_DATE <= d <= DEV_MAX_DATE]
    if len(warmup_dates) != 117:
        raise RuntimeError(f"wenjie 真实预热日历日数异常: {len(warmup_dates)} != 117")
    if len(oof_dates) != 308:
        raise RuntimeError(f"wenjie 真实 OOF 日历日数异常: {len(oof_dates)} != 308")

    # 按阶段严格锁死读取范围（Step 4.0 / 4.A 物理绝不读任何 OOF 日！）
    if stage == "step4-0-speed-gate":
        # 2024-05-15..2024-06-27 (30 个真实预热日，评估最后 4 日 2024-06-24..2024-06-27，0 OOF!)
        load_dates = warmup_dates[-31:-1]
        eval_dates = warmup_dates[-5:-1]
        assert len(eval_dates) == 4 and max(eval_dates) <= WARMUP_CUTOFF_DATE
        fold_starts = [eval_dates[0]]
        phase1_fw = True
        horizons_xshe = ("60m",)
        horizons_xshg = ("60m",)
    elif stage == "step4-a-warmup-curves":
        load_dates = warmup_dates
        eval_dates = warmup_dates
        fold_starts = _biweekly_warmup_fold_starts(warmup_dates, seed_days=25, step_days=10)
        phase1_fw = True
        horizons_xshe = ("60m",)
        horizons_xshg = ("60m",)
    elif stage == "step4-b-joint-oof":
        # 严格校验 Step 4.A 真实 117d 预热拐点回执（Opus B1 硬门禁！）
        warmup_rcpt_p = out_dir / "real_warmup117d_capital_curves.json"
        if not warmup_rcpt_p.is_file():
            raise FileNotFoundError(f"缺少 Step 4.A 真实 117 日预热拐点回执: {warmup_rcpt_p}")
        warmup_rcpt = json.loads(warmup_rcpt_p.read_text(encoding="utf-8"))
        if warmup_rcpt.get("data_source") != "wenjie_real_warmup_117d":
            raise ValueError(f"Step 4.A 回执数据源非法: {warmup_rcpt.get('data_source')!r}")
        if int(warmup_rcpt.get("n_days", -1)) != 117 or int(warmup_rcpt.get("oof_days_touched", -1)) != 0:
            raise ValueError("Step 4.A 回执未通过 117 日真实预热防火墙断言")
        if not warmup_rcpt.get("passed", False):
            raise ValueError("Step 4.A 回执 passed != True")
        # 预检输出台账路径，确保尚未递增（唯一一次 308d OOF 护栏）
        tl_xshe_out = out_dir / "trial_ledger_xshe_wave3.json"
        tl_xshg_out = out_dir / "trial_ledger_xshg_wave3.json"
        if tl_xshe_out.exists() or tl_xshg_out.exists():
            raise RuntimeError("Step 4.B TrialLedger 输出已存在；308 日联合 OOF 严禁重复运行！")
        load_dates = all_dates
        eval_dates = oof_dates
        fold_starts = _monthly_fold_starts(all_dates, OOF_START_DATE, DEV_MAX_DATE)
        phase1_fw = False
        horizons_xshe = ("60m", "15m", "5m")
        horizons_xshg = ("60m", "15m")
    else:
        raise ValueError(f"未知阶段: {stage!r}")

    pit_members = load_pit_index_memberships(s3=s3, catalog=catalog, max_date=(WARMUP_CUTOFF_DATE if phase1_fw else DEV_MAX_DATE))
    print(f"[{stage}] pit_members loaded in {time.monotonic()-t0:.1f}s", flush=True)
    fut_bundle = load_dominant_futures_and_intraday(
        s3=s3, catalog=catalog, cache_dir=cache_dir, dates=load_dates, max_date=DEV_MAX_DATE
    )
    print(f"[{stage}] futures loaded in {time.monotonic()-t0:.1f}s ({len(load_dates)} days)", flush=True)

    close_marks: dict[str, dict[str, float]] = {}
    turnover_3m: dict[str, dict[str, float]] = {}
    vol_bp: dict[str, dict[str, float]] = {}
    depth_rmb: dict[str, dict[str, float]] = {}
    code_market_map: dict[str, str] = {}
    code_board_map: dict[str, str] = {}
    code_beta20_map: dict[str, float] = {}

    eval_set = set(eval_dates)
    signals_by_h: dict[str, list[CandidateSignal]] = {"60m": [], "15m": [], "5m": []}
    signal_audits: dict[str, dict[str, Any]] = {}
    panel_audits: dict[str, dict[str, Any]] = {}

    # 严格物理隔离且串行释放内存：先 XSHE 后 XSHG（长阶段按市场元数据 + 单期限写版本化临时断点防重算）
    checkpoint_ver = "v2_lz_dedup_respos"
    enable_mkt_ckpt = stage in ("step4-a-warmup-curves", "step4-b-joint-oof")
    for mkt, m_horizons in (("XSHE", horizons_xshe), ("XSHG", horizons_xshg)):
        meta_ckpt = cache_dir / f"{stage}_{len(load_dates)}d_{mkt}_meta_{checkpoint_ver}.pkl"
        h_ckpts = {h: cache_dir / f"{stage}_{len(load_dates)}d_{mkt}_{h}_{checkpoint_ver}.pkl" for h in m_horizons}
        if enable_mkt_ckpt and meta_ckpt.is_file() and all(p.is_file() for p in h_ckpts.values()):
            with meta_ckpt.open("rb") as fh:
                mk = pickle.load(fh)
            if (
                mk.get("checkpoint_ver") == checkpoint_ver
                and mk.get("stage") == stage
                and mk.get("n_load_dates") == len(load_dates)
                and mk.get("market") == mkt
            ):
                loaded_ok = True
                cached_h: dict[str, tuple[list[CandidateSignal], dict[str, Any]]] = {}
                for h in m_horizons:
                    with h_ckpts[h].open("rb") as fh_h:
                        hk = pickle.load(fh_h)
                    if (
                        hk.get("checkpoint_ver") == checkpoint_ver
                        and hk.get("stage") == stage
                        and hk.get("n_load_dates") == len(load_dates)
                        and hk.get("market") == mkt
                        and hk.get("horizon") == h
                    ):
                        cached_h[h] = (hk["signals"], hk["signal_audit"])
                    else:
                        loaded_ok = False
                        break
                if loaded_ok:
                    panel_audits[mkt] = mk["panel_audit"]
                    _merge_market_dicts(close_marks, mk["close_marks"])
                    _merge_market_dicts(turnover_3m, mk["turnover_3m"])
                    _merge_market_dicts(vol_bp, mk["vol_bp"])
                    _merge_market_dicts(depth_rmb, mk["depth_rmb"])
                    code_market_map.update(mk["code_market_map"])
                    code_board_map.update(mk["code_board_map"])
                    code_beta20_map.update(mk["code_beta20_map"])
                    for h in m_horizons:
                        h_sigs, h_aud = cached_h[h]
                        signals_by_h[h].extend(h_sigs)
                        signal_audits[f"{mkt}_{h}"] = h_aud
                    print(
                        f"[{stage}] {mkt} loaded from v2 checkpoints "
                        f"(signals={ {h: len(cached_h[h][0]) for h in m_horizons} })",
                        flush=True,
                    )
                    continue

        pending_h = [
            h for h in m_horizons
            if not (enable_mkt_ckpt and h_ckpts[h].is_file())
        ]
        mkt_x_shm: _SharedArrayPool | None = _SharedArrayPool() if (eff_workers > 1 and pending_h) else None
        try:
            t_load = time.monotonic()
            bundle = load_market_panel_compact(
                market=mkt,
                dates=load_dates,
                admitted_track_a_cols=admitted_map[mkt],
                registry=registry,
                s3=s3,
                catalog=catalog,
                horizons=m_horizons,
                prefetch_workers=4,
                x_shm_pool=mkt_x_shm,
            )
            load_sec = time.monotonic() - t_load
            bundle.audit["load_seconds"] = round(load_sec, 3)
            panel_audits[mkt] = bundle.audit

            mkt_code_market: dict[str, str] = {}
            mkt_code_board: dict[str, str] = {}
            mkt_code_beta20: dict[str, float] = {}
            _merge_market_dicts(close_marks, bundle.daily_close_marks)
            _merge_market_dicts(turnover_3m, bundle.daily_turnover_3m)
            _merge_market_dicts(vol_bp, bundle.daily_vol_bp)
            _merge_market_dicts(depth_rmb, bundle.daily_depth_proxy_rmb)
            for ci, c_str in enumerate(bundle.codes_vocab):
                mkt_code_market[c_str] = mkt
                mkt_code_board[c_str] = infer_board(c_str)
                mask_c = bundle.code_id == ci
                if np.any(mask_c):
                    bv = float(np.nanmedian(bundle.beta_20d_mkt[mask_c]))
                    mkt_code_beta20[c_str] = bv if math.isfinite(bv) else 1.0
            code_market_map.update(mkt_code_market)
            code_board_map.update(mkt_code_board)
            code_beta20_map.update(mkt_code_beta20)

            if enable_mkt_ckpt:
                tmp_meta = meta_ckpt.with_suffix(".pkl.tmp")
                with tmp_meta.open("wb") as fh:
                    pickle.dump({
                        "checkpoint_ver": checkpoint_ver,
                        "stage": stage,
                        "n_load_dates": len(load_dates),
                        "market": mkt,
                        "panel_audit": bundle.audit,
                        "close_marks": bundle.daily_close_marks,
                        "turnover_3m": bundle.daily_turnover_3m,
                        "vol_bp": bundle.daily_vol_bp,
                        "depth_rmb": bundle.daily_depth_proxy_rmb,
                        "code_market_map": mkt_code_market,
                        "code_board_map": mkt_code_board,
                        "code_beta20_map": mkt_code_beta20,
                    }, fh, protocol=pickle.HIGHEST_PROTOCOL)
                os.replace(tmp_meta, meta_ckpt)

            # 需要限价表用于 F5 结算
            tmp_lu, tmp_ld = build_daily_limit_maps(
                dates=load_dates,
                combined_close_marks=bundle.daily_close_marks,
                code_meta={c: {"board": mkt_code_board[c]} for c in bundle.codes_vocab},
            )
            mkt_x_shm_spec: tuple[str, tuple[int, ...], str] | None = (
                mkt_x_shm.specs.get("X") if mkt_x_shm is not None else None
            )
            if mkt_x_shm_spec is not None:
                print(
                    f"[{stage}] {mkt} X loaded directly into SharedMemory "
                    f"(shape={mkt_x_shm_spec[1]}, load_s={load_sec:.1f}s, rss={_peak_rss_gib():.2f}GiB)",
                    flush=True,
                )

            for h in m_horizons:
                h_ck = h_ckpts[h]
                if enable_mkt_ckpt and h_ck.is_file():
                    with h_ck.open("rb") as fh_h:
                        hk = pickle.load(fh_h)
                    if (
                        hk.get("checkpoint_ver") == checkpoint_ver
                        and hk.get("stage") == stage
                        and hk.get("n_load_dates") == len(load_dates)
                        and hk.get("market") == mkt
                        and hk.get("horizon") == h
                    ):
                        signals_by_h[h].extend(hk["signals"])
                        signal_audits[f"{mkt}_{h}"] = hk["signal_audit"]
                        print(f"[{stage}] {mkt}/{h} reused checkpoint signals={len(hk['signals'])}", flush=True)
                        continue

                t_sig = time.monotonic()
                sigs, s_aud = generate_market_signals_for_schedule(
                    bundle=bundle,
                    horizon=h,
                    fold_first_dates=fold_starts,
                    eval_dates_filter=eval_set,
                    phase1_warmup_only=phase1_fw,
                    registry=registry,
                    cost_adapter=cost_adapter,
                    book_entry_model=book_entry_model,
                    pit_members=pit_members,
                    intraday_1m_series=fut_bundle["intraday_1m_series"],
                    combined_close_marks=bundle.daily_close_marks,
                    daily_limit_ups=tmp_lu,
                    daily_limit_downs=tmp_ld,
                    workers=eff_workers,
                    threads_per_worker=eff_tpw,
                    loco_max_core_rows=loco_max_core_rows,
                    loco_max_val_rows=loco_max_val_rows,
                    x_shm_spec=mkt_x_shm_spec,
                )
                s_aud["elapsed_seconds"] = round(time.monotonic() - t_sig, 3)
                print(
                    f"[{stage}] {mkt}/{h} ({eff_workers}x{eff_tpw}) signals={len(sigs)} "
                    f"in {s_aud['elapsed_seconds']}s (rss={_peak_rss_gib():.2f}GiB)",
                    flush=True,
                )
                signals_by_h[h].extend(sigs)
                signal_audits[f"{mkt}_{h}"] = s_aud

                if enable_mkt_ckpt:
                    tmp_h = h_ck.with_suffix(".pkl.tmp")
                    with tmp_h.open("wb") as fh_h:
                        pickle.dump({
                            "checkpoint_ver": checkpoint_ver,
                            "stage": stage,
                            "n_load_dates": len(load_dates),
                            "market": mkt,
                            "horizon": h,
                            "signals": sigs,
                            "signal_audit": s_aud,
                        }, fh_h, protocol=pickle.HIGHEST_PROTOCOL)
                    os.replace(tmp_h, h_ck)
                    print(f"[{stage}] {mkt}/{h} checkpoint saved: {h_ck.name}", flush=True)
            del bundle, tmp_lu, tmp_ld
        finally:
            if mkt_x_shm is not None:
                mkt_x_shm.close_and_unlink_all()
            gc.collect()
            _malloc_trim_os()

    # 构建全市场统一 7 大切片权重与连续现货指数基准
    code_meta, slice_weights, daily_lu, daily_ld = _build_universe_and_reference(
        all_dates=load_dates,
        eval_first_date=eval_dates[0],
        close_marks=close_marks,
        turnover_3m=turnover_3m,
        vol_bp=vol_bp,
        depth_rmb=depth_rmb,
        pit_members=pit_members,
        code_market_map=code_market_map,
        code_board_map=code_board_map,
        code_beta20_map=code_beta20_map,
    )
    spot_idx_marks = compute_chained_spot_index_marks(
        dates=load_dates,
        combined_close_marks=close_marks,
        pit_members=pit_members,
    )
    daily_fut_marks = fut_bundle["daily_futures_marks"]
    intraday_fut_marks = fut_bundle["intraday_futures_marks"]
    sigs_60m = signals_by_h["60m"]

    if stage == "step4-0-speed-gate":
        t_ld = time.monotonic()
        mat = run_formal_oof_evaluation_matrix(
            dates=eval_dates,
            universe=code_meta,
            slice_weights=slice_weights,
            signals=sigs_60m,
            daily_close_marks=close_marks,
            daily_limit_ups=daily_lu,
            daily_limit_downs=daily_ld,
            daily_futures_marks=daily_fut_marks,
            daily_spot_index_marks=spot_idx_marks,
            intraday_futures_marks=intraday_fut_marks,
            slices=MANDATORY_PORTFOLIO_SLICES,
            include_100_0_diagnostic=True,
            primary_horizon=PRIMARY_SELECTION_HORIZON,
            horizons_evaluated=("5m", "15m", "60m"),
            book_model=book_slice_model,
            attach_degenerate_structural_refs=True,
        )
        ledger_sec = time.monotonic() - t_ld
        wall_s = time.monotonic() - t0
        max_unbilled = max(
            (float(a["summary"].get("max_unbilled_overnight_margin_rmb", 0.0)) for a in mat["arms"].values()),
            default=0.0,
        )
        peak_rss = _peak_rss_gib()
        # 严格按 sum(各折成熟训练行数) × 期限组数 非线性外推 308d 联合 OOF 工期
        fit_sec = sum(float(a.get("elapsed_seconds", 0.0)) for a in signal_audits.values())
        load_sec = sum(float(a.get("load_seconds", 0.0)) for a in panel_audits.values())
        proj_117d_s = load_sec * (117.0 / len(load_dates)) + fit_sec * 9.0 + ledger_sec * 25.0
        oof_fold_starts = _monthly_fold_starts(all_dates, OOF_START_DATE, DEV_MAX_DATE)
        date_pos_all = {d: i for i, d in enumerate(all_dates)}
        oof_fold_mature_days = [max(0, date_pos_all[fd] - 1) for fd in oof_fold_starts]
        n_gate_mature_days = max(1, load_dates.index(eval_dates[0]) - 1)
        fit_sec_by_mkt = {
            m: float(signal_audits.get(f"{m}_60m", {}).get("elapsed_seconds", 0.0))
            for m in ("XSHE", "XSHG")
        }
        gate_rows_by_mkt = {
            m: int(signal_audits.get(f"{m}_60m", {}).get("total_mature_train_rows", 0))
            for m in ("XSHE", "XSHG")
        }
        nl_proj = compute_nonlinear_308d_oof_projection(
            load_seconds=load_sec,
            ledger_replay_seconds=ledger_sec,
            fit_seconds_by_market=fit_sec_by_mkt,
            gate_train_rows_by_market=gate_rows_by_mkt,
            n_gate_load_days=len(load_dates),
            n_gate_eval_days=len(eval_dates),
            n_gate_mature_days=n_gate_mature_days,
            oof_fold_mature_days=oof_fold_mature_days,
            n_full_load_days=len(all_dates),
            n_oof_days=len(oof_dates),
            gate_horizons_by_market={"XSHE": 1, "XSHG": 1},
            full_horizons_by_market={"XSHE": 3, "XSHG": 2},
        )
        proj_308d_s = float(nl_proj["nonlinear_projected_308d_oof_seconds"])
        any_insample = any(bool(a["fold_summary"]["any_pava_uses_insample_tr_pred"]) for a in signal_audits.values())
        receipt = {
            "schema": "t0fp.wave3.joint_oof_speed_gate.v1",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "eval_dates": eval_dates,
            "n_load_days": len(load_dates),
            "n_eval_days": len(eval_dates),
            "oof_days_touched": 0,
            "database_queries": 0,
            "ast_raw_parquet_violations": int(contract_check["ast_raw_parquet_violations"]),
            "total_signals_60m": len(sigs_60m),
            "total_arms": int(mat["total_arms"]),
            "max_conservation_err_rmb": float(mat["max_conservation_err_rmb"]),
            "max_side_reconciliation_err_rmb": float(mat["max_side_reconciliation_err_rmb"]),
            "max_four_col_reconciliation_err_rmb": float(mat["max_four_col_reconciliation_err_rmb"]),
            "max_unbilled_overnight_margin_rmb": float(max_unbilled),
            "any_pava_uses_insample_tr_pred": bool(any_insample),
            "wall_seconds": round(wall_s, 3),
            "load_seconds": round(load_sec, 3),
            "signal_fit_seconds": round(fit_sec, 3),
            "ledger_replay_seconds": round(ledger_sec, 3),
            "peak_rss_gib": round(peak_rss, 3),
            "projected_117d_warmup_seconds": round(proj_117d_s, 1),
            "projected_308d_oof_seconds": round(proj_308d_s, 1),
            "nonlinear_projected_308d_oof_seconds": round(proj_308d_s, 1),
            "recommended_watch_max_hours": float(nl_proj["recommended_watch_max_hours"]),
            "nonlinear_extrapolation_detail": nl_proj,
            "parallel_config": {
                "workers": eff_workers,
                "threads_per_worker": eff_tpw,
                "total_cores": eff_workers * eff_tpw,
                "max_cores_quota": MAX_ACCOUNT_CORES,
            },
            "stage_checkpoint_enabled_for_long_stages": True,
            "panel_audits": panel_audits,
            "signal_audits": signal_audits,
            "unlock_manifest_meta": unlock_meta,
            "passed": bool(
                len(sigs_60m) > 0
                and mat["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
                and mat["max_four_col_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
                and max_unbilled <= 1e-6
                and not any_insample
                and peak_rss < 90.0
            ),
        }
        _write_clean_json(out_dir / "wave3_joint_oof_speed_gate_receipt.json", receipt)
        return receipt

    if stage == "step4-a-warmup-curves":
        curves = scan_warmup_capital_curves(
            dates=warmup_dates,
            universe=code_meta,
            slice_weights=slice_weights,
            signals=sigs_60m,
            daily_close_marks=close_marks,
            daily_limit_ups=daily_lu,
            daily_limit_downs=daily_ld,
            daily_futures_marks=daily_fut_marks,
            daily_spot_index_marks=spot_idx_marks,
            slices=MANDATORY_PORTFOLIO_SLICES,
            data_source="wenjie_real_warmup_117d",
            require_real_117d_warmup=True,
        )
        curves["generated_at_utc"] = datetime.now(timezone.utc).isoformat()
        curves["database_queries"] = 0
        curves["total_signals_60m_emitted"] = len(sigs_60m)
        curves["wall_seconds"] = round(time.monotonic() - t0, 3)
        curves["peak_rss_gib"] = round(_peak_rss_gib(), 3)
        curves["parallel_config"] = {
            "workers": eff_workers,
            "threads_per_worker": eff_tpw,
            "total_cores": eff_workers * eff_tpw,
            "max_cores_quota": MAX_ACCOUNT_CORES,
        }
        curves["has_stage_checkpoint"] = True
        curves["panel_audits"] = panel_audits
        curves["signal_audits"] = signal_audits
        curves["unlock_manifest_meta"] = unlock_meta
        _write_clean_json(out_dir / "real_warmup117d_capital_curves.json", curves)
        return curves

    # Step 4.B: UNIQUE 308-day Joint OOF Verdict
    warmup_rcpt = json.loads((out_dir / "real_warmup117d_capital_curves.json").read_text(encoding="utf-8"))
    mat_60m = run_formal_oof_evaluation_matrix(
        dates=oof_dates,
        universe=code_meta,
        slice_weights=slice_weights,
        signals=sigs_60m,
        daily_close_marks=close_marks,
        daily_limit_ups=daily_lu,
        daily_limit_downs=daily_ld,
        daily_futures_marks=daily_fut_marks,
        daily_spot_index_marks=spot_idx_marks,
        intraday_futures_marks=intraday_fut_marks,
        warmup_curves_receipt=warmup_rcpt,
        slices=MANDATORY_PORTFOLIO_SLICES,
        include_100_0_diagnostic=True,
        primary_horizon=PRIMARY_SELECTION_HORIZON,
        horizons_evaluated=("5m", "15m", "60m"),
        book_model=book_slice_model,
        attach_degenerate_structural_refs=True,
    )

    # 非择优短期限诊断 {15m, 5m}（严禁参与主择优与 TrialLedger 挑选）
    diag_short: dict[str, Any] = {}
    for h_diag in ("15m", "5m"):
        sigs_h = signals_by_h[h_diag]
        if not sigs_h:
            diag_short[h_diag] = {"n_signals": 0, "note": "no_signals_emitted"}
            continue
        d_res: dict[str, Any] = {}
        for s_name in ("CSI300", "CSI500", "CSI1000", "CSI2000", "CSI1800"):
            s_w = slice_weights[s_name]
            s_codes = set(s_w)
            s_sigs = [x for x in sigs_h if x.code in s_codes]
            init_px = {c: float(code_meta[c]["init_px"]) for c in s_codes if c in code_meta}
            tpl = build_portfolio_template(
                slice_name=s_name,
                cash_regime="PURE_SPOT_95_5",
                as_of_date=oof_dates[0],
                weights=s_w,
                prev_close_prices=init_px,
                constituent_meta=code_meta,
                futures_marks=daily_fut_marks.get(oof_dates[0], {"IF": 3800.0, "IC": 5500.0, "IM": 5800.0}),
            )
            ld = tpl.make_ledger(charge_full_unpaid_margin_interest=True)
            rr = ld.run_signal_stream(
                trading_dates=oof_dates,
                signals=s_sigs,
                daily_close_marks=close_marks,
                daily_limit_ups=daily_lu,
                daily_limit_downs=daily_ld,
                daily_futures_marks=daily_fut_marks,
                daily_spot_index_marks=spot_idx_marks,
                intraday_futures_marks=intraday_fut_marks,
                target_ticket_rmb=30_000.0,
                min_notional_mode="sliced_20k_30k",
                strict_audit_each_day=True,
            )
            d_res[s_name] = {
                "n_signals": len(s_sigs),
                "pure_t0_net_bp_total": float(rr["summary"]["pure_t0_net_bp"]),
                "daily_mean_pure_t0_net_bp": float(rr["summary"]["pure_t0_net_bp"]) / float(len(oof_dates)),
                "filled_entries": int(rr["summary"]["filled_entries"]),
                "max_conservation_err_rmb": float(rr["summary"]["max_conservation_err_rmb"]),
            }
        diag_short[h_diag] = {
            "non_selecting_diagnostic_only": True,
            "markets_present": sorted({x.market for x in sigs_h}),
            "total_signals": len(sigs_h),
            "note": ("XSHG Snap v1 schema omits 5m horizon; 5m diagnostic is XSHE-only" if h_diag == "5m" else "both XSHE and XSHG"),
            "by_slice_pure_spot_95_5": d_res,
        }

    # 分市场独立 308d OOF HAC，用于原子递增 TrialLedger (7->8, 2->3)
    standalone_xshe = _run_standalone_market_hac(
        market_tag="XSHE",
        dates=oof_dates, signals=sigs_60m, universe=code_meta, slice_weights=slice_weights,
        daily_close_marks=close_marks, daily_limit_ups=daily_lu, daily_limit_downs=daily_ld,
        daily_futures_marks=daily_fut_marks, daily_spot_index_marks=spot_idx_marks,
        intraday_futures_marks=intraday_fut_marks,
    )
    standalone_xshg = _run_standalone_market_hac(
        market_tag="XSHG",
        dates=oof_dates, signals=sigs_60m, universe=code_meta, slice_weights=slice_weights,
        daily_close_marks=close_marks, daily_limit_ups=daily_lu, daily_limit_downs=daily_ld,
        daily_futures_marks=daily_fut_marks, daily_spot_index_marks=spot_idx_marks,
        intraday_futures_marks=intraday_fut_marks,
    )

    tl_xshe_out = out_dir / "trial_ledger_xshe_wave3.json"
    tl_xshg_out = out_dir / "trial_ledger_xshg_wave3.json"
    shutil.copy2(tl_xshe_in, tl_xshe_out)
    shutil.copy2(tl_xshg_in, tl_xshg_out)
    tl_res = record_wave3_joint_oof_trial_ledgers(
        xshe_ledger_path=tl_xshe_out,
        xshg_ledger_path=tl_xshg_out,
        wave_id="t0_wave3_joint_oof_308d_60m",
        hypothesis_family="wave3_four_track_split_regime_lgbm_conditional_exec_relay_ledger",
        oof_dates=oof_dates,
        xshe_neutral_hac=standalone_xshe["neutral_hac_for_ledger"],
        xshg_neutral_hac=standalone_xshg["neutral_hac_for_ledger"],
        primary_horizon=PRIMARY_SELECTION_HORIZON,
        expected_pre_xshe=7,
        expected_pre_xshg=2,
        dry_run=False,
    )

    max_unbilled = max(
        max((float(a["summary"].get("max_unbilled_overnight_margin_rmb", 0.0)) for a in mat_60m["arms"].values()), default=0.0),
        float(standalone_xshe["max_unbilled_overnight_margin_rmb"]),
        float(standalone_xshg["max_unbilled_overnight_margin_rmb"]),
    )
    regime_breakdown = _compute_regime_breakdown(oof_dates, mat_60m["arms"])
    arms_enriched = {k: _enrich_arm_metrics(v, len(oof_dates)) for k, v in mat_60m["arms"].items()}
    any_insample = any(bool(a["fold_summary"]["any_pava_uses_insample_tr_pred"]) for a in signal_audits.values())

    summary_308d: dict[str, Any] = {
        "schema": "t0fp.wave3.joint_oof_308d_summary.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "oof_start_date": oof_dates[0],
        "oof_end_date": oof_dates[-1],
        "n_oof_days": len(oof_dates),
        "primary_selection_horizon": PRIMARY_SELECTION_HORIZON,
        "diagnostic_only_horizons": ["5m", "15m"],
        "warmup_data_source": warmup_rcpt["data_source"],
        "locked_knees_used": mat_60m["locked_knees_used"],
        "arm_names": mat_60m["arm_names"],
        "total_arms": int(mat_60m["total_arms"]),
        "total_signals_60m": len(sigs_60m),
        "max_conservation_err_rmb": float(mat_60m["max_conservation_err_rmb"]),
        "max_side_reconciliation_err_rmb": float(mat_60m["max_side_reconciliation_err_rmb"]),
        "max_four_col_reconciliation_err_rmb": float(mat_60m["max_four_col_reconciliation_err_rmb"]),
        "max_unbilled_overnight_margin_rmb": float(max_unbilled),
        "any_pava_uses_insample_tr_pred": bool(any_insample),
        "database_queries": 0,
        "ast_raw_parquet_violations": int(contract_check["ast_raw_parquet_violations"]),
        "arms": arms_enriched,
        "statistics": mat_60m["statistics"],
        "market_regime_breakdown": regime_breakdown,
        "standalone_market_oof": {
            "XSHE": standalone_xshe,
            "XSHG": standalone_xshg,
        },
        "trial_ledger_update": tl_res,
        "diagnostic_short_horizons": diag_short,
        "honest_gaps": [
            "XSHG Snap v1 schema covers 16 slots (09:31..14:35) and {15m, 30m, 60m, session}; 5m diagnostic is XSHE-only.",
            "XSHG Snap v1 lacks entry_next_snap_bid1/ask1 and entry_sweep_extra_bp; XSHG entry uses pre_ask1/bid1 plus book.json extra impact and 0.25x adverse 1m VWAP drift (ex-fee).",
            "rqdata-industry/signal-industry-20261029-r01/days starts at 2025-10-09 (> 2025-09-30), so unmodeled_ind_style_se_bp uses the conservative day-mean residual SE fallback.",
            "Snap v1/v2 Parquet stores normalized slope/imbalance features rather than raw RMB L10 cumulative depth; pre_opp_l2_depth_rmb uses causal min(400k, max(20k, 0.5 * prior_20d_3m_turnover_med_rmb)).",
        ],
        "panel_audits": panel_audits,
        "signal_audits": signal_audits,
        "unlock_manifest_meta": unlock_meta,
        "parallel_config": {
            "workers": eff_workers,
            "threads_per_worker": eff_tpw,
            "total_cores": eff_workers * eff_tpw,
            "max_cores_quota": MAX_ACCOUNT_CORES,
        },
        "has_stage_checkpoint": True,
        "wall_seconds": round(time.monotonic() - t0, 3),
        "peak_rss_gib": round(_peak_rss_gib(), 3),
    }
    _write_clean_json(out_dir / "wave3_joint_oof_308d_summary.json", summary_308d)

    readiness = {
        "schema": "t0fp.wave3.joint_oof_readiness_receipt.v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "status": "evidence_delivered_pending_owner_and_opus_audit",
        "contract_check": contract_check,
        "warmup_data_source": warmup_rcpt["data_source"],
        "warmup_n_days": int(warmup_rcpt["n_days"]),
        "warmup_oof_days_touched": int(warmup_rcpt["oof_days_touched"]),
        "oof_n_days": len(oof_dates),
        "primary_selection_horizon": PRIMARY_SELECTION_HORIZON,
        "database_queries": 0,
        "ast_raw_parquet_violations": int(contract_check["ast_raw_parquet_violations"]),
        "any_pava_uses_insample_tr_pred": bool(any_insample),
        "max_conservation_err_rmb": float(mat_60m["max_conservation_err_rmb"]),
        "max_four_col_reconciliation_err_rmb": float(mat_60m["max_four_col_reconciliation_err_rmb"]),
        "max_unbilled_overnight_margin_rmb": float(max_unbilled),
        "trial_counts_pre": {"XSHE": 7, "XSHG": 2},
        "trial_counts_post": tl_res["post_trial_counts"],
        "passed": bool(
            mat_60m["max_conservation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
            and mat_60m["max_four_col_reconciliation_err_rmb"] < EQUITY_CONSERVATION_TOL_RMB
            and max_unbilled <= 1e-6
            and not any_insample
            and tl_res["post_trial_counts"] == {"XSHE": 8, "XSHG": 3}
        ),
    }
    _write_clean_json(out_dir / "readiness_receipt.json", readiness)

    # 写出闭合 SHA256SUMS.txt
    sum_files = [
        "wave3_joint_oof_speed_gate_receipt.json",
        "real_warmup117d_capital_curves.json",
        "wave3_joint_oof_308d_summary.json",
        "trial_ledger_xshe_wave3.json",
        "trial_ledger_xshg_wave3.json",
        "readiness_receipt.json",
    ]
    lines: list[str] = []
    for fn in sum_files:
        fp = out_dir / fn
        if fp.is_file():
            lines.append(f"{file_sha256(fp)}  {fn}")
    (out_dir / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return readiness
